"""下载引擎：Range 分片并发 + 断点续传 + HLS + DASH 合轨（ffmpeg 可选）。

设计取舍（对齐 YunX 的行为，但不做它那么多花样）：
- 分片数 = min(线程数, ceil(体积/4MB))，每片独立 Range 请求，落 <dest>.partN；
- 断点续传靠 .part 文件长度：已存在的分片只补尾段；
- HLS 先取 m3u8（支持 master 里的第一条 variant），按序下载分片后按 m3u8 顺序拼接；
- DASH 分轨下载完用 ffmpeg `-c copy` 合轨，找不到 ffmpeg 就保留两轨并明确告知。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..core import FetchError, request

CHUNK_MIN = 4 << 20  # 4MB


class DownloadCancelled(RuntimeError):
    """调用方要求停止（pause / Ctrl-C）：已写入的分片保留，下次可续传。"""


def _sha256_of(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class _RateLimiter:
    """极简令牌桶：按字节/秒限速，多线程共享（对应上游 download_speed_limit）。"""

    def __init__(self, bps: int = 0):
        import time as _t
        self.bps = max(0, int(bps or 0))
        self._t0 = _t.monotonic()
        self._bytes = 0
        self._t = _t

    def wait(self, n: int) -> None:
        if not self.bps:
            return
        self._bytes += n
        target = self._bytes / self.bps
        elapsed = self._t.monotonic() - self._t0
        if target > elapsed:
            self._t.sleep(target - elapsed)
DEFAULT_WORKERS = 8
FFMPEG_CANDIDATES = (
    os.environ.get("FFMPEG") or "",
    "/home/boom/.dsh/tools/ms-playwright/ffmpeg-1013/ffmpeg-linux",
    os.path.expanduser("~/.dsh/tools/ffmpeg"),
    os.path.expanduser("~/.dsh/im/tools/ffmpeg"),
    "/usr/bin/ffmpeg",
)


def ffmpeg_bin() -> str | None:
    for cand in FFMPEG_CANDIDATES:
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return cand
    for name in ("ffmpeg",):
        path = shutil.which(name)
        if path:
            return path
    return None


def _size(url: str, headers: dict | None) -> int:
    try:
        resp = request(url, method="HEAD", headers=headers or {}, timeout=25)
    except FetchError:
        resp = request(url, headers={**(headers or {}), "Range": "bytes=0-1"}, timeout=25)
    rng = resp.header("Content-Range")
    if rng and "/" in rng:
        try:
            return int(rng.rsplit("/", 1)[1])
        except ValueError:
            pass
    try:
        return int(resp.header("Content-Length") or 0)
    except ValueError:
        return 0


def _fetch_range(url: str, headers: dict | None, start: int, end: int, dest: Path,
                 limiter: "_RateLimiter | None" = None, should_stop=None,
                 digest: dict | None = None) -> None:
    hdrs = dict(headers or {})
    hdrs["Range"] = f"bytes={start}-{end}"
    import hashlib

    h = hashlib.sha256()
    have = dest.stat().st_size if dest.exists() else 0
    if have:  # 续传：先把已有前缀喂进摘要
        h.update(dest.read_bytes())
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=90) as resp, open(dest, "ab") as f:
        while True:
            if should_stop and should_stop():
                raise DownloadCancelled("用户请求暂停/停止")
            chunk = resp.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
            h.update(chunk)
            if limiter:
                limiter.wait(len(chunk))
    if digest is not None:
        digest["sha256"] = h.hexdigest()


def download(url: str, dest: Path, headers: dict | None = None, workers: int = DEFAULT_WORKERS,
             limit_bps: int = 0, should_stop=None, verify: bool = True) -> Path:
    """带断点续传的分片下载；无 Content-Length 时退化成单流。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    total = _size(url, headers)
    if total <= 0:
        tmp = dest.with_suffix(dest.suffix + ".part")
        limiter = _RateLimiter(limit_bps)
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=90) as r, open(tmp, "wb") as f:
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                limiter.wait(len(chunk))
        tmp.replace(dest)
        return dest

    parts = max(1, min(workers, (total + CHUNK_MIN - 1) // CHUNK_MIN))
    size = (total + parts - 1) // parts
    ranges = [(i * size, min(total - 1, (i + 1) * size - 1)) for i in range(parts)]

    limiter = _RateLimiter(limit_bps)
    manifest: dict = {}

    def job(idx_range):
        idx, (start, end) = idx_range
        part = dest.with_suffix(dest.suffix + f".part{idx}")
        have = part.stat().st_size if part.exists() else 0
        if have > end - start:
            return
        info: dict = {}
        _fetch_range(url, headers, start + have, end, part, limiter, should_stop, info)
        if info.get("sha256") and verify:
            manifest[str(idx)] = info["sha256"]

    with ThreadPoolExecutor(max_workers=parts) as pool:
        list(pool.map(job, enumerate(ranges)))

    _merge_parts(dest, parts, manifest, verify)
    return dest


def _merge_parts(dest: Path, parts: int, manifest: dict, verify: bool = True) -> None:
    """按序合并分片；合并前逐片校验 SHA-256（不符删片并报错）。"""
    tmp = dest.with_suffix(dest.suffix + ".part")
    with open(tmp, "wb") as out:
        for idx in range(parts):
            part = dest.with_suffix(dest.suffix + f".part{idx}")
            expect = manifest.get(str(idx))
            if verify and expect and _sha256_of(part) != expect:
                part.unlink(missing_ok=True)
                raise FetchError(f"分片 {idx} 校验失败（已删除，请重下）")
            with open(part, "rb") as f:
                shutil.copyfileobj(f, out)
    tmp.replace(dest)
    for idx in range(parts):
        dest.with_suffix(dest.suffix + f".part{idx}").unlink(missing_ok=True)


def download_multi(sources: list[dict], dest: Path, workers: int = DEFAULT_WORKERS,
                   limit_bps: int = 0, should_stop=None, verify: bool = True) -> Path:
    """多源分片：同一个文件的多条直链轮流承担分片（对应上游 C2 altSources）。

    sources 形如 [{"url": "...", "headers": {...}}, ...]；某一路失败不影响其它分片，
    但该分片会失败（不自动跨源重试，保持与上游一致的简单语义）。
    """
    if not sources:
        raise FetchError("多源下载没有可用直链")
    if len(sources) == 1:
        return download(sources[0]["url"], dest, headers=sources[0].get("headers"),
                        workers=workers, limit_bps=limit_bps, should_stop=should_stop, verify=verify)
    dest.parent.mkdir(parents=True, exist_ok=True)
    total = _size(sources[0]["url"], sources[0].get("headers"))
    if total <= 0:
        return download(sources[0]["url"], dest, headers=sources[0].get("headers"),
                        workers=workers, limit_bps=limit_bps, should_stop=should_stop, verify=verify)
    parts = max(1, min(workers, (total + CHUNK_MIN - 1) // CHUNK_MIN))
    size = (total + parts - 1) // parts
    ranges = [(i * size, min(total - 1, (i + 1) * size - 1)) for i in range(parts)]
    limiter = _RateLimiter(limit_bps)
    manifest: dict = {}

    def job(idx_range):
        idx, (start, end) = idx_range
        src = sources[idx % len(sources)]
        part = dest.with_suffix(dest.suffix + f".part{idx}")
        have = part.stat().st_size if part.exists() else 0
        if have > end - start:
            return
        info: dict = {}
        _fetch_range(src["url"], src.get("headers"), start + have, end, part,
                     limiter, should_stop, info)
        if info.get("sha256"):
            manifest[str(idx)] = info["sha256"]

    with ThreadPoolExecutor(max_workers=parts) as pool:
        list(pool.map(job, enumerate(ranges)))
    _merge_parts(dest, parts, manifest, verify)
    return dest


def download_hls(url: str, dest: Path, headers: dict | None = None) -> Path:
    """简单 HLS：解析 m3u8（支持 master），按顺序下载分片后拼接。"""
    from urllib.parse import urljoin

    text = request(url, headers=headers or {}).text
    if "#EXT-X-STREAM-INF" in text:
        lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
        if not lines:
            raise FetchError("m3u8 master 里没有 variant")
        url = urljoin(url, lines[0])
        text = request(url, headers=headers or {}).text
    segments = []
    init_map = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXT-X-MAP:"):
            m = re.search(r'URI="([^"]+)"', line)
            if m:
                init_map = urljoin(url, m.group(1))
        elif line and not line.startswith("#"):
            segments.append(urljoin(url, line))
    if not segments:
        raise FetchError("m3u8 里没有分片")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with open(tmp, "wb") as out:
        if init_map:
            out.write(request(init_map, headers=headers or {}).body)
        for seg in segments:
            out.write(request(seg, headers=headers or {}).body)
    tmp.replace(dest)
    return dest


def merge(video: Path, audio: Path, dest: Path) -> Path:
    """DASH 音视频合轨；没有 ffmpeg 时抛错，由调用方保留两轨。"""
    ff = ffmpeg_bin()
    if not ff:
        raise FetchError("没找到 ffmpeg，无法合轨（两条分轨已保留）")
    proc = subprocess.run(
        [ff, "-y", "-v", "error", "-i", str(video), "-i", str(audio), "-c", "copy", str(dest)],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise FetchError(f"ffmpeg 合轨失败：{proc.stderr.strip()[:200]}")
    return dest