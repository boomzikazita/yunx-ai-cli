"""cli-anything-yunx：YunX（云析）全部非 GUI 能力的命令行入口。

命令组：video / netdisk / task / account / history / favorite / settings /
        github / magnet / announcement / log / platforms / doctor / probe
全局参数：--json（结构化输出给 Agent）、--home（数据目录，默认 $YUNX_AI_HOME）
"""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

import click

from yunx_ai import media
from yunx_ai import magnet as magnet_mod
from yunx_ai import netdisk as netdisk_mod
from yunx_ai.core import HOME

from . import __version__
from .core import accounts, engine, state

CONTEXT_SETTINGS = {"help_option_names": ["-h", "--help"], "max_content_width": 100}


def emit(payload, human: str = "", as_json: bool = False) -> None:
    if as_json:
        click.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    elif human:
        click.echo(human)
    else:
        click.echo(json.dumps(payload, ensure_ascii=False, indent=2))


def _platforms_line(items) -> str:
    return ", ".join(items) if items else "（无）"


@click.group(context_settings=CONTEXT_SETTINGS, invoke_without_command=True)
@click.option("--json", "as_json", is_flag=True, help="输出结构化 JSON（Agent 用）")
@click.option("--home", "home", default=None, help="数据目录（默认 $YUNX_AI_HOME 或 ~/.cache/yunx-ai）")
@click.version_option(__version__, prog_name="cli-anything-yunx")
@click.pass_context
def cli(ctx, as_json, home):
    """YunX（云析）全功能 CLI：视频 / 网盘 / 磁力 / GitHub / 任务 / 账号 / 历史 / 收藏 / 设置。"""
    if home:
        import os

        os.environ["YUNX_AI_HOME"] = str(Path(home).expanduser())
    ctx.obj = {"json": as_json}
    if ctx.invoked_subcommand is None:
        _repl(ctx)


# ------------------------------------------------------------------ video


@cli.group()
def video():
    """视频/图文解析与下载（抖音 / 小红书 / B站 / 快手 / 微博 / AcFun / Pixiv）。"""


@video.command("resolve")
@click.argument("url")
@click.option("--summary", is_flag=True, help="人类可读摘要")
@click.pass_context
def video_resolve(ctx, url, summary):
    """解析一条链接，输出元数据与媒体直链。"""
    result = media.resolve(url)
    lines = [f"[{result['platform']}] {result['title']}",
             f"  作者: {result.get('author') or '—'}  id: {result['id']}  来源: {result['source']}"]
    for m in result["media"]:
        size = f" {m['size'] / 1048576:.1f}MB" if m.get("size") else ""
        lines.append(f"  - {m['kind']} · {m.get('quality', '')}{size} · {m['url'][:90]}")
    emit(result, "\n".join(lines) if summary else "", ctx.obj["json"])


@video.command("download")
@click.argument("url")
@click.option("--out", default=None, help="保存目录，默认取 settings.out_dir")
@click.option("--limit", type=int, default=0, help="最多下载几个媒体")
@click.option("--video-only", is_flag=True)
@click.option("--select", default="", help="按序号挑选，如 1,3,5")
@click.option("--batch-file", type=click.Path(exists=True, dir_okay=False), default=None,
              help="从文件批量读取链接（每行一条，支持 # 注释）")
@click.option("--queue-only", is_flag=True, help="只入队，不立即执行（交给 task run/worker）")
@click.pass_context
def video_download(ctx, url, out, limit, video_only, select, batch_file, queue_only):
    """入队并立即执行下载。"""
    links = [url]
    if batch_file:
        links = [ln.strip() for ln in Path(batch_file).read_text(encoding="utf-8").splitlines()
                 if ln.strip() and not ln.strip().startswith("#")]
    picked = [int(x) for x in select.split(",") if x.strip().isdigit()] if select else None
    all_ids: list[int] = []
    failures = []
    for link in links:
        try:
            all_ids += engine.enqueue(link, out_dir=out, limit=limit, video_only=video_only, select=picked)
        except Exception as e:
            failures.append({"url": link, "error": f"{type(e).__name__}: {e}"[:200]})
    stats = engine.run() if not queue_only else {"ran": 0, "done": 0, "failed": 0, "skipped": True}
    emit({"queued": all_ids, "run": stats, "failures": failures},
         f"入队 {len(all_ids)} 个任务；执行 {stats['ran']}，成功 {stats['done']}，失败 {stats['failed']}"
         + (f"；{len(failures)} 条链接解析失败" if failures else ""),
         ctx.obj["json"])


