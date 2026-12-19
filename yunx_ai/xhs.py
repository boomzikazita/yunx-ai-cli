"""小红书解析：登录 cookie + 分享页 __INITIAL_STATE__（纯 HTTP）。

手法来自 tidain/YunX-Desktop 的 XhsParser（AGPL-3.0，本项目按行为重写，未复制代码）。
要点：未登录一律被 302 到 /login 或 website-login/captcha；xsec_token 必须原样带上；
state 里混着 undefined / new Map([])，要先清洗；视频按 h265(无水印) → h264 → av1 取；
图集把带处理规格的地址换算成 sns-img-bd 原图，404/410 才回退。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from .core import (
    UA_CHROME,
    FetchError,
    extract_json_after,
    fetch_text,
    request,
    safe_name,
    HOME,
)

HOME_URL = "https://www.xiaohongshu.com"
IMAGE_CDN = "https://sns-img-bd.xhscdn.com"
LOGIN_WALL = ("/login", "website-login", "captcha")
STREAM_ORDER = (("h265", "H.265"), ("h264", "H.264"), ("av1", "AV1"), ("h266", "H.266"))
MISSING_STATUS = {404, 410}
MEDIA_HEADERS = {"User-Agent": UA_CHROME, "Referer": f"{HOME_URL}/"}

_EXPLORE_RE = re.compile(r"xiaohongshu\.com/(?:explore|discovery/item|discovery)/([0-9a-zA-Z]{10,})")
_SHORT_RE = re.compile(r"xhslink\.(?:com|cn)/[A-Za-z0-9._?%&+=/#@\-]+")


def load_cookie() -> str | None:
    """Cookie 来源优先级：环境变量 → YUNX_AI_HOME/xhs_cookie.txt → ~/.dsh/yunx-ai/ → ~/.dsh/.xhs_cookie。"""
    # 顺序：本工具自己刷新的 cookie 优先（环境变量里那份常年过期）
    raw = ""
    candidates = [
        HOME / "xhs_cookie.txt",
        Path.home() / ".dsh" / "yunx-ai" / "xhs_cookie.txt",
    ]
    for p in candidates:
        if p.is_file():
            raw = p.read_text(encoding="utf-8").strip()
            if raw:
                break
    if not raw:
        raw = os.environ.get("XHS_COOKIE", "").strip()
    if not raw:
        legacy = Path.home() / ".dsh" / ".xhs_cookie"
        if legacy.is_file():
            raw = legacy.read_text(encoding="utf-8").strip()
    if not raw:
        return None
    # 只给了 web_session 的值时补上名字
    return raw if "=" in raw else f"web_session={raw}"


def detect_target(url: str) -> tuple[str, str]:
    """返回 (note_id, 原查询串含 xsec_token)。短链先跟随一次重定向。"""
    text = (url or "").strip()
    if _SHORT_RE.search(text):
        resp = request(text, headers={"User-Agent": UA_CHROME}, follow=False)
        text = resp.header("Location") or text
    m = _EXPLORE_RE.search(text)
    if not m:
        m = re.search(r"\b([0-9a-f]{24})\b", text)
    if not m:
        raise FetchError(f"识别不出小红书笔记：{url}")
    note_id = m.group(1)
    query = text.split("?", 1)[1] if "?" in text else ""
    return note_id, query


def first_feed_url(cookie: str | None = None) -> str:
    """从首页 feed 里取一条带 xsec_token 的笔记链接（探针用）。"""
    cookie = cookie or load_cookie()
    if not cookie:
        raise FetchError("没有小红书 cookie")
    html = _get_page(f"{HOME_URL}/explore", cookie)
    pairs = re.findall(r'/explore/([0-9a-zA-Z]{20,})\?xsec_token=([A-Za-z0-9_%\-]+)', html)
    if not pairs:
        raise FetchError("首页 feed 里没有笔记链接（cookie 可能失效）")
    note_id, token = pairs[0]
    return f"{HOME_URL}/explore/{note_id}?xsec_token={token}&xsec_source=pc_feed"


def _get_page(url: str, cookie: str | None, ua: str = UA_CHROME, extra: dict | None = None) -> str:
    headers = {"User-Agent": ua, "Referer": f"{HOME_URL}/"}
    if cookie:
        headers["Cookie"] = cookie
    if extra:
        headers.update(extra)
    resp = fetch_text(url, headers=headers)
    final = resp.url
    if any(mark in final for mark in LOGIN_WALL):
        raise FetchError("小红书要求登录（被 302 到登录/验证页）——请先导出有效 cookie")
    return resp.text


def _state_note(html: str, note_id: str) -> dict:
    state = extract_json_after(html, "window.__INITIAL_STATE__=")
    detail_map = ((state.get("note") or {}).get("noteDetailMap")) or {}
    entry = detail_map.get(note_id) or {}
    note = entry.get("note") or {}
    if not note:
        raise FetchError("页面里没有该笔记数据（可能已删除或页面改版）")
    return note


def dewatermark(raw: str) -> str:
    """带处理规格的图地址 → sns-img-bd 原图（去掉时间戳桶/散列两段与 ! 后规格）。"""
    if not raw:
        return raw
    rest = raw.split("://", 1)[-1].split("/", 1)[-1]
    parts = rest.split("/")[2:]
    ident = "/".join(parts).split("!")[0]
    return f"{IMAGE_CDN}/{ident}" if ident else raw


def _probe_missing(url: str) -> bool:
    try:
        resp = request(url, method="HEAD", headers=MEDIA_HEADERS, timeout=15)
    except FetchError:
        return False
    return resp.status in MISSING_STATUS


def _pick_image(item: dict) -> str:
    for key in ("urlDefault", "url", "urlSizeLarge", "urlPre"):
        val = item.get(key) or ""
        if val:
            return val
    return ""


def resolve(url: str) -> dict:
    """解析一条小红书笔记（图文或视频），返回统一 JSON 结构。"""
    note_id, query = detect_target(url)
    cookie = load_cookie()
    if not cookie:
        raise FetchError("没有小红书 cookie：请先跑 `yunx-ai cookie-refresh` 或设置 XHS_COOKIE")

    qs = f"?{query}" if query else ""
    errors = []
    note = None
    for path, ua, extra in (
        (f"/explore/{note_id}{qs}", UA_CHROME, None),
        (f"/discovery/item/{note_id}{qs}", UA_IPHONE_SAFARI, {
            "origin": HOME_URL,
            "x-requested-with": "XMLHttpRequest",
            "sec-fetch-site": "same-origin",
            "sec-fetch-mode": "cors",
            "sec-fetch-dest": "empty",
        }),
    ):
        try:
            html = _get_page(HOME_URL + path, cookie, ua=ua, extra=extra)
            note = _state_note(html, note_id)
            break
        except FetchError as e:
            errors.append(f"{path.split('?')[0]}: {e}")
    if note is None:
        raise FetchError("小红书解析失败：" + "；".join(errors))

    desc = (note.get("desc") or "").strip()
    title = (note.get("title") or "").strip() or desc[:40]
    user = note.get("user") or {}
    base = safe_name(title or desc, 60) or f"xhs_{note_id}"

    media: list[dict] = []
    stream = ((note.get("video") or {}).get("media") or {}).get("stream") or {}
    picked = None
    for key, label in STREAM_ORDER:
        arr = stream.get(key) or []
        if arr:
            first = arr[0] or {}
            vid = first.get("masterUrl") or first.get("master_url") or ""
            if vid:
                picked = (vid, label)
                break
    if picked:
        media.append({
            "kind": "video",
            "url": picked[0],
            "quality": picked[1],
            "size": 0,
            "filename": f"{base}.mp4",
        })
    else:
        images = note.get("imageList") or []
        for i, img in enumerate(images):
            raw = _pick_image(img)
            if not raw:
                continue
            clean = dewatermark(raw)
            if clean == raw:
                use, note_txt = raw, ""
            elif _probe_missing(clean):
                use, note_txt = raw, "原图缺失，已回退平台地址"
            else:
                use, note_txt = clean, ""
            media.append({
                "kind": "image",
                "url": use,
                "quality": "原图" if not note_txt else "平台图",
                "size": 0,
                "filename": f"{base}_{i + 1}.jpg",
                "note": note_txt,
            })

    for m in media:
        m["headers"] = MEDIA_HEADERS
    return {
        "platform": "xhs",
        "id": note_id,
        "url": url,
        "title": title[:80],
        "desc": desc,
        "author": user.get("nickname") or user.get("nickName") or "",
        "cover": (media[0]["url"] if media else ""),
        "type": note.get("type") or "",
        "media": media,
        "source": "xhs-ssr-http",
    }


UA_IPHONE_SAFARI = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)