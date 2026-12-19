"""139 网盘（中国移动·和彩云）分享适配器。

手法来自 tidain/YunX-Desktop 的 `C139Api.kt` / `C139Constants.kt`（AGPL-3.0，本项目按行为重写，
未复制代码）。分享域为 share-kd-njs.yun.139.com，三个端点：

| 用途 | 端点 | 鉴权 |
|---|---|---|
| 分享概要（标题 / 明文提取码） | POST .../IOutLink/getOutLinkGeneral | 匿名 |
| 列目录 | POST .../IOutLink/getOutLinkInfoV6 | 匿名 |
| 取直链 | POST .../IOutLink/dlFromOutLinkV3 | Authorization 可选 |

传输层（7.13+）：请求体与响应体都是 AES-128-CBC 的 base64 包装——
`base64(IV(16B) ‖ AES-CBC(PKCS5, key="PVGDwmcvfs1uV3d1", IV, 明文))`，响应解密后可能还是 gzip。
`mcloud-sign` 按**明文 body** 计算，加密只是传输包装；匿名调用（列目录）不带 Authorization、
不带 mcloud-sign，但必须带 `hcy-cool-flag: 1`（网关选解密方案的开关，缺了业务层拿不到明文 → 9530）。
标准库没有 AES，本文件自带 AES-128（只支持 16 字节密钥），自检见 `python3 -m yunx_ai.netdisk.c139 --self-test`。

已知缺口 / 未实测（写代码时刻意没猜的地方）
1. `caiyun.139.com` 短链（`/m/i?xxxxx`）未支持：短链要靠 302 落到 shareweb 才拿得到 linkID，
   上游也没有实现这条路径，`_link_id()` 直接 raise NotImplementedError。
2. 无 cookie 能否取直链未实测：上游注释写「取直链需登录」，但实现里 authorization 是可选参数，
   因此这里按「有就用、没有也试」处理，失败时把服务端 desc 原样带回。
3. 未做转存 / 上传 / 删除 / 建分享等写操作（`base.py` 约定只读）。
4. OBS 预签名直链（900s）不附加自定义请求头；若将来发现必须带 Referer，在 `direct()` 里补。
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import random
import re
import string
import time
from urllib.parse import quote

from ..core import FetchError, request
from .base import DirectLink, ShareFile, ShareInfo, cred

platform = "c139"
patterns = (
    r"yun\.139\.com/shareweb/\S*?/w/i/[A-Za-z0-9_-]+",
    r"caiyun\.139\.com/",
)
verified = False

# ---------- 端点（与 C139Constants.kt 一一对应） ----------

SHARE_BASE = "https://share-kd-njs.yun.139.com"
SHARE_GENERAL_URL = f"{SHARE_BASE}/yun-share/richlifeApp/devapp/IOutLink/getOutLinkGeneral"
SHARE_LIST_URL = f"{SHARE_BASE}/yun-share/richlifeApp/devapp/IOutLink/getOutLinkInfoV6"
SHARE_LINK_URL = f"{SHARE_BASE}/yun-share/richlifeApp/devapp/IOutLink/dlFromOutLinkV3"

# §14 分享接口 AES-CBC 固定密钥（16 字节，所有账号共用）
SHARE_AES_KEY = b"PVGDwmcvfs1uV3d1"

# 分享接口必带设备/渠道上下文头（缺任一即 9530）
SHARE_HEADERS = {
    "hcy-cool-flag": "1",
    "x-deviceinfo": "||3|12.27.0|||||chrome 150.0.0.0|360X444|zh-cn|||",
    "x-huawei-channelsrc": "10245500",
    "x-mm-source": "0002",
    "Content-Type": "application/json;charset=UTF-8",
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/150.0.0.0 Mobile Safari/537.36"
    ),
    "Origin": "https://yun.139.com",
    "Referer": "https://yun.139.com/",
    "Accept": "application/json, text/plain, */*",
}

_LINK_ID = re.compile(r"yun\.139\.com/shareweb/\S*?/w/i/([A-Za-z0-9_-]+)")
_PWD_IN_URL = re.compile(r"[?&](?:pwd|passcode)=([A-Za-z0-9]{4,8})")
_PWD_IN_TEXT = re.compile(r"(?:提取码|访问码|密码)[：:]\s*([A-Za-z0-9]{4,8})")


# ---------- AES-128-CBC（标准库没有 AES，这里自带一份；FIPS-197 严格实现） ----------

_SBOX = bytes.fromhex(
    "637c777bf26b6fc53001672bfed7ab76"
    "ca82c97dfa5947f0add4a2af9ca472c0"
    "b7fd9326363ff7cc34a5e5f171d83115"
    "04c723c31896059a071280e2eb27b275"
    "09832c1a1b6e5aa0523bd6b329e32f84"
    "53d100ed20fcb15b6acbbe394a4c58cf"
    "d0efaafb434d338545f9027f503c9fa8"
    "51a3408f929d38f5bcb6da2110fff3d2"
    "cd0c13ec5f974417c4a77e3d645d1973"
    "60814fdc222a908846eeb814de5e0bdb"
    "e0323a0a4906245cc2d3ac629195e479"
    "e7c8376d8dd54ea96c56f4ea657aae08"
    "ba78252e1ca6b4c6e8dd741f4bbd8b8a"
    "703eb5664803f60e613557b986c11d9e"
    "e1f8981169d98e949b1e87e9ce5528df"
    "8ca1890dbfe6426841992d0fb054bb16"
)
_INV_SBOX = bytearray(256)
for _i, _v in enumerate(_SBOX):
    _INV_SBOX[_v] = _i


def _mul(a: int, b: int) -> int:
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else (a << 1) & 0xFF
        b >>= 1
    return r


_MUL = {k: [_mul(a, k) for a in range(256)] for k in (2, 3, 9, 11, 13, 14)}


def _round_keys(key: bytes) -> list[bytes]:
    if len(key) != 16:
        raise ValueError("只支持 16 字节密钥（AES-128）")
    w = [list(key[4 * i:4 * i + 4]) for i in range(4)]
    rcon = 1
    for i in range(4, 44):
        temp = list(w[i - 1])
        if i % 4 == 0:
            temp = temp[1:] + temp[:1]
            temp = [_SBOX[b] for b in temp]
            temp[0] ^= rcon
            rcon = (((rcon << 1) ^ 0x1B) & 0xFF) if rcon & 0x80 else (rcon << 1) & 0xFF
        w.append([w[i - 4][j] ^ temp[j] for j in range(4)])
    return [bytes(b for word in w[4 * r:4 * r + 4] for b in word) for r in range(11)]


def _shift_rows(s: list[int]) -> list[int]:
    out = [0] * 16
    for c in range(4):
        for r in range(4):
            out[r + 4 * c] = s[r + 4 * ((c + r) % 4)]
    return out


def _inv_shift_rows(s: list[int]) -> list[int]:
    out = [0] * 16
    for c in range(4):
        for r in range(4):
            out[r + 4 * c] = s[r + 4 * ((c - r) % 4)]
    return out


def _mix_columns(s: list[int]) -> list[int]:
    out = [0] * 16
    for c in range(4):
        a0, a1, a2, a3 = s[4 * c:4 * c + 4]
        out[4 * c + 0] = _MUL[2][a0] ^ _MUL[3][a1] ^ a2 ^ a3
        out[4 * c + 1] = a0 ^ _MUL[2][a1] ^ _MUL[3][a2] ^ a3
        out[4 * c + 2] = a0 ^ a1 ^ _MUL[2][a2] ^ _MUL[3][a3]
        out[4 * c + 3] = _MUL[3][a0] ^ a1 ^ a2 ^ _MUL[2][a3]
    return out


def _inv_mix_columns(s: list[int]) -> list[int]:
    out = [0] * 16
    for c in range(4):
        a0, a1, a2, a3 = s[4 * c:4 * c + 4]
        out[4 * c + 0] = _MUL[14][a0] ^ _MUL[11][a1] ^ _MUL[13][a2] ^ _MUL[9][a3]
        out[4 * c + 1] = _MUL[9][a0] ^ _MUL[14][a1] ^ _MUL[11][a2] ^ _MUL[13][a3]
        out[4 * c + 2] = _MUL[13][a0] ^ _MUL[9][a1] ^ _MUL[14][a2] ^ _MUL[11][a3]
        out[4 * c + 3] = _MUL[11][a0] ^ _MUL[13][a1] ^ _MUL[9][a2] ^ _MUL[14][a3]
    return out


def aes_encrypt_block(block: bytes, keys: list[bytes]) -> bytes:
    s = [a ^ b for a, b in zip(block, keys[0])]
    for rnd in range(1, 10):
        s = [_SBOX[b] for b in s]
        s = _mix_columns(_shift_rows(s))
        s = [a ^ b for a, b in zip(s, keys[rnd])]
    s = [_SBOX[b] for b in s]
    s = _shift_rows(s)
    return bytes(a ^ b for a, b in zip(s, keys[10]))


def aes_decrypt_block(block: bytes, keys: list[bytes]) -> bytes:
    s = [a ^ b for a, b in zip(block, keys[10])]
    for rnd in range(9, 0, -1):
        s = _inv_shift_rows(s)
        s = [_INV_SBOX[b] for b in s]
        s = [a ^ b for a, b in zip(s, keys[rnd])]
        s = _inv_mix_columns(s)
    s = _inv_shift_rows(s)
    s = [_INV_SBOX[b] for b in s]
    return bytes(a ^ b for a, b in zip(s, keys[0]))


def _cbc_encrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    keys = _round_keys(key)
    pad = 16 - len(data) % 16
    data = data + bytes([pad]) * pad
    out, prev = bytearray(), iv
    for i in range(0, len(data), 16):
        prev = aes_encrypt_block(bytes(a ^ b for a, b in zip(data[i:i + 16], prev)), keys)
        out += prev
    return bytes(out)


def _cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    keys = _round_keys(key)
    out, prev = bytearray(), iv
    for i in range(0, len(data), 16):
        blk = data[i:i + 16]
        out += bytes(a ^ b for a, b in zip(aes_decrypt_block(blk, keys), prev))
        prev = blk
    if not out:
        return b""
    pad = out[-1]
    if 1 <= pad <= 16 and out[-pad:] == bytes([pad]) * pad:
        out = out[:-pad]
    return bytes(out)


# ---------- §14 传输层包装 / §4 mcloud-sign ----------


def encrypt_body(plain: str) -> str:
    """明文 JSON → base64(IV ‖ AES-CBC 密文)。"""
    iv = bytes(random.getrandbits(8) for _ in range(16))
    return base64.b64encode(iv + _cbc_encrypt(SHARE_AES_KEY, iv, plain.encode("utf-8"))).decode()


def decrypt_body(b64: str) -> str:
    """base64(IV ‖ 密文) → 明文；解密后若为 gzip（1f 8b）先解压。"""
    raw = base64.b64decode(b64)
    if len(raw) < 32 or len(raw) % 16:
        raise ValueError("不是 AES-CBC 载荷")
    data = _cbc_decrypt(SHARE_AES_KEY, raw[:16], raw[16:])
    if len(data) > 2 and data[0] == 0x1F and data[1] == 0x8B:
        data = gzip.decompress(data)
    return data.decode("utf-8", "replace")


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _encode_uri_component(text: str) -> str:
    """对齐 Kotlin 侧 URLEncoder + 还原 ! ' ( ) * 的写法。"""
    return quote(text, safe="*-._").replace("%2A", "*")


