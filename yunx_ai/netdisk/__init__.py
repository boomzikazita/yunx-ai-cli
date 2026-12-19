"""网盘适配器注册表。

模块按需导入：某些平台模块可能尚未实现，导入失败只影响该平台。
"""

from __future__ import annotations

import importlib

MODULES = ("quark", "uc", "xunlei", "baidu", "c139", "pan123", "pan115", "guangya", "lanzou", "ilanzou")


def _load(name: str):
    return importlib.import_module(f"yunx_ai.netdisk.{name}")


def available() -> dict[str, object]:
    """返回 {平台名: 模块}，跳过导入失败的。"""
    out: dict[str, object] = {}
    for name in MODULES:
        try:
            out[name] = _load(name)
        except Exception:  # 未实现的平台不该影响其他平台
            continue
    return out


def detect(url: str):
    """按 patterns 匹配平台模块；匹配不到返回 None。"""
    import re

    for name, mod in available().items():
        patterns = getattr(mod, "patterns", ())
        if any(re.search(p, url or "") for p in patterns):
            return mod
    return None