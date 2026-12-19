"""磁力 / BT 种子 / ed2k / .torrent 下载：交给本机已有的 P2P 引擎。

YunX 用内置 Gopeed；本工具不内嵌引擎，只做「检测 + 调用」：
优先 gopeed（web 服务版 exe/二进制，起本地 HTTP API 太绕，这里只支持命令行种子文件），
其次 aria2c（磁力/BT/.torrent 都支持，addition 参数 --seed-time=0 不做种），
再次 qbittorrent-nox（只提示手动）。
ed2k 需要 amule/ed2k 客户端，未内置。
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

MAGNET_PREFIXES = ("magnet:", "ed2k://", "thunder://")


def detect(text: str) -> str | None:
    value = (text or "").strip()
    if value.startswith("magnet:"):
        return "magnet"
    if value.startswith("ed2k://"):
        return "ed2k"
    if value.startswith("thunder://"):
        return "thunder"
    if value.endswith(".torrent") and value.startswith("http"):
        return "torrent"
    if Path(value).suffix == ".torrent" and Path(value).is_file():
        return "torrent"
    return None


def engine() -> str | None:
    for name in ("aria2c", "gopeed", "qbittorrent-nox"):
        if shutil.which(name):
            return name
    return None


def start(link: str, out_dir: Path) -> dict:
    kind = detect(link)
    if not kind:
        raise ValueError(f"不是磁力/种子链接：{link}")
    bin_name = engine()
    if not bin_name:
        raise RuntimeError(
            "本机没有 P2P 引擎：请先装 aria2（`sudo apt install aria2`）或放入 gopeed 可执行文件；"
            "装好后再跑同一条命令即可。"
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    if bin_name == "aria2c":
        proc = subprocess.run(
            [bin_name, "--seed-time=0", "--console-log-level=warn", "-d", str(out_dir), link],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"aria2c 退出码 {proc.returncode}：{proc.stderr.strip()[:200]}")
        return {"engine": "aria2c", "kind": kind, "out_dir": str(out_dir), "files": sorted(p.name for p in out_dir.iterdir())}
    raise RuntimeError(f"检测到 {bin_name}，但本工具暂未接入它的命令行参数；请用 aria2c 或手动下载。")


def describe() -> dict:
    return {"engine": engine() or None, "supported": dict.fromkeys(MAGNET_PREFIXES, True)}