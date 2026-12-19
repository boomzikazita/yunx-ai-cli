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


class _ClientProxy:
    """把「模块级函数」与「Client 类/实例」两种风格归一成 client.parse/direct。"""

    def __init__(self, mod):
        self._mod = mod
        self._impl = None
        fn = getattr(mod, "parse", None)
        if callable(fn):
            self._impl = mod
        else:
            client = getattr(mod, "client", None)
            if isinstance(client, type):  # 有的模块把类挂在 client 上
                self._impl = client()
            elif client is not None and callable(getattr(client, "parse", None)):
                self._impl = client

    def parse(self, url):
        if self._impl is None:
            raise NotImplementedError("该适配器没有 parse()")
        return self._impl.parse(url)

    def direct(self, share, item):
        if self._impl is None:
            raise NotImplementedError("该适配器没有 direct()")
        return self._impl.direct(share, item)


class _ModuleProxy:
    def __init__(self, mod):
        self._mod = mod
        self.platform = getattr(mod, "platform", "")
        self.patterns = getattr(mod, "patterns", ())
        self.verified = getattr(mod, "verified", False)
        self.client = _ClientProxy(mod)

    def __getattr__(self, name):
        return getattr(self._mod, name)


def detect(url: str):
    """按 patterns 匹配平台模块，返回统一代理；匹配不到返回 None。"""
    import re

    for name, mod in available().items():
        patterns = getattr(mod, "patterns", ())
        if any(re.search(p, url or "") for p in patterns):
            return _ModuleProxy(mod)
    return None