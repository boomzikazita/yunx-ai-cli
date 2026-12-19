"""123 云盘（123pan / 123865 / 123684）分享适配器。

手法来自 tidain/YunX-Desktop 的 `Pan123Api.kt` / `Pan123Constants.kt` / `Pan123DeviceId.kt`
（AGPL-3.0，本项目按行为重写，未复制代码）。三个端点：

| 用途 | 端点 | 鉴权 |
|---|---|---|
| 列目录（分享根/子目录） | GET https://yun.123pan.cn/b/api/share/get | 匿名，无签名 |
| 取直链 | POST https://www.123865.com/b/api/share/download/info | 需登录 JWT + 签名 |
| 账号密码换 JWT | POST https://user.123pan.cn/api/user/sign_in | 无签名（**本文件未实测**） |

签名（文档 §6，上游逐字还原并实测）：CRC32 派生
- `auth-key` = crc32_hex( 把 (ts+57600s) 的 UTC "YYYYMMDDHHmm" 逐位查表替换后得到的串 )
- `auth-value` = `<ts>-<rand>-<crc32_hex(f"{ts}|{rand}|{path}|web|3|{auth_key}")>`
- 内部固定 OS=web / VER=3，与请求头 platform/app-version 无关；path 含 `/b` 前缀、不含 host 和 query。
`zlib.crc32` 与 `java.util.zip.CRC32` 同为 IEEE 802.3，故用标准库即可。

直链要点（文档 §5.3.1）：`DownloadURL` 可能是 base64 整串、也可能是 `download-v2?params=<base64>`，
解码后才是 CDN 地址；CDN 带 `auto_redirect=0` 时先返回 `{"code":0,"data":{"redirect_url":...}}` 小 JSON，
需循环跟随；真实下载必须带 `Referer: https://yun.123pan.cn/`。

已知缺口 / 未实测（写代码时刻意没猜的地方）
1. **登录接口未实测**：`login()` 按上游常量实现，但本次任务要求「不做登录请求」，所以从没跑过；
   风控是否放行、返回结构里的 `token` 字段是否恒在，都以 `verified=False` 待验。
2. **分享标题拿不到**：123 没有独立的分享概要端点，上游自己也是用「首个条目名 or ShareKey」占位
   （其源码明确标注「文档待验证 #4」），这里同样处理，不另造接口。
3. **提取码只能从链接/文案里取**：`base.NetdiskClient.parse(url)` 没有 pwd 形参，链接里没带就得靠
   调用方把提取码拼进同一段文本（`?pwd=xxxx` 或「提取码：xxxx」）；否则服务端报错会原样带回。
4. `123684.com` 等镜像域按上游不含，是本次按派活要求加的；域名变了 endpoint 不变（都在 yun.123pan.cn），
   但没实测过这些域名的分享是否同构。
5. 只做「列目录 + 取直链」，未做转存 / 上传 / 删除 / 建分享等写操作（`base.py` 约定只读）。
"""

from __future__ import annotations

import base64
import json
import random
import re
import time
import uuid
import zlib
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ..core import FetchError, cache_path, request
from .base import DirectLink, ShareFile, ShareInfo, cred

platform = "pan123"
patterns = (
    r"123(?:865|pan|684)\.(?:com|cn)/s/[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*",
    r"share\.123pan\.cn/123pan/[A-Za-z0-9-]+",
    r"api/srr\?sk=[A-Za-z0-9-]+",
)
verified = False

# ---------- 端点与常量（与 Pan123Constants.kt 一一对应） ----------

LOGIN_BASE = "https://user.123pan.cn"
API_BASE = "https://yun.123pan.cn"
DOWNLOAD_BASE = "https://www.123865.com"

LOGIN_URL = f"{LOGIN_BASE}/api/user/sign_in"
SHARE_GET_URL = f"{API_BASE}/b/api/share/get"
SHARE_DOWNLOAD_INFO_URL = f"{DOWNLOAD_BASE}/b/api/share/download/info"
USER_INFO_URL = f"{API_BASE}/b/api/user/info"

