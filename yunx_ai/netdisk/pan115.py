"""115 网盘分享解析（netdisk 适配器，纯标准库）。

手法来源：tidain/YunX-Desktop（AGPL-3.0）的三个文件，按行为重写为 Python，未复制其代码：
  desktop/src/main/kotlin/com/yunx/app/data/network/Pan115Api.kt
  desktop/src/main/kotlin/com/yunx/app/data/network/Pan115Constants.kt
  desktop/src/main/kotlin/com/yunx/app/data/network/Pan115Crypto.kt

覆盖范围
  1) 链接/口令识别：`115.com/s/<code>`、`115cdn.com/s/<code>`、`115rc.com/s/<code>`，以及任意
     `*115*.com|cn` 下的 `/s/<code>`；提取码三种形态：`?password=`、`sw…-<码>` 连写、`访问码：xxxx`。
  2) 分享列目录：GET https://webapi.115.com/share/snap（`cid=0` 为分享根，同时带回分享者 user_id / 标题）。
  3) 取直链：GET https://webapi.115.com/share/downurl（必须客户端 UA，否则 50029），响应头里
     path 绑定的 CDN Cookie 一并带出（源码注释：缺它 CDN 返回 403 no cookie value）。
  4) 大文件兜底（分享接口 50028）：转存到临时目录 → 个人盘 pickcode → POST
     https://proapi.115.com/app/chrome/downurl（Pan115Crypto 加密通道）。
     这条路径含「建目录 + 转存」写操作，**先查 cred("pan115")**，没有登录态抛 Pan115LoginRequired
     （消息以「需要登录」开头），不静默写云端。
  5) Pan115Crypto 全量 Python 实现：1024 位 RSA modPow（e=65537，128 字节分块）＋ deriveKey /
     xorTransform 两段 XOR ＋ base64，逐段对应源码。

没做 / 没把握（对应入口直接抛 NotImplementedError，或在下面注明）
  - 旧式分享页 `115.com/share/<code>.shtml` 的 HTML 解析：拿不到样本，不猜选择器；parse() 抛
    NotImplementedError。
  - 创建分享（share/send + updateshare）、上传、个人盘上传后清理：本适配器只解析分享，不发布。
  - 转存用的临时子目录**不自动删除**：源码注释是「下载完删掉子目录」，自动删会把刚发出的直链一起
    弄失效；取链后由调用方在下载完成后调 release_temp(share)。
  - 兜底分支只对 50028（体积超限）触发；50029（客户端版本过低）换转存通道也一样会被版本校验挡，
    故直接报错而不是转存。
  - RSA/XOR 只与源码逐行对齐，没有与线上真实报文互校；本文件也没有发过登录/转存/下载请求
    （verified=False）。
"""

from __future__ import annotations

import base64
import json
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from .base import DirectLink, ShareFile, ShareInfo, cred

# --------------------------------------------------------------------------- #
# 常量（对应 Pan115Constants.kt；只抄本适配器真正用到的那些）
# --------------------------------------------------------------------------- #

API_BASE = "https://webapi.115.com"
SHARE_SNAP_URL = API_BASE + "/share/snap"            # 分享列目录，cid=0 为根
SHARE_DOWNLOAD_URL = API_BASE + "/share/downurl"      # 分享直链，user_id 必须是分享者
APP_DOWNLOAD_URL = "https://proapi.115.com/app/chrome/downurl"  # 电脑端加密取链
APP_VERSION_URL = "https://appversion.115.com/1/web/1.0/api/chrome"  # 客户端版本（免登录）
FILES_URL = API_BASE + "/files"                       # 个人盘列目录
FILE_ADD_URL = API_BASE + "/files/add"                # 新建文件夹
SHARE_RECEIVE_URL = API_BASE + "/share/receive"       # 转存
FILE_DELETE_URL = API_BASE + "/rb/delete"             # 删除（进回收站）

SHARE_HOST = "https://115cdn.com"                     # 分享页 Referer 用域
REFERER = "https://115.com/"
DOWNLOAD_REFERER = "https://115.com/"
WEB_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36"
)
CLIENT_UA_VERSION_FALLBACK = "36.0.1"                 # 拉不到版本接口时的兜底
ROOT_CID = "0"
PAGE_LIMIT = 100
TEMP_DIR_NAME = "YunX临时转存"
TEMP_SUBDIR_PREFIX = "tr_"

# 需要保留的 Cookie 字段（Pan115Constants.COOKIE_KEEP_KEYS）
COOKIE_KEEP_KEYS = ("UID", "CID", "SEID", "KID", "PHPSESSID", "GST", "USERSESSIONID")

