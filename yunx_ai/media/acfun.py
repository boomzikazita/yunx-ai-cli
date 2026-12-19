"""AcFun 解析：quickViewId=videoInfo_new 的 ajaxpipe 页内嵌 window.videoInfo。

该 JSON 被转义两层（`\\"` → `\"` → `"`），与 YunX AcFunParser 的处理一致。
"""

from __future__ import annotations

import json
import re

from ..core import UA_CHROME, FetchError, fetch_text, safe_name

_ID = re.compile(r"acfun\.cn/v/ac(\d+)")
MEDIA_HEADERS = {"User-Agent": UA_CHROME, "Referer": "https://www.acfun.cn/"}


def _unescape(text: str) -> str:
    return text.replace('\\\\"', '\\"').replace('\\"', '"').replace("\\\\/", "/")


def _find_m3u8(node) -> str:
    """深度优先找出第一个 .m3u8 直链（videoInfo 里转码清单结构随版本变，不用固定路径）。"""
    if isinstance(node, str):
        return node if ".m3u8" in node and node.startswith("http") else ""
    if isinstance(node, dict):
        for value in node.values():
            found = _find_m3u8(value)
            if found:
                return found
    if isinstance(node, list):
        for value in node:
            found = _find_m3u8(value)
            if found:
                return found
    return ""


def resolve(url: str) -> dict:
    m = _ID.search(url)
    if not m:
        raise FetchError(f"识别不出 AcFun 视频：{url}")
    ac_id = m.group(1)
    page = fetch_text(
        f"https://www.acfun.cn/v/ac{ac_id}?quickViewId=videoInfo_new&ajaxpipe=1",
        headers={"User-Agent": UA_CHROME, "Referer": "https://www.acfun.cn/"},
    )
    idx = page.text.find("window.videoInfo")
    if idx < 0:
        raise FetchError("AcFun 页面里没有 videoInfo（可能已删除或改版）")
    tail = page.text[idx:]
    tail = tail[tail.find("=") + 1:]
    tail = tail.split("</script>")[0].strip().rstrip(";")
    try:
        info = json.loads(_unescape(tail))
    except json.JSONDecodeError as e:
        raise FetchError(f"AcFun videoInfo 解析失败：{e}") from e

    title = info.get("title") or ""
    m3u8 = _find_m3u8(info)
    if not m3u8:
        raise FetchError("AcFun 没取到 m3u8 流地址")
    base = safe_name(title or f"acfun_{ac_id}", 60)
    media = [{
        "kind": "video", "url": m3u8, "quality": "HLS",
        "size": 0, "filename": f"{base}.mp4", "headers": MEDIA_HEADERS,
    }]
    return {
        "platform": "acfun",
        "id": ac_id,
        "url": url,
        "title": title[:80],
        "desc": info.get("description") or "",
        "author": (info.get("user") or {}).get("name") or "",
        "cover": info.get("coverUrl") or "",
        "media": media,
        "source": "acfun-ajaxpipe",
    }