WEB_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/127.0.0.0 Safari/537.36"
)
DART_UA = "Dart/3.12 (dart:io)"

PLATFORM_WEB = "web"
PLATFORM_ANDROID = "android"
APP_VERSION_WEB = "3"
APP_VERSION_ANDROID = "39"
APP_VERSION_SIGN_IN = "132"  # 登录接口专用，网页端是 3，两者不能混用

SIGN_TABLE = "adefghlmyijnopkqrstubcvwsz"  # 索引 = 数字值
SIGN_OS = "web"
SIGN_VER = "3"
SIGN_OFFSET_SECONDS = 57600  # ts + 16h，按 UTC 格式化（抓包实证）
DOWNLOAD_REFERER = "https://yun.123pan.cn/"

_SHARE_KEY = re.compile(r"123(?:865|pan|684)\.(?:com|cn)/s/([A-Za-z0-9]+(?:-[A-Za-z0-9]+)*)")
_SHARE_KEY_SUB = re.compile(r"share\.123pan\.cn/123pan/([A-Za-z0-9-]+)")
_SHARE_KEY_SRR = re.compile(r"api/srr\?sk=([A-Za-z0-9-]+)")
_PWD_IN_URL = re.compile(r"[?&](?:pwd|password|passcode)=([A-Za-z0-9]{4,8})")
_PWD_IN_TEXT = re.compile(r"(?:提取码|访问码|密码)[：:]\s*([A-Za-z0-9]{4,8})")
_HEX32 = re.compile(r"^[0-9a-fA-F]{32}$")

_TOKEN_CACHE: dict[str, str] = {}


# ---------- 签名（文档 §6.2） ----------


def _crc32_hex(text: str) -> str:
    """java.lang.Long.toHexString(crc and 0xFFFFFFFF) 的等价物：小写十六进制、不补零。"""
    return format(zlib.crc32(text.encode("utf-8")) & 0xFFFFFFFF, "x")


def make_sign(path: str, ts: int | None = None) -> tuple[str, str]:
    """返回 (auth-key, auth-value)。path 形如 /b/api/share/download/info。"""
    ts = int(time.time()) if ts is None else int(ts)
    minute = time.strftime("%Y%m%d%H%M", time.gmtime(ts + SIGN_OFFSET_SECONDS))
    substituted = "".join(SIGN_TABLE[int(ch)] for ch in minute)
    auth_key = _crc32_hex(substituted)
    rand = random.randrange(0, 10_000_000)
    data = f"{ts}|{rand}|{path}|{SIGN_OS}|{SIGN_VER}|{auth_key}"
    return auth_key, f"{ts}-{rand}-{_crc32_hex(data)}"


# ---------- 凭据：设备号 / JWT ----------


def loginuuid() -> str:
    """32 位十六进制设备标识；同一设备长期不变，落盘复用（123 拿它做风控指纹）。"""
    value = cred("pan123")
    if isinstance(value, dict):
        for key in ("loginuuid", "device_id"):
            candidate = value.get(key)
            if isinstance(candidate, str) and _HEX32.match(candidate):
                return candidate
    path = cache_path("pan123_loginuuid.txt")
    if path.exists():
        saved = path.read_text(encoding="utf-8").strip()
        if _HEX32.match(saved or ""):
            return saved
    fresh = uuid.uuid4().hex
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(fresh, encoding="utf-8")
    path.chmod(0o600)
    return fresh


