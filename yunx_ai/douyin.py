"""抖音解析：匿名 ttwid → 分享页 _ROUTER_DATA → play 端点（无水印直链）。

手法来自 tidain/YunX-Desktop 的 DouyinParser（AGPL-3.0，本项目按行为重写，未复制代码）。
与 YunX 的差异：YunX 主路线是隐藏 WebView（因 2026-10 起纯 HTTP 遇 acrawler 挑战），
本机实测“新注册的 ttwid + 分享页”可拿到完整数据，故这里走纯 HTTP，不依赖浏览器。
"""

from __future__ import annotations

import json
import re
from urllib.parse import urlparse

from .core import (
    UA_IPHONE,
    FetchError,
    cache_path,
    extract_json_after,
    fetch_text,
    read_cache,
    request,
    safe_name,
    write_cache,
)

TTWID_ENDPOINT = "https://ttwid.bytedance.com/ttwid/union/register/"
TTWID_BODY = b'{"region":"cn","aid":1768,"needFid":false,"service":"www.iesdouyin.com","union":true,"fid":""}'
TTWID_TTL = 12 * 3600
PLAY_RATIOS = ("1080p", "720p", "540p", "360p")
MEDIA_HEADERS = {"User-Agent": UA_IPHONE, "Referer": "https://www.douyin.com/"}

_ID_PATTERNS = (
    re.compile(r"douyin\.com/(?:video|note|slides)/(\d{10,})"),
    re.compile(r"modal_id=(\d{10,})"),
    re.compile(r"iesdouyin\.com/share/(?:video|note|slides)/(\d{10,})"),
    re.compile(r"^\s*(\d{15,})\s*$"),
)


def _extract_ttwid(resp) -> str | None:
    for key, value in resp.headers.items():
        if key.lower() == "set-cookie":
            m = re.search(r"ttwid=([^;]+)", value)
            if m:
                return m.group(1)
    return None


def register_ttwid(force: bool = False) -> str:
    """注册（或复用缓存里的）匿名 ttwid。"""
    if not force:
        cached = read_cache("ttwid.txt", TTWID_TTL)
        if cached:
            return cached
    resp = request(
        TTWID_ENDPOINT,
        method="POST",
        headers={
            "User-Agent": UA_IPHONE,
            "Referer": "https://www.iesdouyin.com/",
            "Content-Type": "application/json",
        },
        data=TTWID_BODY,
    )
    if resp.status != 200:
        raise FetchError(f"ttwid 注册失败 HTTP {resp.status}")
    ttwid = _extract_ttwid(resp)
    if not ttwid:
        raise FetchError("ttwid 注册响应里没有 Set-Cookie: ttwid")
    write_cache("ttwid.txt", ttwid)
    return ttwid


def detect_target(url_or_id: str) -> tuple[str, str]:
    """把链接/文案/裸 id 归一成 (kind, aweme_id)。kind ∈ video/note/slides。"""
    text = (url_or_id or "").strip()
    if text.startswith("http") and any(h in text for h in ("v.douyin.com", "jx.douyin.com")):
        resp = request(text, headers={"User-Agent": UA_IPHONE}, follow=False)
        location = resp.header("Location") or ""
        if location:
            text = location
    for pat in _ID_PATTERNS:
        m = pat.search(text)
        if m:
            kind = "video"
            km = re.search(r"/(note|slides)/", text)
            if km:
                kind = km.group(1)
            return kind, m.group(1)
    raise FetchError(f"识别不出抖音作品：{url_or_id}")


def _pick_item(router: dict) -> dict:
    loader = router.get("loaderData") or {}
    for value in loader.values():
        if not isinstance(value, dict):
            continue
        info = value.get("videoInfoRes") or {}
        items = info.get("item_list") or []
        if items:
            return items[0]
    raise FetchError("分享页里没有作品数据（可能已删除或风控拦截）")


