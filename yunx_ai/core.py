"""HTTP、JS-JSON 清洗、文件落盘等公共工具（只用标准库）。"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

UA_IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
UA_CHROME = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 缓存目录：可用 YUNX_AI_HOME 覆盖（测试/沙箱里指到可写目录）
HOME = Path(os.environ.get("YUNX_AI_HOME") or (Path.home() / ".cache" / "yunx-ai"))


class FetchError(RuntimeError):
    """网络层失败（含非 2xx）。"""


@dataclass
class Response:
    status: int
    url: str
    headers: dict
    body: bytes

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    def header(self, name: str) -> str:
        for k, v in self.headers.items():
            if k.lower() == name.lower():
                return v
        return ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


def request(
    url: str,
    method: str = "GET",
    headers: dict | None = None,
    data: bytes | None = None,
    timeout: int = 30,
    follow: bool = True,
) -> Response:
    """发一次请求，返回原始响应（状态码/最终 URL/头/体）。"""
    hdrs = {"Accept-Encoding": "identity", "Accept-Language": "zh-CN,zh;q=0.9"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=data, method=method.upper(), headers=hdrs)
    opener = urllib.request.build_opener() if follow else urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as r:
            return Response(r.status, r.geturl(), dict(r.headers), r.read())
    except urllib.error.HTTPError as e:
        return Response(e.code, e.geturl() or url, dict(e.headers or {}), e.read() or b"")
    except Exception as e:  # 连接失败/超时/DNS
        raise FetchError(f"{type(e).__name__}: {e}") from e


def fetch_text(url: str, headers: dict | None = None, timeout: int = 30, follow: bool = True) -> Response:
    resp = request(url, headers=headers, timeout=timeout, follow=follow)
    if not 200 <= resp.status < 300:
        raise FetchError(f"HTTP {resp.status} {url}")
    return resp


def sanitize_js(text: str) -> str:
    """把 JS 字面量修成合法 JSON（小红书 state 里混着 undefined / new Map([])）。"""
    text = text.replace("undefined", "null")
    text = re.sub(r"new Map\(\s*\[[^\]]*\]\s*\)", "{}", text)
    text = re.sub(r"new Set\(\s*\[[^\]]*\]\s*\)", "[]", text)
    text = re.sub(r"\b-?Infinity\b", "null", text)
    text = re.sub(r"\bNaN\b", "null", text)
    return text


def extract_json_after(html: str, marker: str) -> dict:
    """在 HTML 里定位 `marker`（如 window.__INITIAL_STATE__=）后解析第一个 JSON 对象。"""
    idx = html.find(marker)
    if idx < 0:
        raise FetchError(f"页面里没有 {marker}")
    tail = sanitize_js(html[idx + len(marker):]).lstrip()
    tail = tail.lstrip("=").lstrip()  # 赋值号（window.X = {...}）
    try:
        obj, _ = json.JSONDecoder().raw_decode(tail)
    except json.JSONDecodeError as e:
        raise FetchError(f"{marker} 后面的内容不是合法 JSON: {e}") from e
    return obj


def safe_name(name: str, limit: int = 80) -> str:
    """清洗成合法文件名主干。"""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", name or "").strip()
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned[:limit] or "untitled"


def download(url: str, out_dir: Path, filename: str, headers: dict | None = None, timeout: int = 60) -> Path:
    """流式下载到 out_dir/filename，返回绝对路径。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / filename
    hdrs = {"Accept-Encoding": "identity"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    tmp = target.with_suffix(target.suffix + ".part")
    with urllib.request.urlopen(req, timeout=timeout) as r, open(tmp, "wb") as f:
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
    tmp.replace(target)
    return target


def cache_path(name: str) -> Path:
    HOME.mkdir(parents=True, exist_ok=True)
    return HOME / name


def read_cache(name: str, max_age: float) -> str | None:
    p = cache_path(name)
    if not p.exists():
        return None
    if time.time() - p.stat().st_mtime > max_age:
        return None
    return p.read_text(encoding="utf-8").strip() or None


def write_cache(name: str, value: str) -> None:
    p = cache_path(name)
    p.write_text(value.strip(), encoding="utf-8")
    p.chmod(0o600)