ERRNO_LOGIN_TIMEOUT = 990001
ERRNO_NEED_CODE = 4100012
ERRNO_WRONG_CODE = 4100008
ERRNO_SHARE_GONE = 4100026
ERRNO_BUSY = 990009
ERRNO_NEED_CONFIRM = 800007
ERRNO_WEB_SIZE_LIMIT = 50028
ERRNO_CLIENT_TOO_OLD = 50029


# --------------------------------------------------------------------------- #
# 异常
# --------------------------------------------------------------------------- #


class Pan115Error(RuntimeError):
    """115 接口报错；errno 为服务端业务码（拿不到时 0）。"""

    def __init__(self, message: str, errno: int = 0) -> None:
        super().__init__(message)
        self.errno = errno


class Pan115LoginRequired(Pan115Error):
    """需要登录态的动作被拦下（115 的写操作一律走这里）。"""


# --------------------------------------------------------------------------- #
# Pan115Crypto（逐段对应 Pan115Crypto.kt）
# --------------------------------------------------------------------------- #

#: XOR 密钥表，144 字节（Crypto.kt L23-42 的 KEY_TABLE）
_KEY_TABLE = (
    0xF0, 0xE5, 0x69, 0xAE, 0xBF, 0xDC, 0xBF, 0x8A,
    0x1A, 0x45, 0xE8, 0xBE, 0x7D, 0xA6, 0x73, 0xB8,
    0xDE, 0x8F, 0xE7, 0xC4, 0x45, 0xDA, 0x86, 0xC4,
    0x9B, 0x64, 0x8B, 0x14, 0x6A, 0xB4, 0xF1, 0xAA,
    0x38, 0x01, 0x35, 0x9E, 0x26, 0x69, 0x2C, 0x86,
    0x00, 0x6B, 0x4F, 0xA5, 0x36, 0x34, 0x62, 0xA6,
    0x2A, 0x96, 0x68, 0x18, 0xF2, 0x4A, 0xFD, 0xBD,
    0x6B, 0x97, 0x8F, 0x4D, 0x8F, 0x89, 0x13, 0xB7,
    0x6C, 0x8E, 0x93, 0xED, 0x0E, 0x0D, 0x48, 0x3E,
    0xD7, 0x2F, 0x88, 0xD8, 0xFE, 0xFE, 0x7E, 0x86,
    0x50, 0x95, 0x4F, 0xD1, 0xEB, 0x83, 0x26, 0x34,
    0xDB, 0x66, 0x7B, 0x9C, 0x7E, 0x9D, 0x7A, 0x81,
    0x32, 0xEA, 0xB6, 0x33, 0xDE, 0x3A, 0xA9, 0x59,
    0x34, 0x66, 0x3B, 0xAA, 0xBA, 0x81, 0x60, 0x48,
    0xB9, 0xD5, 0x81, 0x9C, 0xF8, 0x6C, 0x84, 0x77,
    0xFF, 0x54, 0x78, 0x26, 0x5F, 0xBE, 0xE8, 0x1E,
    0x36, 0x9F, 0x34, 0x80, 0x5C, 0x45, 0x2C, 0x9B,
    0x76, 0xD5, 0x1B, 0x8F, 0xCC, 0xC3, 0xB8, 0xF5,
)

#: 12 字节长密钥（Crypto.kt L45-47 的 LONG_KEY）
_LONG_KEY = bytes((0x78, 0x06, 0xAD, 0x4C, 0x33, 0x86, 0x5D, 0x18, 0x4C, 0x01, 0x3F, 0x46))

#: 1024 位公钥模数（Crypto.kt L50-56 的 MODULUS）
_MODULUS = int(
    "8686980c0f5a24c4b9d43020cd2c22703ff3f450756529058b1cf88f09b86021"
    "36477198a6e2683149659bd122c33592fdb5ad47944ad1ea4d36c6b172aad633"
    "8c3bb6ac6227502d010993ac967d1aef00f0c8e038de2e4d3bc2ec368af2e9f1"
    "0a6f1eda4f7262f136420c07c331b871bf139f74f3010e3c4fe57df3afb71683",
    16,
)

_EXPONENT = 0x10001
_RSA_BLOCK = 128          # 解密分块 / 密文块长度
_RSA_ENCODE_BLOCK = 117   # 加密分块：128 - 11