def cal_sign(body_json: str, ts: str, rand: str) -> str:
    """§4.2：body' 单字符 ASCII 升序 → base64 → md5，再与 md5(ts:rand) 拼接后 md5 并大写。"""
    encoded = _encode_uri_component(body_json)
    sorted_chars = "".join(sorted(encoded))
    b64 = base64.b64encode(sorted_chars.encode("utf-8")).decode()
    return _md5(_md5(b64) + _md5(f"{ts}:{rand}")).upper()


def sign_header(body_json: str) -> str:
    """生成 mcloud-sign：`<ts>,<rand>,<sign>`，ts 形如 2026-12-20 00:07:08。"""
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    rand = "".join(random.choice(string.ascii_letters + string.digits) for _ in range(16))
    return f"{ts},{rand},{cal_sign(body_json, ts, rand)}"


# ---------- Cookie 辅助（账号 / authorization 都从 Cookie 里取） ----------


def _cookie() -> str:
    value = cred("c139")
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("cookie", "cookies", "value"):
            if isinstance(value.get(key), str) and value[key]:
                return value[key]
        return "; ".join(f"{k}={v}" for k, v in value.items())
    if isinstance(value, list):
        parts = [v if isinstance(v, str) else f"{v.get('name')}={v.get('value')}" for v in value]
        return "; ".join(p for p in parts if p)
    return ""


