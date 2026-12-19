"""蓝奏云优享版（`ilanzou.*`）分享解析：列目录 + 直链（AES-128-ECB 参数）。

手法来自 tidain/YunX-Desktop 的 ILanzouApi.kt / ILanzouConstants.kt（AGPL-3.0，按行为重写，只用标准库）。

端点（全部取自源码）：
  设备号    GET  https://apis.ilanzou.com/unproved/getUuid
  分享列表  GET  https://apix.ilanzou.com/unproved/share/list
  分享直链  GET  https://apix.ilanzou.com/unproved/file/redirect   （302 Location 或 JSON url）

公共 query：uuid / devType=6 / devCode=uuid / devModel / devVersion=125 / appVersion="" /
           timestamp=AES(ms) / extra=2（分享接口不带 appToken）。
下载 query：downloadId=AES("<fileId>|<userId>")、auth=AES("<fileId>|<ts>")、timestamp=AES("<ts>")、
           enable=1、devType=6、uuid、shareId；appToken 特殊编码（%3A 还原成冒号）。

未实现：
  - 转存（/proved/file/transfer、/proved/file/transfer/num）与个人盘（账户/列表/删除）；
    这些要登录态 appToken，本适配器只做匿名分享读取。
凭据：cred("ilanzou") 读 uuid / appToken / userId / password（登录态未使用，仅取 uuid 与 userId）。

注意：本模块域名是 `ilanzou.*`，与蓝奏云（lanzou*）不是一套接口；注册表里必须排在 lanzou 之前
或由 lanzou 的正则排除——lanzou.py 的正则锚定整串，不会吃 ilanzou.com。
"""

from __future__ import annotations

import json
import re
import time
from urllib.parse import quote_plus, urljoin, urlparse

from ..core import UA_CHROME, FetchError, request
from .base import DirectLink, ShareFile, ShareInfo, cred

_UA = UA_CHROME

API_BASE = "https://apis.ilanzou.com"
SHARE_API_BASE = "https://apix.ilanzou.com"
WEB_SITE = "https://www.ilanzou.com"
GET_UUID = f"{API_BASE}/unproved/getUuid"
SHARE_LIST = f"{SHARE_API_BASE}/unproved/share/list"
SHARE_REDIRECT = f"{SHARE_API_BASE}/unproved/file/redirect"

DEV_TYPE = "6"
DEV_MODEL = "chrome"
DEV_VERSION = "125"
SHARE_DEV_MODEL = "Chrome"
PAGE_SIZE = 60
FILE_PREFIX = "f:"
FOLDER_PREFIX = "d:"
AES_KEY = b"lanZouY-disk-app"

_UUID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_SHARE_ID_RE = re.compile(r"/s/([A-Za-z0-9_-]+)")
_HOST_RE = re.compile(r"(?i)^(?:https?://)?(?:[a-z0-9-]+\.)*ilanzou\.(?:com|cn|net)(?::\d+)?/")


# ---------------------------------------------------------------- AES-128-ECB

def _rotl8(x: int, n: int) -> int:
    return ((x << n) | (x >> (8 - n))) & 0xFF


def _build_sbox() -> list[int]:
    """按 GF(2^8) 定义生成 S 盒（避免手抄 256 字节表出错）。"""
    p = q = 1
    box = [0] * 256
    while True:
        p = p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)  # p *= 3
        q ^= (q << 1) & 0xFF
        q ^= (q << 2) & 0xFF
        q ^= (q << 4) & 0xFF
        q &= 0xFF
        if q & 0x80:  # q /= 3
            q ^= 0x09
        x = (q ^ _rotl8(q, 1) ^ _rotl8(q, 2) ^ _rotl8(q, 3) ^ _rotl8(q, 4)) & 0xFF
        box[p] = x ^ 0x63
        if p == 1:
            break
    box[0] = 0x63
    return box


_SBOX = _build_sbox()


def _xtime(a: int) -> int:
    return ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else (a << 1) & 0xFF


