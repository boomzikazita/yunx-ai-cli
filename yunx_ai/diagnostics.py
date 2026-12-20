"""诊断包导出：把本工具的运行事实打成一个 zip（**不含凭据**）。

内容：
- manifest.json：版本、Python、平台、各平台解析器清单、ttwid/小红书 cookie 是否存在（只记存在性）；
- state.db 的只读副本（任务 / 历史 / 收藏 / 设置，不含账号凭据——账号在 creds.json，不进包）；
- 可选：调用方传入的额外文本片段（报错信息等）。
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import sqlite3
import sys
import zipfile
from pathlib import Path

from . import __version__
from .core import HOME


def _state_snapshot(dest: Path) -> None:
    db = HOME / "state.db"
    if not db.exists():
        return
    src = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def export(target: Path, extra_notes: str = "") -> Path:
    target = Path(target).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    work = target.parent / (target.stem + ".tmp")
    work.mkdir(parents=True, exist_ok=True)
    try:
        db_copy = work / "state.db"
        _state_snapshot(db_copy)
        try:
            from . import netdisk

            modules = sorted(netdisk.available())
        except Exception:
            modules = []
        manifest = {
            "version": __version__,
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "home": str(HOME),
            "ttwid_cached": (HOME / "ttwid.txt").exists(),
            "xhs_cookie_present": (HOME / "xhs_cookie.txt").exists(),
            "netdisk_modules": modules,
            "notes": extra_notes[:2000],
        }
        (work / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
            for item in work.rglob("*"):
                if item.is_file():
                    zf.write(item, item.relative_to(work))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    try:
        target.chmod(0o600)
    except OSError:
        pass
    return target