"""任务执行器：把解析结果落成任务，按并发上限跑，状态写回 sqlite。

能力边界（与上游对齐、去掉 GUI 专属）：
- 支持：排队 / 顺序&并发执行 / 失败重试 / 删除任务 / 清理已完成 / 断点续传（分片文件仍在时自动续）；
- 不支持：GUI 的实时进度推送、系统托盘通知；暂停只有"排队态"的暂停（运行中的任务靠 Ctrl-C 中断，
  已下载分片保留，下次 run 继续）。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import os
import subprocess
import sys
import time
from pathlib import Path as _Path

from yunx_ai import media
from yunx_ai.core import HOME, FetchError
from yunx_ai.engine import download as engine_dl
from yunx_ai.engine.download import DownloadCancelled
from yunx_ai.netdisk.base import credential_override

from . import accounts as acc_store
from . import state

CTL = HOME / "ctl"          # 控制文件目录（pause-<id> / worker.stop / worker.pid）
WORKER_LOG = HOME / "worker.log"


def _pause_marker(task_id: int) -> _Path:
    return CTL / f"pause-{task_id}"


def _should_stop(task_id: int):
    return lambda: _pause_marker(task_id).exists()


def enqueue(link: str, out_dir: str | None = None, limit: int = 0, video_only: bool = False,
            select: list[int] | None = None) -> list[int]:
    """解析一条链接，把媒体条目写成任务，返回任务 id 列表。"""
    result = media.resolve(link)
    out = Path(out_dir or state.setting_get("out_dir")).expanduser()
    items = result.get("media") or []
    if video_only:
        items = [m for m in items if m["kind"] in ("video", "audio")]
    if select:
        picked = []
        for idx in select:
            if 1 <= idx <= len(items):
                picked.append(items[idx - 1])
        items = picked
    elif limit > 0:
        items = items[:limit]

    ids = []
    for m in items:
        if not m.get("url"):
            continue  # DASH 的 merge 占位条目由 merge 步骤处理，不单独入队
        ids.append(state.task_add(
            platform=result["platform"], source=link, title=result.get("title", ""),
            kind=m["kind"], filename=m["filename"], url=m["url"], headers=m.get("headers") or {},
            out_dir=str(out), size=int(m.get("size") or 0),
            extra={"quality": m.get("quality", ""), "merge": bool(m.get("merge_from"))},
        ))
    state.history_add(result["platform"], link, result.get("title", ""), result.get("author", ""), len(ids))
    return ids


def _run_one(task: dict) -> None:
    dest = Path(task["out_dir"]) / task["filename"]
    marker = _pause_marker(task["id"])
    marker.unlink(missing_ok=True)
    state.task_update(task["id"], status="running")
    try:
        limit = int(state.setting_get("download_speed_limit") or 0)
        sources = (task.get("extra") or {}).get("sources") or []
        if len(sources) > 1:
            path = engine_dl.download_multi(sources, dest, limit_bps=limit,
                                            should_stop=_should_stop(task["id"]))
        else:
            path = engine_dl.download(task["url"], dest, headers=task.get("headers") or {},
                                      limit_bps=limit, should_stop=_should_stop(task["id"]))
        state.task_update(task["id"], status="done", downloaded=path.stat().st_size,
                          size=path.stat().st_size, error="")
    except DownloadCancelled:
        marker.unlink(missing_ok=True)
        state.task_update(task["id"], status="paused", error="用户暂停")
    except FetchError as e:
        state.task_update(task["id"], status="failed", error=str(e)[:300])
    except Exception as e:  # 单任务失败不拖垮队列
        state.task_update(task["id"], status="failed", error=f"{type(e).__name__}: {e}"[:300])


def run(max_tasks: int = 0) -> dict:
    """执行排队中的任务；max_tasks=0 表示全部。返回统计。"""
    queued = [t for t in state.task_list(status="queued", limit=10000)]
    if max_tasks > 0:
        queued = queued[:max_tasks]
    if not queued:
        return {"ran": 0, "done": 0, "failed": 0}
    concurrency = max(1, int(state.setting_get("max_concurrent_downloads") or 1))
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        list(pool.map(_run_one, queued))
    done = sum(1 for t in queued if (state.task_get(t["id"]) or {}).get("status") == "done")
    return {"ran": len(queued), "done": done, "failed": len(queued) - done}


def pause(task_id: int) -> bool:
    """排队中的任务直接置 paused；运行中的任务写暂停标记，下载器在下一个分块处停下。"""
    task = state.task_get(task_id)
    if not task:
        return False
    if task["status"] == "queued":
        state.task_update(task_id, status="paused")
        return True
    if task["status"] == "running":
        CTL.mkdir(parents=True, exist_ok=True)
        _pause_marker(task_id).write_text("pause", encoding="utf-8")
        return True
    return False


def resume(task_id: int) -> bool:
    task = state.task_get(task_id)
    if not task or task["status"] != "paused":
        return False
    _pause_marker(task_id).unlink(missing_ok=True)
    state.task_update(task_id, status="queued", error="")
    return True


def retry(task_id: int) -> bool:
    task = state.task_get(task_id)
    if not task or task["status"] != "failed":
        return False
    state.task_update(task_id, status="queued", error="")
    return True


def redownload(task_id: int) -> bool:
    """清掉已落盘与分片后重新排队（对齐上游 redownload：新建任务并清旧分片）。"""
    task = state.task_get(task_id)
    if not task:
        return False
    target = Path(task["out_dir"]) / task["filename"]
    target.unlink(missing_ok=True)
    for part in Path(task["out_dir"]).glob(task["filename"] + ".part*"):
        part.unlink(missing_ok=True)
    state.task_update(task_id, status="queued", error="", downloaded=0)
    return True


def remove(task_id: int, delete_file: bool = False) -> bool:
    task = state.task_get(task_id)
    if not task:
        return False
    if delete_file:
        target = Path(task["out_dir"]) / task["filename"]
        target.unlink(missing_ok=True)
        for part in Path(task["out_dir"]).glob(task["filename"] + ".part*"):
            part.unlink(missing_ok=True)
    state.task_update(task_id, status="removed")
    return True

# ------------------------------------------------------------------ 后台 worker


def worker(interval: float = 2.0, once: bool = False) -> dict:
    """常驻执行排队任务；`CTL/worker.stop` 出现时退出。"""
    CTL.mkdir(parents=True, exist_ok=True)
    (CTL / "worker.pid").write_text(str(os.getpid()), encoding="utf-8")
    (CTL / "worker.stop").unlink(missing_ok=True)
    ran = failed = 0
    try:
        while True:
            if (CTL / "worker.stop").exists():
                break
            queued = state.task_list(status="queued", limit=1)
            if not queued:
                if once:
                    break
                time.sleep(interval)
                continue
            task = queued[0]
            _run_one(task)
            if (state.task_get(task["id"]) or {}).get("status") == "done":
                ran += 1
            else:
                failed += 1
            if once:
                break
    finally:
        (CTL / "worker.pid").unlink(missing_ok=True)
    return {"done": ran, "failed": failed}


def start_detached() -> dict:
    """后台拉起 worker（start_new_session，父进程退出不影响）。"""
    CTL.mkdir(parents=True, exist_ok=True)
    if worker_status().get("running"):
        return {"started": False, "pid": worker_status().get("pid")}
    cmd = [sys.executable, "-m", "cli_anything.yunx.cli", "task", "worker"]
    log = open(WORKER_LOG, "ab")
    proc = subprocess.Popen(cmd, stdout=log, stderr=log, start_new_session=True,
                            cwd=str(Path(__file__).resolve().parents[3]))
    time.sleep(0.5)
    return {"started": True, "pid": proc.pid}


def stop_worker() -> bool:
    CTL.mkdir(parents=True, exist_ok=True)
    (CTL / "worker.stop").write_text("stop", encoding="utf-8")
    return True


def worker_status() -> dict:
    pid_file = CTL / "worker.pid"
    pid = int(pid_file.read_text().strip()) if pid_file.exists() else 0
    if pid:
        try:
            os.kill(pid, 0)
            return {"running": True, "pid": pid}
        except OSError:
            return {"running": False, "pid": pid, "note": "pid 文件残留，进程已不在"}
    return {"running": False, "pid": 0}


# ------------------------------------------------------------------ 网盘多账号 / 多源（上游 C1 / C2）

def platform_accounts(platform: str) -> list[str]:
    return [a.get("value", "") for a in acc_store.accounts(platform) if a.get("value")]


def enqueue_netdisk(mod, share, items, out_dir: str, rotate: bool = False,
                    multi_source: bool = False) -> list[int]:
    """网盘文件入队。

    rotate=True（上游 C1）：同一批文件按账号轮换取链，分散单账号风控/限速；
    multi_source=True（上游 C2）：同一个文件由多个账号各取一条直链，分片轮流走不同源。
    两者都只做「读取分享 + 取直链」，不转存、不占网盘空间。
    """
    platform = getattr(mod, "platform", "")
    values = platform_accounts(platform)
    out = _Path(out_dir).expanduser()
    ids: list[int] = []
    for idx, item in enumerate(items):
        sources: list[dict] = []
        if multi_source and len(values) > 1:
            for value in values:
                with credential_override(platform, value):
                    link = mod.client.direct(share, item)
                sources.append({"url": link.url, "headers": link.headers or {}})
            primary = sources[0]
        else:
            value = values[idx % len(values)] if (rotate and values) else None
            if value:
                with credential_override(platform, value):
                    link = mod.client.direct(share, item)
            else:
                link = mod.client.direct(share, item)
            primary = {"url": link.url, "headers": link.headers or {}}
        ids.append(state.task_add(
            platform=platform, source=share.share_id or share.title, title=share.title,
            kind="file", filename=item.name, url=primary["url"], headers=primary["headers"],
            out_dir=str(out), size=item.size,
            extra={"sources": sources if len(sources) > 1 else [],
                   "account": ("multi" if len(sources) > 1 else (values[idx % len(values)] and "rotated") or "default")},
        ))
    return ids