def login(account: str, password: str) -> str:
    """账号密码换 JWT（POST /api/user/sign_in，成功判定 code==200）。未实测。"""
    passport = (account or "").strip()
    if not passport or not password:
        raise ValueError("账号或密码为空")
    body = json.dumps({"passport": passport, "password": password, "remember": False}, separators=(",", ":"))
    resp = request(
        LOGIN_URL,
        method="POST",
        headers={
            "platform": PLATFORM_WEB,
            "app-version": APP_VERSION_SIGN_IN,
            "loginuuid": loginuuid(),
            "Origin": LOGIN_BASE,
            "Referer": f"{LOGIN_BASE}/",
            "User-Agent": WEB_UA,
            "Content-Type": "application/json;charset=UTF-8",
        },
        data=body.encode("utf-8"),
    )
    if not 200 <= resp.status < 300:
        raise FetchError(f"登录失败：HTTP {resp.status}")
    payload = json.loads(resp.text or "{}")
    if payload.get("code") != 200:
        # 不回显服务端原文，避免把风控提示/账号信息带进日志
        raise FetchError(f"登录失败（code={payload.get('code')}）")
    token = ((payload.get("data") or {}).get("token") or "").strip()
    if not token:
        raise FetchError("登录成功但响应里没有 token")
    return token