class Pan115Crypto:
    """115「电脑端」下载协议的请求/响应加解密（Pan115Crypto.kt 的逐行翻译）。

    两处都用同一个公钥模数做 modPow：服务端拿私钥「加密」（本质是签名），客户端用公钥还原。
    """

    @staticmethod
    def new_key() -> bytes:
        """生成一次请求用的 16 字节 key（Crypto.kt newKey）。"""
        return secrets.token_bytes(16)

    @staticmethod
    def encode(payload: str, key: bytes) -> str:
        """明文 payload → 请求体 `data` 参数（Crypto.kt encode）。"""
        if len(key) != 16:
            raise Pan115Error("115 下载协议要求 16 字节 key")
        body = bytearray(payload.encode("utf-8"))
        Pan115Crypto._symmetric_encode(body, key)
        return base64.b64encode(Pan115Crypto._rsa_encrypt(key + bytes(body))).decode("ascii")

    @staticmethod
    def decode(data: str, key: bytes) -> str:
        """响应 `data`（base64）→ 明文 JSON（Crypto.kt decode）。"""
        if len(key) != 16:
            raise Pan115Error("115 下载协议要求 16 字节 key")
        # Kotlin 用 Base64.getMimeDecoder()：忽略换行等非字母表字符，Python 的 validate=False 等价
        decrypted = Pan115Crypto._rsa_decrypt(base64.b64decode(data, validate=False))
        if len(decrypted) <= 16:
            raise Pan115Error("115 下载响应长度异常")
        salt = decrypted[:16]
        body = bytearray(decrypted[16:])
        Pan115Crypto._symmetric_decode(body, key, salt)
        return bytes(body).decode("utf-8", "replace")

    # ---- 对称层（Crypto.kt symmetricEncode / symmetricDecode / deriveKey / xorTransform） ----

    @staticmethod
    def _symmetric_encode(data: bytearray, key: bytes) -> None:
        """XOR(deriveKey(key,4)) → 反转 → XOR(LONG_KEY)，就地改写。"""
        Pan115Crypto._xor_transform(data, Pan115Crypto._derive_key(key, 4))
        data[:] = data[::-1]
        Pan115Crypto._xor_transform(data, _LONG_KEY)

    @staticmethod
    def _symmetric_decode(data: bytearray, key: bytes, salt: bytes) -> None:
        """XOR(deriveKey(salt,12)) → 反转 → XOR(deriveKey(key,4))，就地改写。"""
        Pan115Crypto._xor_transform(data, Pan115Crypto._derive_key(salt, 12))
        data[:] = data[::-1]
        Pan115Crypto._xor_transform(data, Pan115Crypto._derive_key(key, 4))

    @staticmethod
    def _derive_key(seed: bytes, size: int) -> bytes:
        """key[i] = ((seed[i % len] + KEY_TABLE[size*i]) & 0xff) ^ KEY_TABLE[size*(size-1-i)]。"""
        out = bytearray(size)
        for i in range(size):
            left = _KEY_TABLE[size * i]
            right = _KEY_TABLE[size * (size - 1 - i)]
            out[i] = (((seed[i % len(seed)] + left) & 0xFF) ^ right) & 0xFF
        return bytes(out)

    @staticmethod
    def _xor_transform(data: bytearray, key: bytes) -> None:
        """先处理 len%4 的前缀，其余整体平移。"""
        offset = len(data) % 4
        for i in range(offset):
            data[i] ^= key[i % len(key)]
        for i in range(offset, len(data)):
            data[i] ^= key[(i - offset) % len(key)]

    # ---- RSA 层（Crypto.kt rsaEncrypt / rsaDecrypt / toFixedLength） ----

    @staticmethod
    def _rsa_encrypt(data: bytes) -> bytes:
        """PKCS#1 v1.5 填充后按公钥指数 modPow，128 字节大端定长输出。"""
        out = bytearray()
        offset = 0
        while offset < len(data):
            size = min(_RSA_ENCODE_BLOCK, len(data) - offset)
            block = bytearray(b"\xff" * _RSA_BLOCK)
            block[0] = 0x00
            block[1] = 0x02
            separator = _RSA_BLOCK - size - 1
            block[separator] = 0x00
            block[separator + 1:separator + 1 + size] = data[offset:offset + size]
            out += Pan115Crypto._fixed_length(pow(int.from_bytes(block, "big"), _EXPONENT, _MODULUS))
            offset += size
        return bytes(out)

    @staticmethod
    def _rsa_decrypt(data: bytes) -> bytes:
        """按 128 字节分块 modPow，再剥掉 `00 02 <填充> 00 <数据>` 的填充。"""
        out = bytearray()
        offset = 0
        while offset < len(data):
            size = min(_RSA_BLOCK, len(data) - offset)
            plain = Pan115Crypto._fixed_length(
                pow(int.from_bytes(data[offset:offset + size], "big"), _EXPONENT, _MODULUS)
            )
            start = -1
            for i in range(2, len(plain)):
                if plain[i] == 0:
                    start = i + 1
                    break
            if not 1 <= start < len(plain):
                raise Pan115Error("115 下载响应缺少 RSA 分隔符")
            out += plain[start:]
            offset += size
        return bytes(out)

    @staticmethod
    def _fixed_length(value: int) -> bytes:
        """整数 → 固定 128 字节大端（左补 0；超长取低位 128 字节）。"""
        raw = value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")
        if len(raw) == _RSA_BLOCK:
            return raw
        out = bytearray(_RSA_BLOCK)
        if len(raw) > _RSA_BLOCK:
            out[:] = raw[-_RSA_BLOCK:]
        else:
            out[_RSA_BLOCK - len(raw):] = raw
        return bytes(out)