def _cookie_field(cookie: str, name: str) -> str:
    for item in cookie.split(";"):
        kv = item.strip()
        if kv.startswith(f"{name}="):
            value = kv.split("=", 1)[1].strip()
            if value:
                return value
    return ""


def extract_authorization(cookie: str) -> str | None:
    return _cookie_field(cookie, "authorization") or None


def extract_account_full(cookie: str) -> str | None:
    """完整手机号：ORCHES-I-ACCOUNT-ENCRYPT(base64) → authorization 里第二段 → Login_UserNumber。"""
    encrypted = _cookie_field(cookie, "ORCHES-I-ACCOUNT-ENCRYPT")
    if encrypted:
        try:
            decoded = base64.b64decode(encrypted).decode("utf-8", "replace")
        except Exception:
            decoded = ""
        if decoded.strip():
            return decoded.strip()
    authorization = extract_authorization(cookie)
    if authorization:
        try:
            parts = base64.b64decode(authorization.replace("Basic", "").strip()).decode().split(":")
        except Exception:
            parts = []
        if len(parts) > 1 and parts[1].strip():
            return parts[1].strip()
    return _cookie_field(cookie, "Login_UserNumber") or None


# ---------- 客户端 ----------


class Client:
    """分享域 POST：加密发送、解密响应。"""

    timeout = 30

    def post(self, url: str, plain: str, *, authorization: str | None = None, sign: bool = False) -> dict:
        headers = dict(SHARE_HEADERS)
        if authorization:
            headers["Authorization"] = authorization
        if sign:
            headers["mcloud-sign"] = sign_header(plain)
        resp = request(
            url,
            method="POST",
            headers=headers,
            data=encrypt_body(plain).encode("utf-8"),
            timeout=self.timeout,
        )
        if not 200 <= resp.status < 300:
            raise FetchError(f"HTTP {resp.status} {url}")
        text = resp.text.strip()
        if not text:
            raise FetchError(f"{url} 返回空响应")
        try:
            return json.loads(decrypt_body(text))
        except Exception:
            # 网关偶尔透传明文
            try:
                return json.loads(text)
            except json.JSONDecodeError as e:
                raise FetchError(f"{url} 返回既不是 AES 载荷也不是 JSON：{text[:120]}") from e


