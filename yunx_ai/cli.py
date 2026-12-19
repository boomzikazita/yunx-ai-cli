"""yunx-ai 命令行入口。

子命令：
  video <url>        解析视频/图文（7 平台），可 --download
  netdisk <url>      解析网盘分享，--list 列目录，--download 下载
  magnet <link>      磁力/BT/种子，交给本机 P2P 引擎
  github <url>       仓库信息 / 文件直链 / Release 资产
  probe              两平台端到端探针
  doctor             自检（ttwid / cookie / 引擎 / ffmpeg）
  cookie-refresh     从浏览器 profile 导小红书 cookie
  platforms          列出支持的平台与实测状态
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from . import __version__, media, magnet, netdisk
from .core import HOME, FetchError
from .engine import download as engine

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_PARSE = 3
EXIT_NET = 4


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _save_media(result: dict, out_dir: Path, limit: int = 0, video_only: bool = False) -> dict:
    """按统一结构落盘；DASH 分轨会自动合轨（有 ffmpeg 时）。"""
    out_dir = Path(out_dir).expanduser()
    items = result.get("media") or []
    if video_only:
        items = [m for m in items if m["kind"] in ("video", "audio")]
    merge_items = [m for m in items if m.get("merge_from")]
    items = [m for m in items if not m.get("merge_from")]
    if limit > 0:
        items = items[:limit]
    saved: dict[str, Path] = {}
    report = []
    for m in items:
        dest = out_dir / m["filename"]
        url = m["url"]
        try:
            if m.get("quality") == "HLS" or url.split("?")[0].endswith(".m3u8"):
                path = engine.download_hls(url, dest, headers=m.get("headers"))
            else:
                path = engine.download(url, dest, headers=m.get("headers"))
        except Exception as e:
            report.append({"filename": m["filename"], "error": str(e)[:200]})
            continue
        saved[m["kind"]] = path
        report.append({"path": str(path), "kind": m["kind"], "size": path.stat().st_size})
        print(f"✓ {path}  ({path.stat().st_size / 1048576:.2f}MB)", file=sys.stderr)
    for m in merge_items:
        parts = [saved.get(k) for k in m.get("merge_from", [])]
        if not all(parts):
            continue
        dest = out_dir / m["filename"]
        try:
            path = engine.merge(parts[0], parts[1], dest)
            report.append({"path": str(path), "kind": "merged", "size": path.stat().st_size})
            print(f"✓ 合轨 {path}", file=sys.stderr)
        except Exception as e:
            report.append({"merge_error": str(e)[:200]})
    return {"platform": result.get("platform"), "title": result.get("title"), "saved": report}


def cmd_video(args) -> int:
    result = media.resolve(args.url)
    if args.download or args.summary:
        print(f"[{result['platform']}] {result['title']}")
        print(f"  作者: {result.get('author') or '—'}  id: {result['id']}  来源: {result['source']}")
        for m in result["media"]:
            size = f" {m['size'] / 1048576:.1f}MB" if m.get("size") else ""
            print(f"  - {m['kind']} · {m.get('quality', '')}{size} · {m['url'][:90]}")
    if args.download:
        _print(_save_media(result, Path(args.out), args.limit, args.video_only))
    elif not args.summary:
        _print(result)
    return EXIT_OK


def cmd_netdisk(args) -> int:
    mod = netdisk.detect(args.url)
    if not mod:
        known = ", ".join(sorted(netdisk.available())) or "（无）"
        raise ValueError(f"认不出网盘分享链接；已实现：{known}")
    client = mod.client
    share = client.parse(args.url)
    files = share.files
    if args.list or not args.download:
        _print({
            "platform": getattr(mod, "platform", ""),
            "verified": getattr(mod, "verified", False),
            "share_id": share.share_id,
            "title": share.title,
            "files": [{"name": f.name, "size": f.size, "dir": f.is_dir} for f in files],
        })
        if not args.download:
            return EXIT_OK
    if not files:
        print("分享里没有可下载文件", file=sys.stderr)
        return EXIT_PARSE
    out_dir = Path(args.out).expanduser()
    saved = []
    for item in files:
        if item.is_dir:
            continue
        try:
            link = client.direct(share, item)
        except Exception as e:
            saved.append({"name": item.name, "error": str(e)[:200]})
            continue
        try:
            path = engine.download(link.url, out_dir / item.name, headers=link.headers)
            saved.append({"path": str(path), "size": path.stat().st_size})
        except Exception as e:
            saved.append({"name": item.name, "error": str(e)[:200]})
    _print({"platform": getattr(mod, "platform", ""), "saved": saved})
    return EXIT_OK


def cmd_magnet(args) -> int:
    _print(magnet.start(args.link, Path(args.out).expanduser()))
    return EXIT_OK


def cmd_github(args) -> int:
    result = __import__("yunx_ai.github", fromlist=["resolve"]).resolve(args.url)
    if args.download:
        _print(_save_media(result, Path(args.out)))
    else:
        _print(result)
    return EXIT_OK


def cmd_probe(args) -> int:
    from . import cli_probe

    return cli_probe.run(args)


def cmd_doctor(args) -> int:
    from . import douyin, xhs

    info = {"version": __version__, "home": str(HOME)}
    try:
        douyin.register_ttwid(force=bool(args.force))
        info["ttwid"] = "ok"
    except Exception as e:
        info["ttwid"] = f"fail: {e}"
    info["xhs_cookie"] = "present" if xhs.load_cookie() else "missing"
    info["ffmpeg"] = engine.ffmpeg_bin() or "missing"
    info["p2p_engine"] = magnet.engine() or "missing"
    venv = os.environ.get("YUNX_AI_BROWSER_PYTHON", "/home/boom/.dsh/tools/browser-venv/bin/python")
    info["browser_python"] = venv if Path(venv).exists() else "missing"
    info["netdisk"] = sorted(netdisk.available())
    _print(info)
    return EXIT_OK


def cmd_cookie_refresh(args) -> int:
    py = os.environ.get("YUNX_AI_BROWSER_PYTHON", "/home/boom/.dsh/tools/browser-venv/bin/python")
    if not Path(py).exists():
        print(f"找不到带 playwright 的解释器：{py}", file=sys.stderr)
        return EXIT_USAGE
    env = dict(os.environ)
    env.setdefault("PYTHONPATH", str(Path(__file__).resolve().parent.parent))
    return subprocess.run([py, "-m", "yunx_ai.cookie_export", "--profile", args.profile], env=env).returncode


def cmd_platforms(args) -> int:
    table = []
    for name in media.supported():
        mod = media._load(name)
        table.append({"kind": "video", "platform": name, "module": mod.__name__})
    for name, mod in netdisk.available().items():
        table.append({"kind": "netdisk", "platform": name, "verified": getattr(mod, "verified", False)})
    _print(table)
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="yunx-ai", description="云析手法的 CLI：视频 / 网盘 / 磁力 / GitHub")
    ap.add_argument("--version", action="version", version=f"yunx-ai {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("video", help="解析视频/图文（抖音/小红书/B站/快手/微博/AcFun/Pixiv）")
    p.add_argument("url")
    p.add_argument("--download", action="store_true")
    p.add_argument("--summary", action="store_true")
    p.add_argument("--out", default="~/下载/yunx-ai")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--video-only", action="store_true")
    p.set_defaults(func=cmd_video)

    p = sub.add_parser("netdisk", help="解析网盘分享（夸克/UC/迅雷/百度/139/123/115/光鸭/蓝奏）")
    p.add_argument("url")
    p.add_argument("--list", action="store_true", help="只列目录")
    p.add_argument("--download", action="store_true")
    p.add_argument("--out", default="~/下载/yunx-ai")
    p.set_defaults(func=cmd_netdisk)

    p = sub.add_parser("magnet", help="磁力/BT 种子（调用 aria2c/gopeed）")
    p.add_argument("link")
    p.add_argument("--out", default="~/下载/yunx-ai")
    p.set_defaults(func=cmd_magnet)

    p = sub.add_parser("github", help="GitHub 仓库/文件/Release")
    p.add_argument("url")
    p.add_argument("--download", action="store_true")
    p.add_argument("--out", default="~/下载/yunx-ai")
    p.set_defaults(func=cmd_github)

    p = sub.add_parser("probe", help="端到端探针")
    p.add_argument("--douyin-id", default=None)
    p.add_argument("--allow-partial", action="store_true")
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("doctor", help="自检")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("cookie-refresh", help="导出小红书 cookie")
    p.add_argument("--profile", default=os.path.expanduser("~/.dsh/im/xhs_profile"))
    p.set_defaults(func=cmd_cookie_refresh)

    p = sub.add_parser("platforms", help="列出支持的平台")
    p.set_defaults(func=cmd_platforms)

    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except FetchError as e:
        print(f"网络/页面错误: {e}", file=sys.stderr)
        return EXIT_NET
    except (ValueError, RuntimeError) as e:
        print(f"错误: {e}", file=sys.stderr)
        return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())