# --------------------------------------------------------------------------- #
# 链接 / 口令识别
# --------------------------------------------------------------------------- #

_URL_RE = re.compile(
    r"(?:https?://)?(?:[A-Za-z0-9-]+\.)*115[A-Za-z0-9-]*\.(?:com|cn)/s/(?P<code>[A-Za-z0-9]+)",
    re.I,
)
#: `115xxx.com/sw…`（无 /s/ 的口令形态）与 `sw…-<码>` 连写
_FLAT_RE = re.compile(
    r"(?:https?://)?(?:[A-Za-z0-9-]+\.)*115[A-Za-z0-9-]*\.(?:com|cn)/"
    r"(?P<code>sw[A-Za-z0-9]+)(?:[-\u2013\u2014](?P<pass>[A-Za-z0-9]{4,8}))?",
    re.I,
)
_BARE_RE = re.compile(
    r"(?<![\w:/.-])(?P<code>sw[A-Za-z0-9]{5,})(?:[-\u2013\u2014](?P<pass>[A-Za-z0-9]{4,8}))?(?!\w)",
    re.I,
)
_PASSWORD_PARAM_RE = re.compile(
    r"[?&](?:password|pwd|passcode|receive_code)=([A-Za-z0-9]{2,12})", re.I
)
_PASSWORD_TEXT_RE = re.compile(
    r"(?:访问码|提取码|密码|口令)\s*[:：]?\s*([A-Za-z0-9]{4,12})"
)
_LEGACY_RE = re.compile(r"115[A-Za-z0-9-]*\.(?:com|cn)/(?:share|shtml)", re.I)

#: 识别规则：netdisk/__init__.detect() 读**模块级** patterns，base.NetdiskClient 读实例属性
_PATTERNS = (
    r"115(?:cdn|rc|yun)?\.com/s/",
    r"115[A-Za-z0-9-]*\.(?:com|cn)/[A-Za-z0-9]",
    r"(?<![\w:/.-])sw[A-Za-z0-9]{5,}(?:[-\u2013\u2014][A-Za-z0-9]{4,8})?(?!\w)",
)

#: 模块级三元组（注册表 detect()/doctor 直接用；与 Client 上的同名属性指向同一份数据）
platform = "pan115"
patterns = _PATTERNS
verified = False


def parse_share(text: str) -> tuple[str, str]:
    """从链接或「链接+口令」整段文案里取出 (share_code, passcode)。

    认不出就报错；旧式 `115.com/share/<code>.shtml` 页面不猜结构，抛 NotImplementedError。
    """
    raw = (text or "").strip()
    if not raw:
        raise Pan115Error("空链接")

    code = ""
    passcode = ""
    match = _URL_RE.search(raw) or _FLAT_RE.search(raw)
    if match:
        code = match.group("code")
        passcode = match.groupdict().get("pass") or ""
    else:
        bare = _BARE_RE.search(raw)
        if bare:
            code = bare.group("code")
            passcode = bare.group("pass") or ""
        elif _LEGACY_RE.search(raw):
            raise NotImplementedError(
                "旧式 115 分享页（/share/<code>.shtml）的 HTML 解析未实现：没有页面样本，不猜选择器"
            )

    if not code:
        raise Pan115Error(f"认不出 115 分享链接：{raw[:120]}")

    if not passcode:
        param = _PASSWORD_PARAM_RE.search(raw)
        if param:
            passcode = param.group(1)
    if not passcode:
        text_hit = _PASSWORD_TEXT_RE.search(raw)
        if text_hit:
            passcode = text_hit.group(1)
    return code, passcode


# --------------------------------------------------------------------------- #
# 请求层
# --------------------------------------------------------------------------- #


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


@dataclass
class _Reply:
    status: int
    url: str
    headers: object
    body: bytes

    @property
    def set_cookies(self) -> list[str]:
        """全部 Set-Cookie 原始行（同名多条都保留）。"""
        try:
            return list(self.headers.get_all("Set-Cookie") or [])
        except AttributeError:
            return []

    def json(self) -> dict:
        try:
            return json.loads(self.body.decode("utf-8", "replace"))
        except json.JSONDecodeError as e:
            raise Pan115Error(f"115 返回不是 JSON（HTTP {self.status}）") from e