def fetch_item(kind: str, aweme_id: str, ttwid: str | None = None) -> dict:
    """取分享页并返回作品 JSON；遇挑战页自动换一枚 ttwid 重试一次。"""
    ttwid = ttwid or register_ttwid()
    url = f"https://www.iesdouyin.com/share/{kind}/{aweme_id}/"
    for attempt in range(2):
        resp = fetch_text(
            url,
            headers={
                "User-Agent": UA_IPHONE,
                "Referer": "https://www.iesdouyin.com/",
                "Cookie": f"ttwid={ttwid}",
            },
        )
        if "window._ROUTER_DATA" in resp.text:
            return _pick_item(extract_json_after(resp.text, "window._ROUTER_DATA"))
        if attempt == 0:
            ttwid = register_ttwid(force=True)
            continue
        hint = "acrawler 挑战页" if "byted_acrawler" in resp.text else "页面无数据"
        raise FetchError(f"抖音返回{hint}（{len(resp.body)} 字节），重试后仍失败")
    raise FetchError("抖音解析失败")


def _probe_play(uri: str) -> tuple[str, int] | None:
    """逐个清晰度打 play 端点，取总体积最大的一路（体积大≈更清晰）。"""
    best: tuple[str, int] | None = None
    for ratio in PLAY_RATIOS:
        url = f"https://aweme.snssdk.com/aweme/v1/play/?video_id={uri}&ratio={ratio}"
        try:
            resp = request(url, headers={**MEDIA_HEADERS, "Range": "bytes=0-1"}, timeout=20)
        except FetchError:
            continue
        if resp.status not in (200, 206):
            continue
        size = 0
        rng = resp.header("Content-Range")
        if rng and "/" in rng:
            try:
                size = int(rng.rsplit("/", 1)[1].strip())
            except ValueError:
                size = 0
        if not size:
            try:
                size = int(resp.header("Content-Length") or 0)
            except ValueError:
                size = 0
        if size <= 0:
            continue
        if best is None or size > best[1]:
            best = (resp.url, size)
    return best


def resolve(url_or_id: str, with_headers: bool = True) -> dict:
    """解析一条抖音作品，返回统一 JSON 结构。"""
    kind, aweme_id = detect_target(url_or_id)
    item = fetch_item(kind, aweme_id)
    desc = (item.get("desc") or "").strip()
    author = item.get("author") or {}
    cover = ""
    for key in ("cover", "origin_cover", "dynamic_cover"):
        node = item.get(key) or {}
        urls = node.get("url_list") or []
        if urls:
            cover = urls[0]
            break

    media: list[dict] = []
    images = item.get("images") or []
    if images:
        for i, img in enumerate(images):
            urls = (img.get("url_list") or [])
            if not urls:
                continue
            motion = ""
            mv = (img.get("video") or {}).get("play_addr") or {}
            if (mv.get("url_list") or []):
                motion = mv["url_list"][0]
            media.append({
                "kind": "motion" if motion else "image",
                "url": urls[0],
                "quality": "原图",
                "size": 0,
                "filename": f"{safe_name(desc, 60) or 'douyin_' + aweme_id}_{i + 1}.jpg",
                "motion_url": motion,
            })
    else:
        play = item.get("video") or {}
        pa = play.get("play_addr") or {}
        uri = pa.get("uri") or ""
        picked = _probe_play(uri) if uri else None
        if picked:
            media.append({
                "kind": "video",
                "url": picked[0],
                "quality": "无水印",
                "size": picked[1],
                "filename": f"{safe_name(desc, 60) or 'douyin_' + aweme_id}.mp4",
            })
        else:
            urls = pa.get("url_list") or []
            if urls:
                media.append({
                    "kind": "video",
                    "url": urls[0].replace("playwm", "play"),
                    "quality": "无水印(回退)",
                    "size": 0,
                    "filename": f"{safe_name(desc, 60) or 'douyin_' + aweme_id}.mp4",
                })

    for m in media:
        m["headers"] = MEDIA_HEADERS if with_headers else {}
    return {
        "platform": "douyin",
        "id": aweme_id,
        "url": url_or_id,
        "title": desc[:80],
        "desc": desc,
        "author": author.get("nickname") or "",
        "cover": cover,
        "media": media,
        "source": "douyin-share-http",
    }