def _gmul(a: int, b: int) -> int:
    result = 0
    while b:
        if b & 1:
            result ^= a
        a = _xtime(a)
        b >>= 1
    return result


def _expand_key(key: bytes) -> list[list[int]]:
    words = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    rcon = 1
    for i in range(4, 44):
        temp = list(words[i - 1])
        if i % 4 == 0:
            temp = temp[1:] + temp[:1]
            temp = [_SBOX[b] for b in temp]
            temp[0] ^= rcon
            rcon = _xtime(rcon)
        words.append([words[i - 4][j] ^ temp[j] for j in range(4)])
    return [sum(words[4 * r:4 * r + 4], []) for r in range(11)]


def _encrypt_block(block: bytes, round_keys: list[list[int]]) -> bytes:
    state = [block[i] ^ round_keys[0][i] for i in range(16)]
    for rnd in range(1, 11):
        state = [_SBOX[b] for b in state]
        prev = state[:]
        for row in range(1, 4):  # ShiftRows（列主序：state[c*4+r]）
            for col in range(4):
                state[col * 4 + row] = prev[((col + row) % 4) * 4 + row]
        if rnd != 10:
            out = [0] * 16
            for col in range(4):
                a = state[col * 4:col * 4 + 4]
                out[col * 4 + 0] = _gmul(a[0], 2) ^ _gmul(a[1], 3) ^ a[2] ^ a[3]
                out[col * 4 + 1] = a[0] ^ _gmul(a[1], 2) ^ _gmul(a[2], 3) ^ a[3]
                out[col * 4 + 2] = a[0] ^ a[1] ^ _gmul(a[2], 2) ^ _gmul(a[3], 3)
                out[col * 4 + 3] = _gmul(a[0], 3) ^ a[1] ^ a[2] ^ _gmul(a[3], 2)
            state = out
        state = [state[i] ^ round_keys[rnd][i] for i in range(16)]
    return bytes(state)


def aes_hex(plain: str, key: bytes = AES_KEY) -> str:
    """AES/ECB/PKCS5Padding → 小写十六进制（ILanzouApi.aesHex）。"""
    data = plain.encode("utf-8")
    pad = 16 - len(data) % 16
    data += bytes([pad]) * pad
    round_keys = _expand_key(key)
    return b"".join(_encrypt_block(data[i:i + 16], round_keys) for i in range(0, len(data), 16)).hex()


def selftest() -> dict:
    """AES 自测：FIPS-197 C.1 官方向量 + S 盒抽样 + PKCS5 填充长度。"""
    key = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    block = bytes.fromhex("00112233445566778899aabbccddeeff")
    want = "69c4e0d86a7b0430d8cdb78070b4c55a"
    got = _encrypt_block(block, _expand_key(key)).hex()
    return {
        "fips197_key_len": len(AES_KEY),
        "fips197_ok": got == want,
        "fips197_got": got,
        "fips197_want": want,
        "sbox_spot": [_SBOX[0x00], _SBOX[0x53], _SBOX[0xFF]],
        "sbox_spot_want": [0x63, 0xED, 0x16],
        "pad_15_bytes_hex_len": len(aes_hex("a" * 15)),
        "pad_16_bytes_hex_len": len(aes_hex("a" * 16)),
    }


# ---------------------------------------------------------------- 小工具

def _encode(value: str) -> str:
    """按上游 encodeToken：标准 query 编码后把 %3A 还原成字面冒号。"""
    return quote_plus(value, safe="").replace("%3A", ":")


def _cred() -> dict:
    raw = cred("ilanzou")
    if isinstance(raw, str) and raw:
        return {"appToken": raw}
    return raw if isinstance(raw, dict) else {}


def _code_of(data: dict, default: int = -1) -> int:
    try:
        return int(data.get("code"))
    except (TypeError, ValueError):
        return default


def _common_headers(json_body: bool = False) -> dict:
    headers = {
        "User-Agent": _UA,
        "Origin": WEB_SITE,
        "Referer": f"{WEB_SITE}/",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        # 该站 CDN/WAF（ESA + acw_tc）对“裸”HTTP 客户端会返回空列表，需补 Chrome 客户端提示头
        "sec-ch-ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-site",
    }
    if json_body:
        headers["Content-Type"] = "application/json; charset=utf-8"
    return headers