def _call(
    method: str,
    url: str,
    headers: dict | None = None,
    body: bytes | None = None,
    timeout: int = 30,
    follow: bool = True,
) -> _Reply:
    """发请求并保留**全部** Set-Cookie。

    不用 core.request 的原因：它的 `dict(r.headers)` 会把同名 Set-Cookie 互相覆盖，而 115 直链
    依赖 path 绑定的那条 CDN Cookie —— 丢了就 403（源码注释 `no cookie value`）。
    """
    hdrs = {"Accept-Encoding": "identity", "Accept-Language": "zh-CN,zh;q=0.9"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=body, method=method.upper(), headers=hdrs)
    opener = urllib.request.build_opener() if follow else urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as resp:
            return _Reply(resp.status, resp.geturl(), resp.headers, resp.read())
    except urllib.error.HTTPError as e:
        return _Reply(e.code, e.geturl() or url, e.headers, e.read() or b"")
    except Exception as e:  # 连接失败 / 超时 / DNS
        raise Pan115Error(f"网络请求失败：{type(e).__name__}: {e}") from e


def _base_headers(cookie: str, referer: str, ua: str = "") -> dict:
    headers = {
        "User-Agent": ua or WEB_UA,
        "Accept": "application/json, text/plain, */*",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": referer,
    }
    if cookie:
        headers["Cookie"] = cookie
    return headers


def _form_headers(cookie: str, referer: str, ua: str = "") -> dict:
    headers = _base_headers(cookie, referer, ua)
    headers["Content-Type"] = "application/x-www-form-urlencoded; charset=utf-8"
    return headers


def _form(pairs) -> bytes:
    return urllib.parse.urlencode(list(pairs)).encode("utf-8")


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #


