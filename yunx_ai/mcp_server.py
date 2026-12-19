"""MCP server（stdio，JSON-RPC 2.0 换行分隔，零第三方依赖）。

注册到 DSH 的写法见 docs/DEPLOY.md；工具名会变成 mcp__yunx__<tool>。
"""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path
from typing import Any

from . import __version__, resolve as resolve_any
from .core import FetchError, download as download_one

SERVER_NAME = "yunx"
PROTOCOL_FALLBACK = "2025-06-18"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "resolve",
        "description": "解析抖音或小红书链接，返回标题/作者/媒体直链（免付费，纯 HTTP）。",
        "inputSchema": {
            "type": "object",
            "properties": {"url": {"type": "string", "description": "分享链接、短链、整段分享文案或作品 id"}},
            "required": ["url"],
        },
    },
    {
        "name": "download",
        "description": "解析并下载媒体到本地目录，返回保存路径。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "同 resolve"},
                "out_dir": {"type": "string", "description": "保存目录，默认 ~/下载/yunx-ai"},
                "limit": {"type": "integer", "description": "最多下载几个媒体，0 表示全部"},
                "video_only": {"type": "boolean", "description": "只下载视频"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "netdisk",
        "description": "解析网盘分享链接（夸克/UC/迅雷/百度/139/123/115/光鸭/蓝奏/蓝奏优享），返回目录与直链。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "网盘分享链接（可带提取码）"},
                "download": {"type": "boolean", "description": "是否下载到本地"},
                "out_dir": {"type": "string", "description": "保存目录"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "github",
        "description": "GitHub 仓库信息 / 文件直链 / Release 资产 / 分支归档。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "download": {"type": "boolean"},
                "out_dir": {"type": "string"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "magnet",
        "description": "磁力/BT 种子/ed2k，交给本机 P2P 引擎（aria2c 优先）。",
        "inputSchema": {
            "type": "object",
            "properties": {"link": {"type": "string"}, "out_dir": {"type": "string"}},
            "required": ["link"],
        },
    },
    {
        "name": "probe",
        "description": "端到端健康检查：抖音固定样例 + 小红书 feed 首条，返回各项是否可用。",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _text(payload: Any, is_error: bool = False) -> dict:
    body = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=2)
    return {"content": [{"type": "text", "text": body}], "isError": is_error}


def _generic(name: str, args: dict) -> dict:
    """netdisk / github / magnet 的薄封装：复用 CLI 的实现，不强求下载。"""
    from . import media, magnet, netdisk
    from types import SimpleNamespace

    if name == "netdisk":
        mod = netdisk.detect(args["url"])
        if not mod:
            return _text({"error": "认不出网盘平台"}, is_error=True)
        share = mod.client.parse(args["url"])
        listing = {
            "platform": mod.platform, "verified": mod.verified, "title": share.title,
            "files": [{"name": f.name, "size": f.size, "dir": f.is_dir} for f in share.files],
        }
        if not args.get("download"):
            return _text(listing)
        out = Path(args.get("out_dir") or "~/下载/yunx-ai").expanduser()
        saved = []
        for item in share.files:
            if item.is_dir:
                continue
            link = mod.client.direct(share, item)
            path = download_one(link.url, out, item.name, headers=link.headers)
            saved.append({"path": str(path), "size": path.stat().st_size})
        listing["saved"] = saved
        return _text(listing)

    if name == "github":
        from . import github as gh

        result = gh.resolve(args["url"])
        if not args.get("download"):
            return _text(result)
        out = Path(args.get("out_dir") or "~/下载/yunx-ai").expanduser()
        saved = []
        for m in result.get("media", []):
            path = download_one(m["url"], out, m["filename"], headers=m.get("headers"))
            saved.append({"path": str(path), "size": path.stat().st_size})
        return _text({"title": result.get("title"), "saved": saved})

    return _text(magnet.start(args["link"], Path(args.get("out_dir") or "~/下载/yunx-ai").expanduser()))


def call_tool(name: str, args: dict) -> dict:
    if name == "resolve":
        return _text(resolve_any(args["url"]))
    if name == "download":
        result = resolve_any(args["url"])
        media = result["media"]
        if args.get("video_only"):
            media = [m for m in media if m["kind"] == "video"]
        limit = int(args.get("limit") or 0)
        if limit > 0:
            media = media[:limit]
        if not media:
            return _text({"error": "没有可下载的媒体"}, is_error=True)
        out = Path(args.get("out_dir") or "~/下载/yunx-ai").expanduser()
        saved = []
        for m in media:
            path = download_one(m["url"], out, m["filename"], headers=m.get("headers"))
            saved.append({"path": str(path), "kind": m["kind"], "size": path.stat().st_size})
        return _text({"platform": result["platform"], "title": result["title"], "saved": saved})
    if name in ("netdisk", "github", "magnet"):
        return _generic(name, args)
    if name == "probe":
        from .cli import cmd_probe
        from types import SimpleNamespace
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            cmd_probe(SimpleNamespace(douyin_id=None, allow_partial=True))
        return _text(buf.getvalue())
    raise KeyError(f"未知工具：{name}")


def handle(msg: dict) -> dict | None:
    method = msg.get("method")
    msg_id = msg.get("id")
    if method == "initialize":
        version = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL_FALLBACK
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": __version__},
                "instructions": "免付费解析抖音/小红书：resolve 取元数据与直链，download 落盘。",
            },
        }
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name", "")
        arguments = params.get("arguments") or {}
        try:
            return {"jsonrpc": "2.0", "id": msg_id, "result": call_tool(name, arguments)}
        except (FetchError, ValueError, KeyError) as e:
            return {"jsonrpc": "2.0", "id": msg_id, "result": _text({"error": str(e)}, is_error=True)}
        except Exception as e:  # 兜底：不让 server 因单次调用崩掉
            traceback.print_exc(file=sys.stderr)
            return {"jsonrpc": "2.0", "id": msg_id, "result": _text({"error": f"{type(e).__name__}: {e}"}, is_error=True)}
    if method in ("resources/list", "prompts/list"):
        key = "resources" if method.startswith("resources") else "prompts"
        return {"jsonrpc": "2.0", "id": msg_id, "result": {key: []}}
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            print(json.dumps({"jsonrpc": "2.0", "id": None,
                              "error": {"code": -32700, "message": "Parse error"}}), flush=True)
            continue
        reply = handle(msg)
        if reply is not None:
            print(json.dumps(reply, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    serve()