"""快手解析：入口页先跳一次 → 移动端作品页 window.INIT_STATE → photo 节点。

两个必须照抄的细节（YunX KuaishouParser 实测）：
- 必须 iPhone UA + Referer `https://v.kuaishou.com/`，否则返回桌面 SPA，页面里没有 INIT_STATE；
- 长短视频统一按 `/fw/photo/` 请求。
"""

from __future__ import annotations

import json
import re

from ..core import UA_IPHONE, FetchError, extract_json_after, fetch_text, request, safe_name

_SHORT = re.compile(r"(?:v\.kuaishou\.com|kuaishou\.com/f|chenzhongtech\.com)/")
MEDIA_HEADERS = {"User-Agent": UA_IPHONE, "Referer": "https://v.kuaishou.com/"}


def _page_url(url: str) -> str:
    text = url if url.startswith("http") else f"https://{url}"
    resp = request(text, headers=MEDIA_HEADERS, follow=False)
    return (resp.header("Location") or text).replace("/fw/long-video/", "/fw/photo/")


def _first_photo(state: dict) -> dict:
    for value in state.values():
        if isinstance(value, dict) and value.get("photo"):
            return value["photo"]
    raise FetchError("window.INIT_STATE 里没有作品数据")


def _url_of(nodes) -> str:
    for node in nodes or []:
        url = (node or {}).get("url") or ""
        if url:
            return url
    return ""


def resolve(url: str) -> dict:
    target = _page_url(url)
    page = fetch_text(target, headers=MEDIA_HEADERS)
    state = extract_json_after(page.text, "window.INIT_STATE")
    photo = _first_photo(state)

    title = photo.get("caption") or ""
    user = photo.get("userName") or ""
    user = user.replace("\u3164", "").strip()
    base = safe_name(title or f"kuaishou_{photo.get('id', '')}", 60)

    media: list[dict] = []
    mv = _url_of(photo.get("mainMvUrls"))
    if mv:
        media.append({"kind": "video", "url": mv, "quality": "无水印",
                      "size": 0, "filename": f"{base}.mp4"})
    atlas = photo.get("atlas") or {}
    cdn_list = atlas.get("cdnList") or []
    cdn = (cdn_list[0] or {}).get("cdn", "") if cdn_list else ""
    if cdn:
        for i, route in enumerate(atlas.get("list") or []):
            if route:
                media.append({"kind": "image", "url": f"https://{cdn}/{route}",
                              "quality": "原图", "size": 0,
                              "filename": f"{base}_{i + 1}.jpg"})

    if not media:
        # 图集/单图作品：mainMvUrls 为空，atlas 也可能缺失，退到封面图（非原图，明确标注）
        for i, node in enumerate(photo.get("coverUrls") or []):
            url = (node or {}).get("url") or ""
            if url:
                media.append({"kind": "image", "url": url, "quality": "封面（原图不可得）",
                              "size": 0, "filename": f"{base}_{i + 1}.jpg"})

    for m in media:
        m["headers"] = MEDIA_HEADERS
    return {
        "platform": "kuaishou",
        "id": str(photo.get("id") or ""),
        "url": url,
        "title": title[:80],
        "desc": title,
        "author": user,
        "cover": _url_of(photo.get("coverUrls")),
        "media": media,
        "source": "kuaishou-init-state",
    }