def _int(value, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("true", "1", "yes")


def _errno_of(payload: dict) -> int:
    return _int(payload.get("errno", payload.get("errNo", 0)))


_ERROR_TEXT = {
    ERRNO_LOGIN_TIMEOUT: "登录已过期，请重新登录 115 网盘",
    ERRNO_NEED_CODE: "该分享需要访问码，请带提取码重新解析",
    ERRNO_WRONG_CODE: "访问码错误，请检查后重试",
    ERRNO_SHARE_GONE: "分享链接不存在或已被删除",
    4100016: "不允许分享空文件夹",
    ERRNO_BUSY: "上一次操作还没完成，请稍后重试",
    ERRNO_NEED_CONFIRM: "服务端要求二次确认（删除旧文件等）",
    ERRNO_WEB_SIZE_LIMIT: "115 拒绝向网页端下发该文件的直链（文件过大）",
    ERRNO_CLIENT_TOO_OLD: "115 判定当前标识版本过低、拒绝下发直链",
}


def _check_state(payload: dict, fallback: str) -> None:
    """成功判定 `state`；失败按错误码给可读提示（Pan115Api.checkState）。"""
    if payload.get("state") is True or _truthy(payload.get("state")):
        return
    errno = _errno_of(payload)
    raw = str(payload.get("error") or payload.get("msg") or "")
    message = _ERROR_TEXT.get(errno) or raw or fallback
    if errno:
        message = f"{message}（errno={errno}）"
    raise Pan115Error(message, errno)


def _merge_cookies(*parts: str) -> str:
    return "; ".join(p.strip() for p in parts if p and p.strip())


def _cookie_value(cookie: str, name: str) -> str:
    for part in cookie.split(";"):
        pair = part.strip()
        if pair.startswith(f"{name}=") and len(pair) > len(name) + 1:
            return pair[len(name) + 1:]
    return ""


def _filter_login_cookies(raw: str) -> str:
    """只保留登录 Cookie 的必需字段（Pan115Constants.filterLoginCookies）。"""
    kept: dict[str, str] = {}
    for part in raw.split(";"):
        pair = part.strip()
        eq = pair.find("=")
        if eq <= 0:
            continue
        key, value = pair[:eq], pair[eq + 1:]
        if key in COOKIE_KEEP_KEYS and key not in kept:
            kept[key] = value
    if not kept:
        return raw.strip()
    return "; ".join(f"{k}={v}" for k, v in kept.items())


def _login_cookie() -> str:
    """从 cred("pan115") 取登录 Cookie（字符串或 {"cookie": …} 两种形态都认）。"""
    value = cred("pan115")
    raw = ""
    if isinstance(value, str):
        raw = value.strip()
    elif isinstance(value, dict):
        for key in ("cookie", "cookies", "Cookie"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                raw = candidate.strip()
                break
    return _filter_login_cookies(raw) if raw else ""


def _uid_from_cookie(cookie: str) -> str:
    """`UID=103616022_A1_<ts>` → `103616022`（Pan115Constants.extractUserId）。"""
    return _cookie_value(cookie, "UID").split("_", 1)[0].strip()


def _share_referer(share_code: str, passcode: str) -> str:
    if passcode:
        return f"{SHARE_HOST}/s/{share_code}?password={passcode}&"
    return f"{SHARE_HOST}/s/{share_code}"


_PATH_ATTR_RE = re.compile(r"[;\s]path=([^;]+)", re.I)


def _download_cookie(set_cookies: list[str]) -> str:
    """取 Set-Cookie 里 path 绑定的那条 `name=value`（Pan115Api.downloadCookie）。"""
    fallback = ""
    for raw in set_cookies:
        pair = raw.split(";", 1)[0].strip()
        name = pair.split("=", 1)[0]
        if not name or "=" not in pair:
            continue
        if name.lower() in ("expires", "path", "domain"):
            continue
        if not fallback:
            fallback = pair
        found = _PATH_ATTR_RE.search(raw)
        path = (found.group(1).strip() if found else "")
        if path and path != "/":
            return pair
    return fallback


def _valid_version(value: str) -> bool:
    """形如 36.0.1 / 36.0.10；空值、垃圾串一律拒绝（Pan115Constants.applyClientVersion）。"""
    text = (value or "").strip()
    if not text or len(text) > 16 or not text[0].isdigit():
        return False
    return all(ch.isdigit() or ch == "." for ch in text)


_client_version = ""


def _refresh_client_version() -> None:
    """拉一次当前 Windows 客户端版本号（进程级缓存，失败保留兜底值）。"""
    global _client_version
    if _client_version:
        return
    try:
        reply = _call("GET", APP_VERSION_URL, headers=_base_headers("", REFERER))
        payload = reply.json()
        version = str((((payload.get("data") or {}).get("win") or {}).get("version_code")) or "")
        if _valid_version(version):
            _client_version = version.strip()
    except Exception:  # 版本接口挂了不影响后续请求
        pass
    if not _client_version:
        _client_version = CLIENT_UA_VERSION_FALLBACK


def _client_ua() -> str:
    _refresh_client_version()
    return f"Mozilla/5.0 115Browser/{_client_version}"


def _media_headers(cdn_cookie: str) -> dict:
    """直链请求要带客户端 UA + 登录 Cookie + 响应头下发的 CDN Cookie。"""
    headers = {"User-Agent": _client_ua(), "Referer": DOWNLOAD_REFERER}
    cookie = _merge_cookies(_login_cookie(), cdn_cookie)
    if cookie:
        headers["Cookie"] = cookie
    return headers


# --------------------------------------------------------------------------- #
# 客户端
# --------------------------------------------------------------------------- #


class Client:
    """115 网盘分享解析（读为主；写操作只在有登录态时走转存兜底）。"""

    platform = "pan115"
    patterns = _PATTERNS
    verified = False

    # ---------- 对内接口 ----------

    def _share_snap(self, share_code: str, passcode: str, cid: str = ROOT_CID,
                    offset: int = 0, limit: int = PAGE_LIMIT) -> dict:
        """GET /share/snap，返回 data 段。"""
        params = {
            "share_code": share_code,
            "receive_code": passcode,
            "offset": offset,
            "limit": limit,
            "asc": 0,
            "cid": cid or ROOT_CID,
            "format": "json",
        }
        url = f"{SHARE_SNAP_URL}?{urllib.parse.urlencode(params)}"
        reply = _call(
            "GET",
            url,
            headers=_base_headers(_login_cookie(), _share_referer(share_code, passcode)),
        )
        payload = reply.json()
        _check_state(payload, "获取分享列表失败")
        return payload.get("data") or {}

    @staticmethod
    def _share_file(item: dict) -> ShareFile | None:
        """分享列表项 → ShareFile（`fc == 0` 为目录，目录 ID 取 cid、文件 ID 取 fid）。"""
        fid = str(item.get("fid") or "")
        is_dir = _int(item.get("fc"), 0 if not fid else 1) == 0
        file_id = str(item.get("cid") or "") if is_dir else fid
        if not file_id:
            return None
        return ShareFile(
            fid=file_id,
            name=str(item.get("n") or ""),
            size=0 if is_dir else _int(item.get("s")),
            is_dir=is_dir,
            extra={
                "pid": str(item.get("pid") or ""),
                "mtime": str(item.get("t") or ""),
                "raw": item,
            },
        )

    # ---------- NetdiskClient ----------

    def parse(self, url: str) -> ShareInfo:
        """识别链接/口令 → 列分享根目录。"""
        share_code, passcode = parse_share(url)
        data = self._share_snap(share_code, passcode, ROOT_CID)
        login = _login_cookie()
        files = [f for f in (self._share_file(item) for item in (data.get("list") or [])) if f]
        share_info = data.get("shareinfo") or {}
        user_info = data.get("userinfo") or {}
        return ShareInfo(
            platform=self.platform,
            share_id=share_code,
            passcode=passcode,
            title=str(share_info.get("share_title") or ""),
            files=files,
            raw={
                # 取直链必需：分享者 UID（缺它 /share/downurl 直接拒）
                "user_id": str(user_info.get("user_id") or "") or _uid_from_cookie(login),
                "share_state": _int(data.get("share_state", share_info.get("share_state", 0))),
                "count": _int(data.get("count")),
                "cid": ROOT_CID,
            },
        )

    def list_dir(self, share: ShareInfo, item: ShareFile) -> list[ShareFile]:
        """展开分享里的子目录（Protocol 之外的补充；item 必须是 is_dir）。"""
        if not item.is_dir:
            raise Pan115Error("list_dir 只接受目录项")
        data = self._share_snap(share.share_id, share.passcode, item.fid)
        return [f for f in (self._share_file(i) for i in (data.get("list") or [])) if f]

    def direct(self, share: ShareInfo, item: ShareFile) -> DirectLink:
        """取单文件直链；大文件（50028）按需走「转存 + 电脑端加密取链」。"""
        if item.is_dir:
            raise Pan115Error("这是文件夹，先用 list_dir() 展开到具体文件再取直链")
        user_id = str(share.raw.get("user_id") or "")
        if not user_id:
            raise Pan115Error("缺少分享者标识（user_id），请重新解析分享链接")

        params = [("dl", "1"), ("user_id", user_id), ("share_code", share.share_id),
                  ("file_id", item.fid)]
        if share.passcode:
            params.append(("receive_code", share.passcode))
        url = f"{SHARE_DOWNLOAD_URL}?{urllib.parse.urlencode(params)}"
        reply = _call(
            "GET",
            url,
            headers=_base_headers(
                _login_cookie(),
                _share_referer(share.share_id, share.passcode),
                _client_ua(),
            ),
        )
        payload = reply.json()
        try:
            _check_state(payload, "获取下载链接失败")
        except Pan115Error as e:
            if e.errno == ERRNO_WEB_SIZE_LIMIT:
                return self._direct_via_transfer(share, item)
            raise

        data = payload.get("data") or {}
        # 网页 JS 取 file_url_302 || file_url || url.url
        file_url = (
            str(data.get("file_url_302") or "")
            or str(data.get("file_url") or "")
            or str((data.get("url") or {}).get("url") or "")
        )
        if not file_url:
            raise Pan115Error("115 分享接口没返回直链")
        return DirectLink(
            url=file_url,
            headers=_media_headers(_download_cookie(reply.set_cookies)),
            size=_int(data.get("fs"), item.size),
        )

    # ---------- 大文件兜底：转存临时目录 + 电脑端取链 ----------

    def _direct_via_transfer(self, share: ShareInfo, item: ShareFile) -> DirectLink:
        """50028 兜底：转存到临时目录 → 取 pickcode → proapi 加密取链。

        这一段全是写操作（建目录 + 转存），所以先看 `cred("pan115")`：没有登录态直接抛
        Pan115LoginRequired（「需要登录」），不静默往云端写。
        """
        cookie = _login_cookie()
        if not cookie:
            raise Pan115LoginRequired(
                "需要登录：115 大文件直链要先把文件转存到自己的网盘（写操作），"
                "当前 cred(\"pan115\") 没有登录态；先登录 115 再重试"
            )

        root_cid = self._ensure_temp_root(cookie)
        sub_cid = self._create_dir(root_cid, f"{TEMP_SUBDIR_PREFIX}{secrets.token_hex(4)}", cookie)
        self._receive(share, item, sub_cid, cookie)
        pickcode = self._pickcode_in(sub_cid, item.name, cookie)
        link = self._app_download_link(pickcode, cookie)
        # 记下来，下载完成后由调用方 release_temp() 清理（不自动删，见文件头说明）
        share.raw["pan115_temp"] = {"root": root_cid, "sub": sub_cid}
        return link

    def _ensure_temp_root(self, cookie: str) -> str:
        """找到（或新建）临时转存根目录。"""
        for offset in (0, PAGE_LIMIT, 2 * PAGE_LIMIT):
            params = {
                "aid": "1", "cid": ROOT_CID, "o": "user_ptime", "asc": "0",
                "offset": offset, "show_dir": "1", "limit": PAGE_LIMIT,
                "snap": "0", "natsort": "1", "record_open_time": "1",
                "count_folders": "1", "format": "json",
            }
            url = f"{FILES_URL}?{urllib.parse.urlencode(params)}"
            payload = _call("GET", url, headers=_base_headers(cookie, REFERER)).json()
            _check_state(payload, "获取文件列表失败")
            items = payload.get("data") or []
            for entry in items:
                if str(entry.get("n") or "").strip() != TEMP_DIR_NAME:
                    continue
                if str(entry.get("fid") or ""):
                    continue  # 同名文件，不是目录
                cid = str(entry.get("cid") or "")
                if cid:
                    return cid
            if len(items) < PAGE_LIMIT:
                break
        return self._create_dir(ROOT_CID, TEMP_DIR_NAME, cookie)

    def _create_dir(self, pid: str, name: str, cookie: str) -> str:
        """POST /files/add（pid、cname）→ 新目录 cid。"""
        reply = _call(
            "POST",
            FILE_ADD_URL,
            headers=_form_headers(cookie, REFERER),
            body=_form([("pid", pid or ROOT_CID), ("cname", name)]),
        )
        payload = reply.json()
        _check_state(payload, "新建文件夹失败")
        cid = str(payload.get("cid") or "") or str((payload.get("data") or {}).get("cid") or "")
        if not cid:
            raise Pan115Error("新建文件夹失败：响应缺少 cid")
        return cid

    def _receive(self, share: ShareInfo, item: ShareFile, to_cid: str, cookie: str) -> None:
        """POST /share/receive：把分享里的一个文件转存到 to_cid。"""
        reply = _call(
            "POST",
            SHARE_RECEIVE_URL,
            headers=_form_headers(cookie, REFERER),
            body=_form([
                ("share_code", share.share_id),
                ("receive_code", share.passcode),
                ("file_id", item.fid),
                ("cid", to_cid or ROOT_CID),
            ]),
        )
        _check_state(reply.json(), "转存失败")

    def _pickcode_in(self, cid: str, name: str, cookie: str) -> str:
        """在刚转存的临时子目录里取 pickcode（`pc`）。"""
        params = {
            "aid": "1", "cid": cid, "o": "user_ptime", "asc": "0", "offset": 0,
            "show_dir": "1", "limit": PAGE_LIMIT, "snap": "0", "natsort": "1",
            "record_open_time": "1", "count_folders": "1", "format": "json",
        }
        url = f"{FILES_URL}?{urllib.parse.urlencode(params)}"
        payload = _call("GET", url, headers=_base_headers(cookie, REFERER)).json()
        _check_state(payload, "获取文件列表失败")
        entries = payload.get("data") or []
        files = [e for e in entries if str(e.get("fid") or "")]
        picked = next((e for e in files if str(e.get("n") or "") == name), None)
        if picked is None and len(files) == 1:
            picked = files[0]  # 子目录是新建的，里面只有一个文件
        if picked is None:
            raise Pan115Error("转存后在临时目录里找不到该文件（可能被重名或转存失败）")
        pickcode = str(picked.get("pc") or "")
        if not pickcode:
            raise Pan115Error("转存后的文件项缺少 pickcode")
        return pickcode

    def _app_download_link(self, pickcode: str, cookie: str) -> DirectLink:
        """POST proapi.115.com/app/chrome/downurl?t=<秒>，data = Pan115Crypto.encode(...)。"""
        key = Pan115Crypto.new_key()
        payload_json = json.dumps({"pickcode": pickcode}, separators=(",", ":"))
        url = f"{APP_DOWNLOAD_URL}?t={int(time.time())}"
        reply = _call(
            "POST",
            url,
            headers=_form_headers(cookie, DOWNLOAD_REFERER, _client_ua()),
            body=_form([("data", Pan115Crypto.encode(payload_json, key))]),
        )
        payload = reply.json()
        _check_state(payload, "获取下载链接失败")
        encrypted = str(payload.get("data") or "")
        if not encrypted:
            raise Pan115Error("电脑端取链接口没返回加密数据")
        decoded = json.loads(Pan115Crypto.decode(encrypted, key))
        info = next(
            (v for v in decoded.values() if isinstance(v, dict) and isinstance(v.get("url"), dict)),
            None,
        )
        file_url = str(((info or {}).get("url") or {}).get("url") or "")
        if not file_url:
            raise Pan115Error("电脑端取链接口没返回直链")
        return DirectLink(
            url=file_url,
            headers=_media_headers(_download_cookie(reply.set_cookies)),
            size=_int((info or {}).get("file_size")),
        )

    def release_temp(self, share: ShareInfo) -> None:
        """删掉转存用的临时子目录（写操作，需登录态；下载完再调）。"""
        temp = share.raw.get("pan115_temp") or {}
        sub = str(temp.get("sub") or "")
        if not sub:
            return
        cookie = _login_cookie()
        if not cookie:
            raise Pan115LoginRequired("需要登录：删除 115 临时转存目录需要登录态")
        body = _form([("pid", str(temp.get("root") or ROOT_CID)), ("fid[0]", sub), ("ignore_warn", "1")])
        reply = _call("POST", FILE_DELETE_URL, headers=_form_headers(cookie, REFERER), body=body)
        payload = reply.json()
        if _errno_of(payload) == ERRNO_NEED_CONFIRM:  # 按文档再确认一次
            reply = _call("POST", FILE_DELETE_URL, headers=_form_headers(cookie, REFERER), body=body)
            payload = reply.json()
        _check_state(payload, "删除临时目录失败")
        share.raw.pop("pan115_temp", None)


#: 模块级实例（与 netdisk 适配层其余平台一致）
client = Client()