# ------------------------------------------------------------------ netdisk


@cli.group()
def netdisk():
    """网盘分享解析（夸克/UC/迅雷/百度/139/123/115/光鸭/蓝奏/蓝奏优享）。"""


@netdisk.command("list")
@click.argument("url")
@click.pass_context
def netdisk_list(ctx, url):
    """列出分享目录（根目录）。"""
    mod = netdisk_mod.detect(url)
    if not mod:
        raise click.ClickException(f"认不出网盘平台；已实现：{_platforms_line(sorted(netdisk_mod.available()))}")
    share = mod.client.parse(url)
    payload = {"platform": mod.platform, "verified": mod.verified, "share_id": share.share_id,
               "title": share.title,
               "files": [{"name": f.name, "size": f.size, "dir": f.is_dir} for f in share.files]}
    lines = [f"[{mod.platform}] {share.title or share.share_id}  （实测状态: {'已验证' if mod.verified else '未实测'}）"]
    for f in share.files:
        lines.append(f"  {'DIR ' if f.is_dir else '    '}{f.name}  {f.size / 1048576:.1f}MB" if f.size else
                     f"  {'DIR ' if f.is_dir else '    '}{f.name}")
    emit(payload, "\n".join(lines), ctx.obj["json"])


def _expand(mod, share, item, depth=0, out=None, seen=None):
    """递归展开目录（适配器提供 list_dir 时才可用）。"""
    out = out if out is not None else []
    seen = seen if seen is not None else set()
    if depth > 4:
        return out
    key = (item.fid, item.name)
    if key in seen:
        return out
    seen.add(key)
    list_dir = getattr(mod.client, "list_dir", None)
    if not callable(list_dir):
        raise click.ClickException(
            f"{mod.platform} 适配器不提供 list_dir，无法递归；请进目录逐个下载或用 --select")
    children = list_dir(share, item) or []
    for child in children:
        if child.is_dir:
            _expand(mod, share, child, depth + 1, out, seen)
        else:
            out.append(child)
    return out


@netdisk.command("verify")
@click.argument("platform")
@click.option("--url", required=True, help="该平台的一条真实分享链接")
@click.option("--allow-transfer", is_flag=True, help="允许转存后取链（写操作）")
@click.pass_context
def netdisk_verify(ctx, platform, url, allow_transfer):
    """用真实分享跑一遍「列目录 → 取直链 → HEAD 可用性」，通过后本地记为已验证。"""
    from yunx_ai.core import request

    mod = netdisk_mod.available().get(platform)
    if not mod:
        raise click.ClickException(f"没有 {platform} 适配器；已实现：{_platforms_line(sorted(netdisk_mod.available()))}")
    share = mod.client.parse(url)
    files = [f for f in share.files if not f.is_dir]
    if not files:
        raise click.ClickException("分享里没有文件，无法验证取链")
    item = files[0]
    try:
        if allow_transfer and callable(getattr(mod.client, "direct_via_transfer", None)):
            link = mod.client.direct_via_transfer(share, item)
        else:
            link = mod.client.direct(share, item)
    except NotImplementedError as e:
        raise click.ClickException(f"取链未实现：{e}")
    except Exception as e:
        raise click.ClickException(f"取链失败：{type(e).__name__}: {e}"[:300])
    head = None
    try:
        head = request(link.url, method="HEAD", headers=link.headers or {}, timeout=25).status
    except Exception as e:
        head = f"HEAD 失败：{type(e).__name__}"
    passed = isinstance(head, int) and 200 <= head < 400
    if passed:
        state.setting_set(f"verified.{platform}", "1")
    payload = {"platform": platform, "share": share.share_id, "file": item.name,
               "head_status": head, "passed": passed}
    emit(payload, f"{platform}: {'✅ 通过' if passed else '❌ 未通过'}（HEAD {head}）；"
                  f"{'已记为已验证' if passed else '未记为已验证'}", ctx.obj["json"])


