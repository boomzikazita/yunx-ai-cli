"""B 站解析：view 接口取 cid → playurl 取 DASH 分轨（没有登录态时降级到 durl 单文件）。

- 高清（1080P+）需要登录 cookie，从 cred("bilibili") 读；没有就取匿名能拿到的最高档。
- DASH 会返回 video/audio 两条，engine.merge 用 ffmpeg 合轨；没有 ffmpeg 时两条都留着并提示。
"""

from __future__ import annotations

import json
import re

from ..core import UA_CHROME, FetchError, fetch_text, request, safe_name
from ..netdisk.base import cred

_BV = re.compile(r"bilibili\.com/video/(BV[0-9A-Za-z]+)")
_AV = re.compile(r"bilibili\.com/video/av(\d+)")
_SHORT = re.compile(r"b23\.tv/([0-9A-Za-z]+)")
_PAGE = re.compile(r"[?&]p=(\d+)")
MEDIA_HEADERS = {"User-Agent": UA_CHROME, "Referer": "https://www.bilibili.com/"}


def _api(path: str, params: dict) -> dict:
    from urllib.parse import urlencode

    ck = cred("bilibili")
    headers = {"User-Agent": UA_CHROME, "Referer": "https://www.bilibili.com/"}
    if isinstance(ck, str) and ck:
        headers["Cookie"] = ck
    url = f"https://api.bilibili.com{path}?{urlencode(params)}"
    resp = fetch_text(url, headers=headers)
    data = json.loads(resp.text)
    if data.get("code") not in (0, None):
        raise FetchError(f"B站接口错误 {data.get('code')}: {data.get('message')}")
    return data.get("data") or data


def _target(url: str) -> tuple[str, int]:
    text = url
    m = _SHORT.search(text)
    if m:
        resp = request(text, headers=MEDIA_HEADERS, follow=False)
        text = resp.header("Location") or text
    page = int(_PAGE.search(text).group(1)) if _PAGE.search(text) else 1
    m = _BV.search(text)
    if m:
        return f"bvid={m.group(1)}", page
    m = _AV.search(text)
    if m:
        return f"aid={m.group(1)}", page
    raise FetchError(f"识别不出 B 站视频号：{url}")


def resolve(url: str) -> dict:
    query, page = _target(url)
    key, value = query.split("=", 1)
    view = _api("/x/web-interface/view", {key: value})
    cid = view.get("cid")
    if page > 1:
        pages = view.get("pages") or []
        if page <= len(pages):
            cid = pages[page - 1].get("cid")
    title = (view.get("title") or "")
    if page > 1:
        pages = view.get("pages") or []
        if page <= len(pages):
            title += " P" + str(page) + " " + (pages[page - 1].get("part") or "")

    play = _api("/x/player/playurl", {
        "bvid": view.get("bvid") or "",
        "cid": cid or "",
        "fnval": 16, "fnver": 0, "fourk": 1,
    })
    base = safe_name(title, 60)
    media: list[dict] = []
    dash = play.get("dash") or {}
    if dash.get("video"):
        videos = sorted(dash["video"], key=lambda v: (v.get("id") or 0), reverse=True)
        audio = sorted(dash.get("audio") or [], key=lambda a: (a.get("id") or 0), reverse=True)
        if videos:
            media.append({"kind": "video", "url": videos[0].get("baseUrl") or "",
                          "quality": f"dash-{videos[0].get('id')}", "size": 0,
                          "filename": f"{base}.video.m4s"})
        if audio:
            media.append({"kind": "audio", "url": audio[0].get("baseUrl") or "",
                          "quality": f"dash-{audio[0].get('id')}", "size": 0,
                          "filename": f"{base}.audio.m4s"})
        if len(media) == 2:
            media.append({"kind": "video", "url": "", "quality": "merge",
                          "size": 0, "filename": f"{base}.mp4",
                          "merge_from": ["video", "audio"]})
    else:
        durl = play.get("durl") or []
        for i, seg in enumerate(durl):
            media.append({"kind": "video", "url": seg.get("url") or "",
                          "quality": f"durl-{play.get('quality')}", "size": seg.get("size") or 0,
                          "filename": f"{base}{'' if len(durl) == 1 else f'_{i + 1}'}.mp4"})
    media = [m for m in media if m.get("url") or m.get("merge_from")]
    if not media:
        raise FetchError("B站没有取到可下载流（可能需要登录或该视频受限）")

    for m in media:
        m["headers"] = MEDIA_HEADERS
    return {
        "platform": "bilibili",
        "id": view.get("bvid") or value,
        "url": url,
        "title": title[:80],
        "desc": (view.get("desc") or "")[:2000],
        "author": (view.get("owner") or {}).get("name") or "",
        "cover": view.get("pic") or "",
        "media": media,
        "source": "bilibili-api",
    }