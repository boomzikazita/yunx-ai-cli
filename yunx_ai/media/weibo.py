"""微博解析：m.weibo.cn 详情接口（视频 / 图集 / Live Photo）。

端点与取值口径来自 YunX 的 WeiboParser：
- `https://m.weibo.cn/statuses/show?id=<id>&_=<ts>`（iPhone UA + Referer 详情页 + Origin m.weibo.cn）
- 视频在 `page_info.media_info`（stream_url / mp4_*_mp4 多档）
- 图集在 `pics[].large.url`
- 需要登录的（私密/仅粉丝可见）直接报错，不伪造。
"""

from __future__ import annotations

import re
import time

from ..core import UA_IPHONE, FetchError, fetch_text, request, safe_name

_ID = (
    re.compile(r"weibo\.com/tv/show/(\d+:\d+)"),
    re.compile(r"h5\.video\.weibo\.com/show/(\d+:\d+)"),
    re.compile(r"m\.weibo\.cn/detail/(\d+)"),
    re.compile(r"weibo\.com/\d+/([A-Za-z0-9]+)"),
    re.compile(r"m\.weibo\.cn/status/(\d+)"),
)
MEDIA_HEADERS = {"User-Agent": UA_IPHONE, "Referer": "https://weibo.com/"}


def _detect(url: str) -> tuple[str, str]:
    text = url.strip()
    if "b23.tv" in text or text.startswith("http") and "weibo" not in text:
        resp = request(text, headers={"User-Agent": UA_IPHONE}, follow=False)
        text = resp.header("Location") or text
    for pat in _ID:
        m = pat.search(text)
        if m:
            ident = m.group(1)
            # tv/show 与 h5 的 id 形如 1034:5219576057888981，接口要的是冒号后的 mid
            if ":" in ident:
                return "mid", ident.split(":", 1)[1]
            return ("mid" if ident.isdigit() else "bid"), ident
    raise FetchError(f"识别不出微博链接：{url}")


def _api(identifier: str) -> dict:
    import json

    url = f"https://m.weibo.cn/statuses/show?id={identifier}&_={int(time.time() * 1000)}"
    resp = fetch_text(url, headers={
        "User-Agent": UA_IPHONE,
        "Referer": f"https://m.weibo.cn/detail/{identifier}",
        "origin": "https://m.weibo.cn",
        "X-Requested-With": "XMLHttpRequest",
    })
    try:
        return json.loads(resp.text)
    except json.JSONDecodeError as e:
        raise FetchError(f"微博接口返回不是 JSON（可能被风控）：{e}") from e


def _media_urls(data: dict) -> list[tuple[str, str]]:
    """返回 [(url, quality)]，视频优先。"""
    page = (data.get("page_info") or {})
    out: list[tuple[str, str]] = []
    info = page.get("media_info") or {}
    for key in ("mp4_1080p_mp4", "mp4_720p_mp4", "mp4_hd_url", "mp4_sd_url", "stream_url_hd", "stream_url"):
        val = info.get(key)
        if val:
            out.append((val.replace("http://", "https://"), key))
    if not out and page.get("urls"):
        for key, val in (page.get("urls") or {}).items():
            if isinstance(val, str) and val.startswith("http"):
                out.append((val.replace("http://", "https://"), key))
    return out


def resolve(url: str) -> dict:
    kind, identifier = _detect(url)
    data = _api(identifier)
    if not data or data.get("ok") == 0:
        raise FetchError("微博接口没返回数据（可能已删除或需要登录）")
    text = re.sub(r"<[^>]+>", "", data.get("text") or "").strip()
    user = data.get("user") or {}
    base = safe_name(text or f"weibo_{identifier}", 60)

    media: list[dict] = []
    hd = _media_urls(data)
    if hd:
        chosen_url, quality = hd[0]
        media.append({
            "kind": "video", "url": chosen_url, "quality": quality,
            "size": 0, "filename": f"{base}.mp4",
        })
    for i, pic in enumerate(data.get("pics") or []):
        large = (pic.get("large") or {}).get("url") or ""
        if not large:
            continue
        media.append({
            "kind": "image", "url": large.replace("http://", "https://"),
            "quality": "原图", "size": 0, "filename": f"{base}_{i + 1}.jpg",
        })

    for m in media:
        m["headers"] = MEDIA_HEADERS
    return {
        "platform": "weibo",
        "id": identifier,
        "url": url,
        "title": text[:80],
        "desc": text,
        "author": user.get("screen_name") or "",
        "cover": (data.get("page_info") or {}).get("page_pic", {}).get("url", "").replace("http://", "https://"),
        "media": media,
        "source": "weibo-m-api",
    }