@netdisk.command("download")
@click.argument("url")
@click.option("--out", default=None)
@click.option("--select", default="", help="按序号挑选，如 1,3")
@click.option("--recursive", is_flag=True, help="连子目录一起（适配器支持 list_dir 时）")
@click.option("--allow-transfer", is_flag=True,
              help="允许『转存到自己网盘再取链』的写操作（百度/115 等，会占用你的网盘空间）")
@click.option("--multi-account", is_flag=True, help="C1：按账号轮换取链（需该平台有多个账号）")
@click.option("--multi-source", is_flag=True, help="C2：同一文件多账号各取一条直链、分片分流（需 ≥2 个账号）")
@click.pass_context
def netdisk_download(ctx, url, out, select, recursive, allow_transfer, multi_account, multi_source):
    """取直链并下载。"""
    mod = netdisk_mod.detect(url)
    if not mod:
        raise click.ClickException(f"认不出网盘平台；已实现：{_platforms_line(sorted(netdisk_mod.available()))}")
    share = mod.client.parse(url)
    if recursive:
        files = []
        for f in share.files:
            if f.is_dir:
                files += _expand(mod, share, f)
            else:
                files.append(f)
    else:
        files = [f for f in share.files if not f.is_dir]
    if select:
        picked = [int(x) for x in select.split(",") if x.strip().isdigit()]
        files = [files[i - 1] for i in picked if 1 <= i <= len(files)]
    rotate = multi_account or state.setting_get("multi_account_download") == "true"
    multi_src = multi_source or state.setting_get("multi_source_download") == "true"
    if allow_transfer:
        task_ids, results = [], []
        out_dir = str(out or state.setting_get("out_dir"))
        for item in files:
            try:
                link = mod.client.direct_via_transfer(share, item)
            except Exception as e:
                results.append({"name": item.name, "error": f"{type(e).__name__}: {e}"[:200]})
                continue
            task_ids.append(state.task_add(platform=mod.platform, source=url, title=share.title,
                                           kind="file", filename=item.name, url=link.url,
                                           headers=link.headers, out_dir=out_dir, size=item.size))
            results.append({"name": item.name, "task": task_ids[-1]})
    else:
        try:
            task_ids = engine.enqueue_netdisk(mod, share, files,
                                              out_dir=out or state.setting_get("out_dir"),
                                              rotate=rotate, multi_source=multi_src)
            results = [{"name": f.name, "task": t} for f, t in zip(files, task_ids)]
        except NotImplementedError as e:
            raise click.ClickException(f"取链未实现：{e}")
        except Exception as e:
            raise click.ClickException(f"取链失败：{type(e).__name__}: {e}"[:300])
    stats = engine.run()
    emit({"platform": mod.platform, "tasks": results, "run": stats},
         f"{mod.platform}: 入队 {len(results)} 项；执行 {stats['ran']}，成功 {stats['done']}，失败 {stats['failed']}",
         ctx.obj["json"])


# ------------------------------------------------------------------ task


@cli.group()
def task():
    """下载任务：list / show / run / pause / resume / retry / remove / clean。"""


@task.command("list")
@click.option("--status", default="", help="queued/running/done/failed/paused")
@click.option("--limit", type=int, default=20)
@click.pass_context
def task_list(ctx, status, limit):
    rows = state.task_list(status=status, limit=limit)
    lines = [f"{'ID':>4}  {'状态':<8} {'平台':<10} {'大小':>9}  文件名"]
    for r in rows:
        size = f"{r['size'] / 1048576:.1f}MB" if r["size"] else "-"
        lines.append(f"{r['id']:>4}  {r['status']:<8} {r['platform']:<10} {size:>9}  {r['filename'][:50]}")
    emit(rows, "\n".join(lines) if rows else "（没有任务）", ctx.obj["json"])


@task.command("show")
@click.argument("task_id", type=int)
@click.pass_context
def task_show(ctx, task_id):
    row = state.task_get(task_id)
    if not row:
        raise click.ClickException(f"没有任务 {task_id}")
    emit(row, json.dumps(row, ensure_ascii=False, indent=2), ctx.obj["json"])


