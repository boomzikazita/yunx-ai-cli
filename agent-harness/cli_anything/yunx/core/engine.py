"""任务执行器：把解析结果落成任务，按并发上限跑，状态写回 sqlite。

能力边界（与上游对齐、去掉 GUI 专属）：
- 支持：排队 / 顺序&并发执行 / 失败重试 / 删除任务 / 清理已完成 / 断点续传（分片文件仍在时自动续）；
- 不支持：GUI 的实时进度推送、系统托盘通知；暂停只有"排队态"的暂停（运行中的任务靠 Ctrl-C 中断，
  已下载分片保留，下次 run 继续）。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from yunx_ai import media
from yunx_ai.core import FetchError
from yunx_ai.engine import download as engine_dl

from . import state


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
    state.task_update(task["id"], status="running")
    try:
        limit = int(state.setting_get("download_speed_limit") or 0)
        path = engine_dl.download(task["url"], dest, headers=task.get("headers") or {},
                                  limit_bps=limit)
        state.task_update(task["id"], status="done", downloaded=path.stat().st_size,
                          size=path.stat().st_size, error="")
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
    task = state.task_get(task_id)
    if not task or task["status"] != "queued":
        return False
    state.task_update(task_id, status="paused")
    return True


def resume(task_id: int) -> bool:
    task = state.task_get(task_id)
    if not task or task["status"] != "paused":
        return False
    state.task_update(task_id, status="queued")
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