client = Client()


def _check(json_obj: dict, fallback: str) -> None:
    code = str(json_obj.get("resultCode") or "")
    if code and code != "0":
        raise FetchError(json_obj.get("desc") or f"{fallback}（{code}）")
    if json_obj.get("success") is False:
        raise FetchError(json_obj.get("desc") or fallback)


def _link_id(url: str) -> str:
    match = _LINK_ID.search(url or "")
    if match:
        return match.group(1)
    if "caiyun.139.com" in (url or ""):
        raise NotImplementedError(
            "caiyun.139.com 短链未支持：需要先跟随 302 落到 yun.139.com/shareweb/#/w/i/<linkID>，"
            "上游 YunX 也没有实现这条路径，不敢凭猜写"
        )
    raise FetchError(f"识别不出 139 分享号：{url}")


def parse(url: str) -> ShareInfo:
    """解析分享链接：取标题 / 明文提取码，并列出根目录。"""
    link_id = _link_id(url)
    passcode = ""
    match = _PWD_IN_URL.search(url or "")
    if match:
        passcode = match.group(1)

    general = client.post(
        SHARE_GENERAL_URL,
        json.dumps(
            {"getOutLinkGeneralReq": {"linkID": link_id, "isPasswd": 1, "account": ""}},
            separators=(",", ":"),
            ensure_ascii=False,
        ),
    )
    _check(general, "获取分享概要失败")
    title = ""
    rows = (((general.get("data") or {}).get("getOutLinkGeneralResp") or {}).get("outLinkGeneral")) or []
    if rows:
        first = rows[0] or {}
        title = (first.get("lkName") or "").strip()
        # 139 在该接口明文回吐提取码；用户没在链接里写明时用它，避免下载报 9188
        passcode = passcode or (first.get("passwd") or "").strip()

    files = _list_root(link_id, passcode)
    return ShareInfo(
        platform=platform,
        share_id=link_id,
        passcode=passcode,
        title=title,
        files=files,
        raw={"linkID": link_id, "endpoint": SHARE_LIST_URL},
    )