@task.command("run")
@click.option("--max", "max_tasks", type=int, default=0, help="本次最多执行几个")
@click.pass_context
def task_run(ctx, max_tasks):
    stats = engine.run(max_tasks=max_tasks)
    emit(stats, f"执行 {stats['ran']}，成功 {stats['done']}，失败 {stats['failed']}", ctx.obj["json"])


@task.command("pause")
@click.argument("task_id", type=int)
@click.pass_context
def task_pause(ctx, task_id):
    ok = engine.pause(task_id)
    emit({"task": task_id, "paused": ok}, "已暂停" if ok else "只能暂停排队中的任务", ctx.obj["json"])


@task.command("resume")
@click.argument("task_id", type=int)
@click.pass_context
def task_resume(ctx, task_id):
    ok = engine.resume(task_id)
    emit({"task": task_id, "resumed": ok}, "已恢复排队" if ok else "只有 paused 状态能恢复", ctx.obj["json"])


@task.command("redownload")
@click.argument("task_id", type=int)
@click.pass_context
def task_redownload(ctx, task_id):
    """清掉文件与分片后重新排队（上游 redownload 语义）。"""
    ok = engine.redownload(task_id)
    emit({"task": task_id, "queued": ok}, "已重新排队（旧文件/分片已清）" if ok else "没有该任务", ctx.obj["json"])


@task.command("retry")
@click.argument("task_id", type=int)
@click.pass_context
def task_retry(ctx, task_id):
    ok = engine.retry(task_id)
    emit({"task": task_id, "retried": ok}, "已重新排队" if ok else "只有 failed 状态能重试", ctx.obj["json"])


@task.command("remove")
@click.argument("task_id", type=int)
@click.option("--delete-file", is_flag=True, help="同时删除已落盘文件与分片")
@click.pass_context
def task_remove(ctx, task_id, delete_file):
    ok = engine.remove(task_id, delete_file=delete_file)
    emit({"task": task_id, "removed": ok}, "已删除" if ok else "没有该任务", ctx.obj["json"])


@task.command("worker")
@click.argument("action", type=click.Choice(["start", "stop", "status"]))
@click.pass_context
def task_worker(ctx, action):
    """后台 worker：start 常驻执行排队任务，stop 通知退出，status 看进程。"""
    if action == "start":
        info = engine.start_detached()
        emit(info, f"worker 已启动 pid={info['pid']}" if info["started"] else f"worker 已在跑 pid={info['pid']}",
             ctx.obj["json"])
    elif action == "stop":
        engine.stop_worker()
        emit({"stop": True}, "已发出停止信号（当前任务下个分块处停下）", ctx.obj["json"])
    else:
        emit(engine.worker_status(), json.dumps(engine.worker_status(), ensure_ascii=False), ctx.obj["json"])


@task.command("clean")
@click.pass_context
def task_clean(ctx):
    n = state.task_clear_done()
    emit({"cleared": n}, f"清理 {n} 条已完成/失败任务", ctx.obj["json"])


# ------------------------------------------------------------------ account


@cli.group()
def account():
    """网盘/视频平台多账号（主账号 / 备注 / 增删 / 导出导入）。"""


@account.command("list")
@click.argument("platform", required=False)
@click.pass_context
def account_list(ctx, platform):
    data = accounts.load()
    payload = []
    for plat, node in data.items():
        for i, item in enumerate(node.get("accounts") or []):
            payload.append({"platform": plat, "index": i, "is_primary": bool(item.get("is_primary")),
                            "remark": item.get("remark", ""),
                            "value_len": len(item.get("value", ""))})
    if platform:
        payload = [p for p in payload if p["platform"] == platform]
    lines = [f"{'平台':<10} {'#':>2} {'主':<2} 备注 / 凭据长度"]
    for p in payload:
        lines.append(f"{p['platform']:<10} {p['index']:>2} {'✓' if p['is_primary'] else ' ':2} "
                     f"{p['remark'] or '—'} / {p['value_len']} 字节")
    emit(payload, "\n".join(lines) if payload else "（还没有账号）", ctx.obj["json"])