def _parse_item(item: dict) -> ShareFile | None:
    file_type = int(item.get("fileType") or 0)
    if file_type == 2:
        fid = str(item.get("folderId") or "")
        if not fid or fid == "0":
            return None
        return ShareFile(
            fid=FOLDER_PREFIX + fid,
            name=str(item.get("folderName") or fid),
            is_dir=True,
            extra={"time": item.get("updTime") or item.get("addTime") or ""},
        )
    fid = str(item.get("fileId") or "")
    if not fid or fid == "0":
        return None
    return ShareFile(
        fid=FILE_PREFIX + fid,
        name=str(item.get("fileName") or fid),
        size=int(item.get("fileSize") or 0) * 1024,  # 服务端单位 KiB
        extra={"time": item.get("updTime") or item.get("addTime") or ""},
    )


# ---------------------------------------------------------------- 适配器

class Client:
    """蓝奏优享匿名分享：parse() 列目录，direct() 取直链。"""

    platform = "ilanzou"
    patterns = (
        r"(?i)^(?:https?://)?(?:[a-z0-9-]+\.)*ilanzou\.(?:com|cn|net)(?::\d+)?/",
    )
    verified = False

    def __init__(self) -> None:
        self._uuid = ""

    # ---- 公共参数 ----

    def _device_uuid(self) -> str:
        if self._uuid:
            return self._uuid
        uuid = str(_cred().get("uuid") or "")
        if not _UUID_RE.match(uuid):
            uuid = self._fetch_uuid()
        if not _UUID_RE.match(uuid):
            raise FetchError("蓝奏优享未返回有效设备标识")
        self._uuid = uuid
        return uuid

    def _fetch_uuid(self) -> str:
        query = "&".join(
            f"{k}={_encode(v)}"
            for k, v in (
                ("uuid", ""),
                ("devType", DEV_TYPE),
                ("devCode", ""),
                ("devModel", DEV_MODEL),
                ("devVersion", DEV_VERSION),
                ("appVersion", ""),
                ("timestamp", aes_hex(str(int(time.time() * 1000)))),
                ("extra", "2"),
            )
        )
        data = self._get_json(f"{GET_UUID}?{query}")
        return str(data.get("uuid") or "")

    def _get_json(self, url: str, check_code: bool = True) -> dict:
        resp = request(url, headers=_common_headers(), follow=False)
        content_type = (resp.header("Content-Type") or "").lower()
        if resp.status == 409 and "text/html" in content_type:
            raise FetchError("蓝奏优享的访问验证未通过，请稍后重试或使用网页登录")
        if resp.status in (401, 403):
            raise FetchError("蓝奏优享登录已过期，请重新登录")
        body = resp.text
        try:
            data = json.loads(body)
        except json.JSONDecodeError as e:
            if "text/html" in content_type:
                raise FetchError("蓝奏优享的访问验证未通过，请稍后重试或使用网页登录") from e
            raise FetchError(f"蓝奏优享请求失败（HTTP {resp.status}）") from e
        code = _code_of(data)
        if check_code and code != 200:
            if code in (-1, -2):
                raise FetchError("蓝奏优享登录已过期，请重新登录")
            raise FetchError(str(data.get("msg") or f"蓝奏优享请求失败（{code}）"))
        return data

    def _share_query(self, share_id: str, params: list[tuple[str, str]]) -> str:
        uuid = self._device_uuid()
        parts = [
            ("uuid", uuid),
            ("devType", DEV_TYPE),
            ("devCode", uuid),
            ("devModel", SHARE_DEV_MODEL),
            ("devVersion", DEV_VERSION),
            ("appVersion", ""),
            ("timestamp", aes_hex(str(int(time.time() * 1000)))),
            ("extra", "2"),
            ("shareId", share_id),
        ] + params
        return "&".join(f"{k}={_encode(v)}" for k, v in parts)

    # ---- 解析 ----

    def parse(self, url: str) -> ShareInfo:
        text = (url or "").strip()
        if not _HOST_RE.match(text):
            raise FetchError(f"不是蓝奏优享域名：{url}")
        m = _SHARE_ID_RE.search(urlparse(text).path)
        if not m:
            raise FetchError(f"识别不出蓝奏优享分享 id：{url}")
        share_id = m.group(1)
        passcode = ""
        for key in ("pwd", "passcode", "password", "p"):
            pair = re.search(rf"[?&]{key}=([^&#]+)", text)
            if pair:
                passcode = pair.group(1)
                break

        files: list[ShareFile] = []
        seen: set[str] = set()
        page = 1
        while page <= 1000:
            query = self._share_query(share_id, [("offset", str(page)), ("limit", str(PAGE_SIZE))])
            data = self._get_json(f"{SHARE_LIST}?{query}", check_code=False)
            if _code_of(data) != 200:
                raise FetchError(str(data.get("msg") or "蓝奏优享分享请求失败"))
            items = data.get("list") or []
            if not items:
                break
            added = 0
            for item in items:
                if not isinstance(item, dict):
                    continue
                entry = _parse_item(item)
                if entry is None or entry.fid in seen:
                    continue
                seen.add(entry.fid)
                files.append(entry)
                added += 1
            if added == 0:
                break
            total_page = int(data.get("totalPage") or 0)
            if total_page > 0 and page >= total_page:
                break
            if total_page <= 0 and len(items) < PAGE_SIZE:
                break
            page += 1

        return ShareInfo(
            platform=self.platform,
            share_id=share_id,
            passcode=passcode,
            title=share_id,
            files=files,
            raw={"share_id": share_id, "uuid": self._device_uuid()},
        )

    # ---- 直链 ----

    def direct(self, share: ShareInfo, item: ShareFile) -> DirectLink:
        if item.is_dir:
            raise NotImplementedError("蓝奏优享目录项没有直链；子目录浏览需在 parse() 里带 folderId，本适配器未开放。")
        file_id = item.fid[len(FILE_PREFIX):] if item.fid.startswith(FILE_PREFIX) else item.fid
        share_id = share.share_id or str((share.raw or {}).get("share_id") or "")
        if not file_id or not share_id:
            raise FetchError("蓝奏优享分享信息不完整，请重新解析")

        user_id = str(_cred().get("userId") or _cred().get("user_id") or "")
        ts = int(time.time() * 1000)
        query = "&".join(
            f"{k}={_encode(v)}"
            for k, v in (
                ("downloadId", aes_hex(f"{file_id}|{user_id}")),
                ("enable", "1"),
                ("devType", DEV_TYPE),
                ("uuid", self._device_uuid()),
                ("timestamp", aes_hex(str(ts))),
                ("auth", aes_hex(f"{file_id}|{ts}")),
                ("shareId", share_id),
            )
        )
        url = f"{SHARE_REDIRECT}?{query}"
        resp = request(url, headers=_common_headers(), follow=False)
        location = resp.header("Location")
        if 300 <= resp.status < 400 and location:
            return DirectLink(
                url=urljoin(SHARE_API_BASE, location),
                headers={"User-Agent": _UA, "Referer": f"{WEB_SITE}/"},
                size=item.size,
            )
        try:
            data = json.loads(resp.text)
        except json.JSONDecodeError as e:
            raise FetchError("蓝奏优享未返回下载地址") from e
        link = str(data.get("url") or ((data.get("data") or {}) if isinstance(data.get("data"), dict) else {}).get("url") or "")
        if not link:
            raise FetchError(str(data.get("msg") or "蓝奏优享未返回下载地址，请检查文件权限"))
        return DirectLink(
            url=link,
            headers={"User-Agent": _UA, "Referer": f"{WEB_SITE}/"},
            size=item.size,
        )


platform = Client.platform
patterns = Client.patterns
verified = False
client = Client()


if __name__ == "__main__":
    print(json.dumps(selftest(), ensure_ascii=False, indent=1))
