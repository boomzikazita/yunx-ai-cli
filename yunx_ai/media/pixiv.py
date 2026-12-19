"""Pixiv 解析：ajax/illust/<id> 与 /pages 取原图；i.pximg.net 必须带 Referer，否则 403。

需要登录的内容（R-18、仅关注可见）从 cred("pixiv") 取 Cookie；没有就只拿公开作品。
"""

from __future__ import annotations

import json
import re

from ..core import UA_CHROME, FetchError, fetch_text, safe_name
from ..netdisk.base import cred

_ID = re.compile(r"pixiv\.net/(?:artworks|i)/(\d+)")
_ID2 = re.compile(r"pixiv\.me/(\d+)")
MEDIA_HEADERS = {"User-Agent": UA_CHROME, "Referer": "https://www.pixiv.net/"}


def _headers() -> dict:
    h = dict(MEDIA_HEADERS)
    ck = cred("pixiv")
    if isinstance(ck, str) and ck:
        h["Cookie"] = ck
    return h


def _ajax(path: str) -> dict:
    resp = fetch_text(f"https://www.pixiv.net/ajax/{path}", headers=_headers())
    try:
        data = json.loads(resp.text)
    except json.JSONDecodeError as e:
        raise FetchError(f"Pixiv 接口返回不是 JSON：{e}") from e
    if data.get("error"):
        raise FetchError(f"Pixiv 报错：{data.get('message')}")
    return data.get("body") or {}


def resolve(url: str) -> dict:
    m = _ID.search(url) or _ID2.search(url)
    if not m:
        raise FetchError(f"识别不出 Pixiv 作品：{url}")
    illust_id = m.group(1)
    info = _ajax(f"illust/{illust_id}")
    pages = _ajax(f"illust/{illust_id}/pages")

    title = info.get("title") or info.get("illustTitle") or ""
    base = safe_name(title or f"pixiv_{illust_id}", 60)
    media = []
    for i, page in enumerate(pages if isinstance(pages, list) else []):
        original = ((page or {}).get("urls") or {}).get("original") or ""
        if not original:
            continue
        ext = original.rsplit(".", 1)[-1] if "." in original else "jpg"
        media.append({"kind": "image", "url": original, "quality": "原图", "size": 0,
                      "filename": f"{base}_{i + 1}.{ext}"})
    if not media:
        original = ((info.get("urls") or {}).get("original")) or ""
        if original:
            media.append({"kind": "image", "url": original, "quality": "原图", "size": 0,
                          "filename": f"{base}.jpg"})
    if not media:
        raise FetchError("Pixiv 没取到图片直链（可能需要登录）")

    for item in media:
        item["headers"] = _headers()
    return {
        "platform": "pixiv",
        "id": illust_id,
        "url": url,
        "title": title[:80],
        "desc": (info.get("description") or "")[:2000],
        "author": (info.get("userName") or ""),
        "cover": ((info.get("urls") or {}).get("regular") or ""),
        "media": media,
        "source": "pixiv-ajax",
    }