@account.command("add")
@click.argument("platform")
@click.option("--value", prompt=True, hide_input=True, help="cookie 或 token（不回显）")
@click.option("--remark", default="")
@click.option("--primary", is_flag=True, help="设为主账号")
@click.pass_context
def account_add(ctx, platform, value, remark, primary):
    n = accounts.add(platform, value.strip(), remark=remark, make_primary=primary)
    emit({"platform": platform, "accounts": n}, f"已添加，{platform} 现有 {n} 个账号", ctx.obj["json"])


@account.command("remove")
@click.argument("platform")
@click.argument("index", type=int)
@click.pass_context
def account_remove(ctx, platform, index):
    ok = accounts.remove(platform, index)
    emit({"removed": ok}, "已删除（删主会自动补位）" if ok else "序号不存在", ctx.obj["json"])


@account.command("set-primary")
@click.argument("platform")
@click.argument("index", type=int)
@click.pass_context
def account_set_primary(ctx, platform, index):
    ok = accounts.set_primary(platform, index)
    emit({"primary": ok}, "已设为主账号" if ok else "序号不存在", ctx.obj["json"])


@account.command("remark")
@click.argument("platform")
@click.argument("index", type=int)
@click.argument("text")
@click.pass_context
def account_remark(ctx, platform, index, text):
    ok = accounts.set_remark(platform, index, text)
    emit({"ok": ok}, "已更新备注" if ok else "序号不存在", ctx.obj["json"])


@account.command("export")
@click.argument("target", type=click.Path(dir_okay=False))
@click.pass_context
def account_export(ctx, target):
    path = accounts.export_all(Path(target).expanduser())
    emit({"exported": str(path)}, f"已导出到 {path}（600；本 CLI 为明文导出，YunX 桌面版才是加密备份）",
         ctx.obj["json"])


@account.command("import")
@click.argument("source", type=click.Path(exists=True, dir_okay=False))
@click.option("--replace", is_flag=True)
@click.pass_context
def account_import(ctx, source, replace):
    n = accounts.import_all(Path(source), replace=replace)
    emit({"imported": n}, f"导入 {n} 个账号", ctx.obj["json"])


# ------------------------------------------------------------------ history / favorite / settings


@cli.group()
def history():
    """解析历史（1 小时去重，默认保留 200 条）。"""


@history.command("list")
@click.option("--limit", type=int, default=20)
@click.option("--keyword", default="")
@click.pass_context
def history_list(ctx, limit, keyword):
    rows = state.history_list(limit=limit, keyword=keyword)
    lines = [f"{'平台':<10} {'媒体':>3}  标题" for _ in range(0)]
    lines = []
    for r in rows:
        lines.append(f"{r['platform']:<10} {r['media_count']:>3}  {(r['title'] or r['url'])[:60]}")
    emit(rows, "\n".join(lines) if lines else "（没有历史）", ctx.obj["json"])


@history.command("clear")
@click.pass_context
def history_clear(ctx):
    n = state.history_clear()
    emit({"cleared": n}, f"清空 {n} 条历史", ctx.obj["json"])


@cli.group()
def favorite():
    """链接收藏（URL 唯一，带标签）。"""


@favorite.command("list")
@click.option("--tag", default="")
@click.pass_context
def favorite_list(ctx, tag):
    rows = state.favorite_list(tag=tag)
    emit(rows, "\n".join(f"{r['platform']:<10} {r['tags'] or '-':<10} {(r['title'] or r['url'])[:60]}"
                         for r in rows) or "（没有收藏）", ctx.obj["json"])


@favorite.command("add")
@click.argument("url")
@click.option("--title", default="")
@click.option("--tags", default="")
@click.pass_context
def favorite_add(ctx, url, title, tags):
    platform = media.detect(url)
    state.favorite_add(url, platform, title=title, tags=tags)
    emit({"url": url, "platform": platform}, f"已收藏（{platform}）", ctx.obj["json"])


@favorite.command("remove")
@click.argument("url")
@click.pass_context
def favorite_remove(ctx, url):
    ok = state.favorite_remove(url)
    emit({"removed": ok}, "已取消收藏" if ok else "没有这条收藏", ctx.obj["json"])


@cli.group()
def settings():
    """设置项（并发/线程/目录/画质等）。"""


@settings.command("list")
@click.pass_context
def settings_list(ctx):
    data = state.settings_all()
    emit(data, "\n".join(f"{k} = {v}" for k, v in sorted(data.items())), ctx.obj["json"])


