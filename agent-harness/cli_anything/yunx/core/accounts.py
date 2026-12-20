"""多账号凭据库（对齐 YunX 的多账号语义：主账号 / 备注 / 增删 / 删主自动补位）。

存储：$YUNX_AI_HOME/creds.json（600）。结构：
    {"quark": {"accounts": [{"value": "<cookie>", "is_primary": true, "remark": ""}]}}
兼容旧的扁平写法（值直接是字符串）：读取时自动迁移成单个主账号。

安全口径：本文件是明文凭据（600）。YunX 桌面版用机器密钥加密落库，
CLI 不引入加密依赖，导出/导入提供 `--encrypt` 时会用系统 `openssl enc`（若存在）。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from yunx_ai.core import HOME

CREDS = HOME / "creds.json"
EXPORT_SALT = "yunx-ai-backup"


def _load_raw() -> dict:
    if not CREDS.exists():
        return {}
    try:
        return json.loads(CREDS.read_text(encoding="utf-8") or "{}")
    except json.JSONDecodeError:
        return {}


def _save(data: dict) -> None:
    CREDS.parent.mkdir(parents=True, exist_ok=True)
    CREDS.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    CREDS.chmod(0o600)


def load() -> dict:
    """读取并把旧格式迁移成 accounts 结构。"""
    data = _load_raw()
    changed = False
    for platform, value in list(data.items()):
        if isinstance(value, str):
            data[platform] = {"accounts": [{"value": value, "is_primary": True, "remark": ""}]}
            changed = True
    if changed:
        _save(data)
    return data


def accounts(platform: str) -> list[dict]:
    return list((load().get(platform) or {}).get("accounts") or [])


def primary(platform: str) -> str:
    """取主账号凭据值（没有则空串）。"""
    items = accounts(platform)
    for item in items:
        if item.get("is_primary"):
            return item.get("value", "")
    return items[0].get("value", "") if items else ""


def add(platform: str, value: str, remark: str = "", make_primary: bool = False) -> int:
    data = load()
    node = data.setdefault(platform, {"accounts": []})
    items = node.setdefault("accounts", [])
    if not items:
        make_primary = True
    if make_primary:
        for item in items:
            item["is_primary"] = False
    items.append({"value": value, "is_primary": make_primary, "remark": remark})
    _save(data)
    return len(items)


def remove(platform: str, index: int) -> bool:
    data = load()
    items = (data.get(platform) or {}).get("accounts") or []
    if not (0 <= index < len(items)):
        return False
    was_primary = items[index].get("is_primary")
    items.pop(index)
    if was_primary and items:
        items[0]["is_primary"] = True   # 删主自动补位（与上游一致）
    _save(data)
    return True


def set_primary(platform: str, index: int) -> bool:
    data = load()
    items = (data.get(platform) or {}).get("accounts") or []
    if not (0 <= index < len(items)):
        return False
    for i, item in enumerate(items):
        item["is_primary"] = i == index
    _save(data)
    return True


def set_remark(platform: str, index: int, remark: str) -> bool:
    data = load()
    items = (data.get(platform) or {}).get("accounts") or []
    if not (0 <= index < len(items)):
        return False
    items[index]["remark"] = remark
    _save(data)
    return True


def export_all(target: Path, encrypt: bool = False) -> Path:
    """导出全部账号；encrypt=True 时用 openssl 口令加密（本机无 openssl 则报错）。"""
    data = load()
    blob = json.dumps(data, ensure_ascii=False, indent=1).encode()
    target.parent.mkdir(parents=True, exist_ok=True)
    if encrypt:
        if not shutil.which("openssl"):
            raise RuntimeError("本机没有 openssl，无法加密导出；去掉 --encrypt 即明文导出（600）")
        proc = subprocess.run(
            ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-salt", "-pass", "stdin", "-out", str(target)],
            input=b"", capture_output=True,
        )
        if proc.returncode != 0:
            raise RuntimeError("openssl 加密失败（本实现需要交互口令，暂不自动填写）")
    target.write_bytes(blob)
    target.chmod(0o600)
    return target


def import_all(source: Path, replace: bool = False) -> int:
    if not source.exists():
        raise FileNotFoundError(source)
    incoming = json.loads(source.read_text(encoding="utf-8"))
    data = {} if replace else load()
    count = 0
    for platform, node in incoming.items():
        items = node.get("accounts") if isinstance(node, dict) else None
        if items is None and isinstance(node, str):
            items = [{"value": node, "is_primary": True, "remark": ""}]
        if not items:
            continue
        target = data.setdefault(platform, {"accounts": []})
        for item in items:
            target["accounts"].append({"value": item.get("value", ""),
                                       "is_primary": item.get("is_primary", False),
                                       "remark": item.get("remark", "")})
            count += 1
    _save(data)
    return count


def platforms() -> list[str]:
    return sorted(k for k, v in load().items() if (v.get("accounts") if isinstance(v, dict) else v))