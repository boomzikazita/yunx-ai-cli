"""视频平台解析注册表：按链接分派到各平台模块。

统一返回结构（与 douyin/xhs 一致）：
{platform, id, url, title, desc, author, cover, media:[{kind,url,quality,size,filename,headers}], source}
kind ∈ video / audio / image / motion（DASH 分轨时 video 与 audio 各一条，交给 engine 合轨）。
"""

from __future__ import annotations

import re

from .. import douyin, xhs

# 顺序有意义：短链/子域优先的放前面
_PLATFORMS = (
    ("douyin", (r"douyin\.com", r"iesdouyin\.com", r"v\.douyin\.com")),
    ("xhs", (r"xiaohongshu\.com", r"xhslink\.(com|cn)")),
    ("kuaishou", (r"kuaishou\.com", r"chenzhongtech\.com", r"gifshow\.com")),
    ("weibo", (r"weibo\.com", r"weibo\.cn")),
    ("acfun", (r"acfun\.cn",)),
    ("bilibili", (r"bilibili\.com", r"b23\.tv")),
    ("pixiv", (r"pixiv\.net", r"pixiv\.me")),
)

_cache: dict = {}


def _load(name: str):
    if name in _cache:
        return _cache[name]
    if name in ("douyin", "xhs"):
        mod = {"douyin": douyin, "xhs": xhs}[name]
    else:
        mod = __import__(f"yunx_ai.media.{name}", fromlist=["resolve"])
    _cache[name] = mod
    return mod


def detect(url: str) -> str:
    text = (url or "").strip()
    if text.isdigit() and len(text) >= 10:  # 裸 aweme_id 按抖音处理
        return "douyin"
    for name, patterns in _PLATFORMS:
        if any(re.search(p, text) for p in patterns):
            return name
    raise ValueError(f"认不出平台：{url}")


def resolve(url: str) -> dict:
    """按链接自动分派，返回统一结构。"""
    return _load(detect(url)).resolve(url)


def supported() -> list[str]:
    return [name for name, _ in _PLATFORMS]