@settings.command("get")
@click.argument("key")
@click.pass_context
def settings_get(ctx, key):
    emit({"key": key, "value": state.setting_get(key)}, state.setting_get(key), ctx.obj["json"])


@settings.command("set")
@click.argument("key")
@click.argument("value")
@click.option("--force", is_flag=True, help="允许写入白名单之外的键")
@click.pass_context
def settings_set(ctx, key, value, force):
    if key not in state.KNOWN_KEYS and not force:
        known = ", ".join(sorted(state.KNOWN_KEYS)[:12])
        raise click.ClickException(f"未知设置键 {key}（上游 SettingsRepository 无此键）；确认要写请加 --force。已知键示例：{known} …")
    # 范围校验（取自上游 SettingsRepository 的取值约束）
    ranges = {"max_concurrent_downloads": (1, 10), "download_threads": (1, 512),
              "history_limit": (10, 100000), "download_speed_limit": (0, 1 << 40)}
    if key in ranges:
        lo, hi = ranges[key]
        try:
            num = int(value)
        except ValueError:
            raise click.ClickException(f"{key} 需要整数")
        if not lo <= num <= hi:
            raise click.ClickException(f"{key} 取值范围 {lo}–{hi}，收到 {num}")
    state.setting_set(key, value)
    emit({"key": key, "value": value}, f"{key} = {value}", ctx.obj["json"])


# ------------------------------------------------------------------ github / magnet


@cli.command("github")
@click.argument("url")
@click.option("--download", is_flag=True)
@click.option("--out", default=None)
@click.pass_context
def github_cmd(ctx, url, download, out):
    """GitHub 仓库信息 / 文件直链 / Release 资产 / 分支归档。"""
    from yunx_ai import github as gh

    result = gh.resolve(url)
    if download:
        ids = []
        for m in result.get("media", []):
            ids.append(state.task_add(platform="github", source=url, title=result.get("title", ""),
                                      kind=m["kind"], filename=m["filename"], url=m["url"],
                                      headers=m.get("headers") or {},
                                      out_dir=str(out or state.setting_get("out_dir")),
                                      size=int(m.get("size") or 0)))
        stats = engine.run()
        emit({"repo": result, "queued": ids, "run": stats}, f"入队 {len(ids)}，成功 {stats['done']}", ctx.obj["json"])
    else:
        emit(result, f"[{result['kind']}] {result['title']}", ctx.obj["json"])


@cli.command("magnet")
@click.argument("link")
@click.option("--out", default=None)
@click.pass_context
def magnet_cmd(ctx, link, out):
    """磁力 / BT 种子 / ed2k（交给本机 P2P 引擎）。"""
    info = magnet_mod.start(link, Path(out or state.setting_get("out_dir")).expanduser())
    emit(info, f"已交给 {info['engine']}，目录 {info['out_dir']}", ctx.obj["json"])


# ------------------------------------------------------------------ announcement / log / 诊断


@cli.group()
def announcement():
    """公告（只读）。"""


@announcement.command("show")
@click.argument("item_id")
@click.pass_context
def announcement_show(ctx, item_id):
    """读公告详情（注意：上游接口会让 viewCount+1）。"""
    from yunx_ai import announcement as ann

    detail = ann.detail(item_id)
    emit(detail, f"{detail['title']}\n\n{detail['content'][:2000]}", ctx.obj["json"])


@announcement.command("list")
@click.pass_context
def announcement_list(ctx):
    """列公告（注意：上游把每次成功调用计入「客户端启动数」，不要轮询）。"""
    from yunx_ai import announcement as ann

    items = ann.list_items()
    emit(items, "\n".join(f"{i.get('id')}  {i.get('title', '')}" for i in items) or "（没有公告）", ctx.obj["json"])


@cli.group()
def log():
    """诊断日志。"""


@log.command("export")
@click.argument("target", type=click.Path(dir_okay=False), default="yunx-ai-diagnostics.zip")
@click.pass_context
def log_export(ctx, target):
    from yunx_ai import diagnostics as diag

    path = diag.export(Path(target).expanduser())
    emit({"path": str(path), "size": path.stat().st_size}, f"已导出 {path}", ctx.obj["json"])


