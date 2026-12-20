"""网盘适配层的公共接口。

每个平台一个模块，实现 NetdiskClient 的四个方法；只在真的调通后才把 `verified`
置 True（本仓库约定：未实测的适配器必须保持 False，并在 README 标注）。

设计约束（与上游 YunX 一致的行为边界）：
- 分享链接解析只做「读」：列目录、取直链；不做转存/上传/删除等写操作（除非平台接口本身如此）。
- 凭据统一放 YUNX_AI_HOME/creds.json（600），键为平台名；不在日志/报错里回显。
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ..core import HOME


@dataclass
class ShareFile:
    fid: str
    name: str
    size: int = 0
    is_dir: bool = False
    extra: dict = field(default_factory=dict)


@dataclass
class ShareInfo:
    platform: str
    share_id: str
    passcode: str = ""
    title: str = ""
    files: list[ShareFile] = field(default_factory=list)
    raw: dict = field(default_factory=dict)


@dataclass
class DirectLink:
    url: str
    headers: dict = field(default_factory=dict)
    size: int = 0


class NetdiskClient(Protocol):
    platform: str
    patterns: tuple[str, ...]
    verified: bool

    def parse(self, url: str) -> ShareInfo: ...
    def direct(self, share: ShareInfo, item: ShareFile) -> DirectLink: ...


def load_creds() -> dict:
    path = HOME / "creds.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8") or "{}")


def save_creds(platform: str, value) -> None:
    path = HOME / "creds.json"
    data = load_creds()
    data[platform] = value
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    path.chmod(0o600)


# 运行时凭据覆盖（多账号轮换用）：不落盘，只在 with 块内生效
_OVERRIDE: dict[str, object] = {}


@contextlib.contextmanager
def credential_override(platform: str, value):
    """临时指定某平台用哪个账号的凭据（多账号轮换取链时逐个切换）。"""
    had = platform in _OVERRIDE
    old = _OVERRIDE.get(platform)
    _OVERRIDE[platform] = value
    try:
        yield value
    finally:
        if had:
            _OVERRIDE[platform] = old
        else:
            _OVERRIDE.pop(platform, None)


def _normalize(value):
    """兼容「扁平字符串」与「多账号 dict」两种存法，返回主账号的值。"""
    if isinstance(value, dict):
        items = value.get("accounts") or []
        for item in items:
            if item.get("is_primary"):
                return item.get("value")
        if items:
            return items[0].get("value")
        return None
    return value


def cred(platform: str):
    if platform in _OVERRIDE:
        return _OVERRIDE[platform]
    return _normalize(load_creds().get(platform))