def _token() -> str:
    value = cred("pan123")
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, dict):
        for key in ("token", "access_token"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        account = value.get("account") or value.get("passport")
        password = value.get("password")
        if isinstance(account, str) and isinstance(password, str) and account.strip() and password:
            cached = _TOKEN_CACHE.get(account)
            if cached:
                return cached
            token = login(account, password)
            _TOKEN_CACHE[account] = token
            return token
    raise RuntimeError(
        "123 取直链需要登录态：把 token，或 {account, password} 写进 cred('pan123')"
    )


# ---------- 客户端 ----------


class Client:
    """带签名头的 GET/POST；匿名列目录不需要 token，也不需要签名。"""

    timeout = 30

    def _signed_headers(self, path: str, token: str, platform_name: str, app_version: str) -> dict:
        auth_key, auth_value = make_sign(path)
        return {
            "platform": platform_name,
            "app-version": app_version,
            "authorization": f"Bearer {token}",
            "loginuuid": loginuuid(),
            "auth-key": auth_key,
            "auth-value": auth_value,
            "User-Agent": WEB_UA,
            "Accept": "application/json, text/plain, */*",
        }

    def get_signed(self, url: str, path: str, token: str) -> dict:
        resp = request(url, headers=self._signed_headers(path, token, PLATFORM_WEB, APP_VERSION_WEB),
                       timeout=self.timeout)
        return _json(resp, url)

    def post_signed(
        self,
        url: str,
        path: str,
        body: str,
        token: str,
        platform_name: str = PLATFORM_WEB,
        app_version: str = APP_VERSION_WEB,
    ) -> dict:
        headers = self._signed_headers(path, token, platform_name, app_version)
        headers["Content-Type"] = "application/json;charset=UTF-8"
        resp = request(url, method="POST", headers=headers, data=body.encode("utf-8"), timeout=self.timeout)
        return _json(resp, url)

    def get_anonymous(self, url: str) -> dict:
        """分享列表：匿名、无签名、Dart UA（上游照抓包写死）。"""
        resp = request(url, headers={"User-Agent": DART_UA}, timeout=self.timeout)
        return _json(resp, url)


def _json(resp, url: str) -> dict:
    if not 200 <= resp.status < 300:
        raise FetchError(f"HTTP {resp.status} {url}")
    try:
        return json.loads(resp.text)
    except json.JSONDecodeError as e:
        raise FetchError(f"{url} 返回的不是 JSON") from e


client = Client()


def _check(payload: dict, fallback: str) -> None:
    code = payload.get("code", -1)
    if code != 0:
        message = payload.get("message") or fallback
        raise FetchError(f"{message}（code={code}）")


# ---------- 解析 ----------


def _share_key(url: str) -> str:
    for pattern in (_SHARE_KEY, _SHARE_KEY_SUB, _SHARE_KEY_SRR):
        match = pattern.search(url or "")
        if match:
            return match.group(1)
    raise FetchError(f"识别不出 123 云盘分享号：{url}")


def _items(data: dict) -> list[ShareFile]:
    files: list[ShareFile] = []
    for item in data.get("InfoList") or []:
        is_dir = int(item.get("Type") or 0) == 1
        files.append(
            ShareFile(
                fid=str(item.get("FileId") or ""),
                name=str(item.get("FileName") or ""),
                size=int(item.get("Size") or 0),
                is_dir=is_dir,
                extra={
                    # 取直链与转存都要这三位，上游也是这么打包的
                    "s3_key_flag": str(item.get("S3KeyFlag") or ""),
                    "etag": str(item.get("Etag") or ""),
                    "storage_node": str(item.get("StorageNode") or ""),
                    "modified": str(item.get("UpdateAt") or ""),
                },
            )
        )
    files.sort(key=lambda f: (not f.is_dir, f.name))
    return files


def parse(url: str) -> ShareInfo:
    """解析分享链接并列出根目录（ParentFileId="0"）。"""
    share_key = _share_key(url)
    passcode = ""
    match = _PWD_IN_URL.search(url or "")
    if match:
        passcode = match.group(1)
    else:
        match = _PWD_IN_TEXT.search(url or "")
        if match:
            passcode = match.group(1)

    query = {
        "limit": "100",
        "next": "0",
        "orderBy": "file_name",
        "orderDirection": "asc",
        "shareKey": share_key,
        "ParentFileId": "0",
        "Page": "1",
    }
    # 无提取码时不传 SharePwd（传空值服务端会 400）
    if passcode:
        query["SharePwd"] = passcode
    payload = client.get_anonymous(f"{SHARE_GET_URL}?{urlencode(query)}")
    _check(payload, "获取文件列表失败")
    data = payload.get("data") or {}
    if data.get("Expired"):
        raise FetchError("分享已失效")
    files = _items(data)
    # 123 没有分享概要端点；上游同样用「首个条目名 or ShareKey」占位，标注文档待验证
    title = files[0].name if files else share_key
    return ShareInfo(
        platform=platform,
        share_id=share_key,
        passcode=passcode,
        title=title,
        files=files,
        raw={"next": str(data.get("Next") or ""), "endpoint": SHARE_GET_URL},
    )


def _decode_download_url(raw: str) -> str | None:
    """兼容两种形态：整段 base64 / download-v2?params=<base64 URL-safe>。"""
    text = (raw or "").strip()
    if not text:
        return None
    if "://" not in text:
        try:
            decoded = base64.b64decode(text).decode("utf-8", "replace")
        except Exception:
            return None
        return decoded if decoded.lower().startswith("http") else None
    if "params=" not in text:
        return None
    params = text.split("params=", 1)[1].split("&")[0]
    normalized = params.replace("-", "+").replace("_", "/")
    normalized += "=" * (-len(normalized) % 4)
    try:
        return base64.b64decode(normalized).decode("utf-8", "replace")
    except Exception:
        return None


def _probe_json_redirect(url: str) -> str | None:
    """单跳探测：响应是小 JSON 且含 data.redirect_url 时返回新地址，否则 None。"""
    try:
        req = Request(
            url,
            headers={
                "Referer": DOWNLOAD_REFERER,
                "User-Agent": DART_UA,
                "Accept-Encoding": "identity",
            },
        )
        with urlopen(req, timeout=20) as resp:  # noqa: S310 - 固定上游域名
            length = resp.headers.get("Content-Length")
            if length is not None and length.isdigit() and int(length) > 8192:
                return None
            raw = resp.read(8192)
    except Exception:
        return None
    text = raw.decode("utf-8", "replace").lstrip()
    if not text.startswith("{"):
        return None
    try:
        data = (json.loads(text) or {}).get("data") or {}
    except json.JSONDecodeError:
        return None
    target = (data.get("redirect_url") or "").strip()
    return target or None


def _follow_redirect(url: str) -> str:
    for _ in range(5):
        target = _probe_json_redirect(url)
        if not target:
            return url
        url = target
    return url


def direct(share: ShareInfo, item: ShareFile) -> DirectLink:
    """分享内单个文件 → CDN 直链（需登录 JWT + 签名）。"""
    if item.is_dir:
        raise ValueError("目录没有直链，先递归到文件")
    token = _token()
    body = json.dumps(
        {
            "ShareKey": share.share_id,
            "FileID": item.fid,
            "S3KeyFlag": item.extra.get("s3_key_flag", ""),
            "Size": item.size,
            "Etag": item.extra.get("etag", ""),
        },
        separators=(",", ":"),
    )
    # 分享下载信息走 android 平台头，但签名内部仍固定 web/3（文档 §6.3）
    payload = client.post_signed(
        SHARE_DOWNLOAD_INFO_URL,
        "/b/api/share/download/info",
        body,
        token,
        platform_name=PLATFORM_ANDROID,
        app_version=APP_VERSION_ANDROID,
    )
    _check(payload, "获取下载链接失败")
    data = payload.get("data") or {}
    raw_url = (data.get("DownloadURL") or "").strip()
    if not raw_url:
        raise FetchError("share/download/info 没有返回 DownloadURL")
    url = _follow_redirect(_decode_download_url(raw_url) or raw_url)
    return DirectLink(url=url, headers={"Referer": DOWNLOAD_REFERER}, size=int(item.size or 0))


# ---------- 自检（不联网，不发登录请求） ----------

if __name__ == "__main__":
    import sys

    # CRC32 标准向量
    ok_crc = _crc32_hex("123456789") == "cbf43926"
    # 签名形状与确定性（固定 ts 下 rand 随机，故只查形状和可复算）
    ts = 1766180000
    auth_key, auth_value = make_sign("/b/api/share/download/info", ts=ts)
    ok_shape = bool(re.fullmatch(r"[0-9a-f]{1,8}", auth_key)) and bool(
        re.fullmatch(rf"{ts}-\d+-[0-9a-f]{{1,8}}", auth_value)
    )
    # 用同一 rand 复算，验证 auth-value 确实来自 auth-key
    rand = auth_value.split("-")[1]
    recomputed = f"{ts}-{rand}-{_crc32_hex(f'{ts}|{rand}|/b/api/share/download/info|web|3|{auth_key}')}"
    ok_sign = recomputed == auth_value
    # URL 三形态
    ok_patterns = (
        _share_key("https://www.123pan.com/s/2785Vv-T4Ded") == "2785Vv-T4Ded"
        and _share_key("https://www.123865.com/s/abc123?pwd=x8k2") == "abc123"
        and _share_key("https://123684.com/s/QQQQ-xyz") == "QQQQ-xyz"
        and _share_key("https://abc.share.123pan.cn/123pan/KEY123") == "KEY123"
        and _share_key("https://www.123pan.cn/api/srr?sk=KK-1&st=s") == "KK-1"
    )
    # 下载地址解码两形态
    inner = "https://cdn.example.com/f.bin"
    ok_decode = (
        _decode_download_url(base64.b64encode(inner.encode()).decode()) == inner
        and _decode_download_url(
            "https://xxx.download-v2.123pan.cn/x?params="
            + base64.urlsafe_b64encode(inner.encode()).decode()
        )
        == inner
        and _decode_download_url("https://cdn.example.com/plain") is None
    )
    print(f"CRC32 向量: {'PASS' if ok_crc else 'FAIL'}")
    print(f"auth-key 形状: {'PASS' if ok_shape else 'FAIL'} ({auth_key})")
    print(f"auth-value 可复算: {'PASS' if ok_sign else 'FAIL'}")
    print(f"分享链接三形态: {'PASS' if ok_patterns else 'FAIL'}")
    print(f"下载地址解码: {'PASS' if ok_decode else 'FAIL'}")
    sys.exit(0 if all((ok_crc, ok_shape, ok_sign, ok_patterns, ok_decode)) else 1)