def _list_root(link_id: str, passcode: str) -> list[ShareFile]:
    body = {
        "getOutLinkInfoReq": {
            "account": "",
            "linkID": link_id,
            "passwd": passcode,
            "caSrt": 1,
            "coSrt": 1,
            "srtDr": 0,
            "bNum": 1,
            "pCaID": "root",
            "eNum": 200,
        }
    }
    payload = client.post(SHARE_LIST_URL, json.dumps(body, separators=(",", ":"), ensure_ascii=False))
    _check(payload, "获取文件列表失败")
    data = payload.get("data") or {}
    files: list[ShareFile] = []
    # 139 把子文件夹放在 caLst、文件放在 coLst（coType==2 的 coLst 项也是文件夹）
    for item in data.get("caLst") or []:
        files.append(
            ShareFile(
                fid=str(item.get("caID") or ""),
                name=str(item.get("caName") or ""),
                size=0,
                is_dir=True,
                extra={"modified": item.get("udTime") or item.get("ctTime") or ""},
            )
        )
    for item in data.get("coLst") or []:
        is_dir = bool(item.get("isdir")) or str(item.get("coType") or "1") == "2"
        files.append(
            ShareFile(
                fid=str(item.get("coID") or ""),
                name=str(item.get("coName") or ""),
                size=int(item.get("coSize") or 0),
                is_dir=is_dir,
                extra={"modified": item.get("udTime") or item.get("ctTime") or ""},
            )
        )
    files.sort(key=lambda f: (not f.is_dir, f.name))
    return files


def direct(share: ShareInfo, item: ShareFile) -> DirectLink:
    """分享内单个文件 → OBS 预签名直链（900s）。"""
    if item.is_dir:
        raise ValueError("目录没有直链，先递归到文件")
    cookie = _cookie()
    account = extract_account_full(cookie) or ""
    body = {
        "dlFromOutLinkReqV3": {
            "account": account,
            "linkID": share.share_id,
            "coIDLst": {"item": [item.fid]},
            "commonAccountInfo": {"account": account, "accountType": 1},
        }
    }
    payload = client.post(
        SHARE_LINK_URL,
        json.dumps(body, separators=(",", ":"), ensure_ascii=False),
        authorization=extract_authorization(cookie),
        sign=True,
    )
    _check(payload, "获取下载链接失败")
    data = payload.get("data") or {}
    url = (data.get("redrUrl") or "").strip()
    if not url:
        raise FetchError("dlFromOutLinkV3 没有返回 redrUrl（提取码错、需登录或分享已失效）")
    return DirectLink(url=url, headers={}, size=int(data.get("coSize") or item.size or 0))


# ---------- 自检（不联网） ----------

if __name__ == "__main__":
    import sys

    keys = _round_keys(bytes(range(16)))
    plain = bytes.fromhex("00112233445566778899aabbccddeeff")
    expect = bytes.fromhex("69c4e0d86a7b0430d8cdb78070b4c55a")
    got = aes_encrypt_block(plain, keys)
    ok1 = got == expect
    ok2 = aes_decrypt_block(got, keys) == plain
    ok3 = decrypt_body(encrypt_body('{"a":1,"中文":"值"}')) == '{"a":1,"中文":"值"}'
    print(f"FIPS-197 向量: {'PASS' if ok1 else 'FAIL'} ({got.hex()})")
    print(f"加解密互逆: {'PASS' if ok2 else 'FAIL'}")
    print(f"传输层 base64 往返: {'PASS' if ok3 else 'FAIL'}")
    sys.exit(0 if ok1 and ok2 and ok3 else 1)