# ------------------------------------------------------------------ 顶层自检


@cli.command("platforms")
@click.pass_context
def platforms_cmd(ctx):
    """列出支持的平台与实测状态。"""
    rows = [{"kind": "video", "platform": p, "verified": True} for p in media.supported()]
    for name, mod in sorted(netdisk_mod.available().items()):
        local = state.setting_get(f"verified.{name}") == "1"
        rows.append({"kind": "netdisk", "platform": name,
                     "verified": bool(getattr(mod, "verified", False)) or local,
                     "verified_source": "code" if getattr(mod, "verified", False) else ("local" if local else "none")})
    emit(rows, "\n".join(f"{r['kind']:<8} {r['platform']:<10} {'✓' if r['verified'] else '未实测'}" for r in rows),
         ctx.obj["json"])


@cli.command("doctor")
@click.pass_context
def doctor_cmd(ctx):
    """自检：ttwid / cookie / ffmpeg / P2P 引擎 / 状态库。"""
    from yunx_ai import douyin, xhs
    from yunx_ai.engine import download as engine_dl

    info = {
        "version": __version__,
        "home": str(HOME),
        "db": str(state.DB_PATH),
        "ttwid": "ok",
        "xhs_cookie": "present" if xhs.load_cookie() else "missing",
        "ffmpeg": engine_dl.ffmpeg_bin() or "missing",
        "p2p_engine": magnet_mod.engine() or "missing",
        "netdisk": sorted(netdisk_mod.available()),
        "accounts": accounts.platforms(),
    }
    try:
        douyin.register_ttwid()
    except Exception as e:
        info["ttwid"] = f"fail: {e}"
    emit(info, "\n".join(f"{k}: {v}" for k, v in info.items()), ctx.obj["json"])


@cli.command("probe")
@click.option("--allow-partial", is_flag=True)
@click.pass_context
def probe_cmd(ctx, allow_partial):
    """端到端探针：抖音固定样例 + 小红书 feed 首条。"""
    from yunx_ai import xhs

    report = {"douyin": None, "xhs": None, "ok": True}
    try:
        r = media.resolve("7720478050299316554")
        report["douyin"] = {"ok": True, "media": [(m["kind"], m.get("size", 0)) for m in r["media"]]}
    except Exception as e:
        report["douyin"] = {"ok": False, "error": str(e)[:160]}
        report["ok"] = False
    try:
        r = media.resolve(xhs.first_feed_url())
        report["xhs"] = {"ok": True, "title": r["title"][:30]}
    except Exception as e:
        report["xhs"] = {"ok": False, "error": str(e)[:160]}
        report["ok"] = False
    emit(report, json.dumps(report, ensure_ascii=False, indent=2), ctx.obj["json"])
    if not report["ok"] and not allow_partial:
        sys.exit(3)


# ------------------------------------------------------------------ REPL


def _repl(ctx) -> None:
    """无子命令时进入 REPL（CLI-Anything 约定）。"""
    try:
        from .utils.repl_skin import ReplSkin  # type: ignore
    except Exception:
        ReplSkin = None
    if ReplSkin is None:
        click.echo("cli-anything-yunx REPL（输入命令，exit 退出）")
        while True:
            try:
                line = input("yunx> ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if line in ("exit", "quit", "q"):
                break
            if not line:
                continue
            try:
                cli.main(args=shlex.split(line), standalone_mode=False)
            except SystemExit:
                pass
            except Exception as e:
                click.echo(f"错误: {e}")
        return
    skin = ReplSkin("yunx", version=__version__)
    skin.print_banner()
    while True:
        try:
            line = input(skin.prompt())
        except (EOFError, KeyboardInterrupt):
            break
        if not line or line.strip() in ("exit", "quit", "q"):
            break
        try:
            cli.main(args=shlex.split(line), standalone_mode=False)
        except SystemExit:
            pass
        except Exception as e:
            click.echo(f"错误: {e}")
    skin.print_goodbye()


def main(argv=None) -> int:
    try:
        return cli.main(args=argv, standalone_mode=True)
    except click.ClickException as e:
        e.show()
        return e.exit_code


if __name__ == "__main__":
    raise SystemExit(main())