"""夸克网盘分享适配器（游客态 + 可选登录态）。

手法来自 tidain/YunX-Desktop 的 `QuarkApi.kt` / `QuarkConstants.kt`（AGPL-3.0，本项目按行为
重写，未复制代码）。端点逐条对照上游常量，三条链路：

| 用途 | 端点 | 鉴权 |
|---|---|---|
| 换分享凭证 | POST https://drive-pc.quark.cn/1/clouddrive/share/sharepage/token?pr=ucpro&fr=pc | 无（游客可打） |
| 列分享目录 | GET https://drive-pc.quark.cn/1/clouddrive/share/sharepage/detail?pr=ucpro&fr=pc | 无 cookie 也可打，但需 Origin/Referer |
| 取下载直链 | POST https://drive-pc.quark.cn/1/clouddrive/file/download?pr=ucpro&fr=pc&sys=win32&ve=3.23.2 | 游客靠响应下发的 `__pugs`；登录态用账号 Cookie |

三个链路的关键参数（照上游抓包，不要改成自己觉得合理的名字）：

- token：body `{"pwd_id": 短码, "passcode": 提取码或 "", "support_visit_limit_private_share": true}`
- detail：query `pwd_id / stoken / pdir_fid / ver=2 / force=0 / _page / _size /
  _fetch_banner=0 / _fetch_share=0 / fetch_relate_conversation=0 / _fetch_total=1 /
  _sort=file_type:asc,file_name:asc`，`stoken` 要 URL 编码
- download：body `{"fids":[fid], "fids_token":[share_fid_token], "pwd_id": 短码,
  "stoken": stoken, "speedup_session": "", "token": ""}` —— `token` 是「社交转存令牌」，
  游客取不到，官方前端同样是 catch 之后传空串

游客态要点（`QuarkApi.getGuestShareDownloadLink` 注释）：取链响应 `Set-Cookie` 下发的 `__pugs`
就是下载直链必须回的 Cookie，缺了 CDN 直接 412；它与该次直链同响应绑定，优先用本次响应的值。
取链请求本身不带 Referer/Origin（只有 UA + Content-Type），下载请求才需要
`Referer: https://pan.quark.cn/`。直链 host 一律原样使用（`QuarkCdn.kt`：改写/预探测会 412）。

已知缺口 / 没把握（写代码时刻意没猜的地方）
1. **全链路未实测**（没有夸克账号，也没做任何网络实测）：`verified = False`。
2. **游客列目录**：上游 `listFiles` 一律带账号 Cookie 调用 detail；「无 Cookie 打 detail 是否放行」
   上游没有明确结论，本文件按「游客可打」实现，未验证。
3. **游客取链约 50MB 上限**：上游注释实测「仅约 50MB 以内小文件可用」，超出报 `23018`。
   UC 那边明确写了「大文件也放行」，两边不一样，不要照抄。
4. **缺 `__pugs` 时直接报错**：上游是硬着头皮用空 Cookie 发下载（然后 CDN 412）。这里改成抛
   FetchError 并说明原因，避免把「必失败的直链」当成功返回。
5. **登录态取链用的是「免转存」变体**（`getShareDownloadLinkWithoutSave`，与游客同一个 body）。
   上游对个别分享类型会回退到「先转存再取链」，那需要建目录/转存/轮询/删除，属写操作，
   按 `base.py` 约定不做，故这里没有回退路径。
6. **提取码形态 `链接-提取码`**：上游 `ShareLinkParser.kt` 只对 115 定义了这种口令形态，
   夸克/UC 只认 `?pwd=` 与文案「提取码：xxxx」。按派活要求做了宽容解析（见 `_share_and_pwd`），
   官方链接不带该形态，未实测。
7. `first_fid` 只记进 `raw`：上游列根目录统一用 `pdir_fid=0`，没有启用 first_fid。
"""

from __future__ import annotations

import json
import re
from urllib.parse import quote

from ..core import FetchError, request
from .base import DirectLink, ShareFile, ShareInfo, cred

platform = "quark"
patterns = (
    r"pan\.quark\.cn/s/[A-Za-z0-9]+",
)
verified = False

# ---------- 端点与常量（与 QuarkConstants.kt 一一对应） ----------

API_BASE = "https://drive-pc.quark.cn"
TOKEN_URL = f"{API_BASE}/1/clouddrive/share/sharepage/token?pr=ucpro&fr=pc"
DETAIL_URL = f"{API_BASE}/1/clouddrive/share/sharepage/detail?pr=ucpro&fr=pc"
DOWNLOAD_URL = f"{API_BASE}/1/clouddrive/file/download?pr=ucpro&fr=pc&sys=win32&ve=3.23.2"

WEB_ORIGIN = "https://pan.quark.cn"
DOWNLOAD_REFERER = "https://pan.quark.cn/"

# 业务 API 强制 UA（QuarkConstants.API_USER_AGENT）：取链/列目录都用它，浏览器 UA 会被风控
API_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "quark-cloud-drive/2.5.20 Chrome/100.0.4896.160 Electron/18.3.5.12-a038f7b798 "
    "Safari/537.36 Channel/pckk_other_ch"
)

ROOT_FID = "0"  # QuarkConstants.DEFAULT_PDIR_FID
PAGE_SIZE = 100
MAX_PAGES = 200
TRACKED_COOKIES = ("__puus", "__pus")

_SHARE_ID = re.compile(r"pan\.quark\.cn/s/([A-Za-z0-9]+)(?:-([A-Za-z0-9]{4,8}))?", re.I)
_PWD_IN_URL = re.compile(r"[?&](?:pwd|password|passcode)=([A-Za-z0-9]{4,8})", re.I)
_PWD_IN_TEXT = re.compile(r"(?:提取码|访问码|密码)[：:]\s*([A-Za-z0-9]{4,8})")
_SET_COOKIE_PUGS = re.compile(r"__pugs=([^;,\s]+)")


def _cookie() -> str:
    """creds.json 的 quark 值：字符串形式的 Cookie，或 {"cookie": "..."}。空 = 游客态。"""
    value = cred("quark")
    if isinstance(value, dict):
        value = value.get("cookie", "")
    return value.strip() if isinstance(value, str) else ""


def _merged_cookie(cookie: str, resp) -> str:
    """把响应 Set-Cookie 里的最新 __puus/__pus 合并回 Cookie 串（QuarkCookieUtil.mergeFromSetCookies）。

    直链签名绑定取链时刻的 __puus，所以下载必须用合并后的这份，不能用入参那份。
    """
    merged = cookie
    for name, value in resp.headers.items():
        if name.lower() != "set-cookie":
            continue
        for piece in str(value).split(","):
            kv = piece.split(";")[0].strip()
            if "=" not in kv:
                continue
            key, _, val = kv.partition("=")
            if key.strip() in TRACKED_COOKIES and val:
                merged = _set_or_replace(merged, key.strip(), val)
    return merged


def _set_or_replace(cookie: str, name: str, value: str) -> str:
    parts = [p.strip() for p in cookie.split(";") if p.strip()]
    for i, part in enumerate(parts):
        if part.startswith(f"{name}="):
            parts[i] = f"{name}={value}"
            break
    else:
        parts.append(f"{name}={value}")
    return "; ".join(parts)


def _pugs(resp) -> str:
    """取响应 Set-Cookie 里的游客态 `__pugs=...`；没有返回空串。"""
    for name, value in resp.headers.items():
        if name.lower() != "set-cookie":
            continue
        match = _SET_COOKIE_PUGS.search(str(value))
        if match:
            return f"__pugs={match.group(1)}"
    return ""


def _json(resp, url: str) -> dict:
    try:
        payload = json.loads(resp.text or "{}")
    except json.JSONDecodeError as e:
        # 非 JSON 多半是 HTML 风控页；带 HTTP 状态码才能分清 401/403 与分享失效
        raise FetchError(f"{url} 返回的不是 JSON（HTTP {resp.status}，可能是风控页）") from e
    if not isinstance(payload, dict):
        raise FetchError(f"{url} 返回结构不是对象")
    return payload


def _status(payload: dict) -> int:
    try:
        return int(payload.get("status") or 0)
    except (TypeError, ValueError):
        return 0


def _check_data(payload: dict, fallback: str) -> dict:
    """token / detail 的判定：status != 200 即失败（上游 parseData）。"""
    if _status(payload) != 200:
        raise FetchError(payload.get("message") or fallback)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise FetchError(f"{fallback}：响应缺少 data")
    return data


def _check_download(payload: dict, guest: bool) -> list:
    """download 的判定：status != 200 且 code != 0 才算失败（上游两条取链路径同此）。"""
    code = payload.get("code")
    try:
        code_int = int(code or 0)
    except (TypeError, ValueError):
        code_int = 0
    if _status(payload) != 200 and code_int != 0:
        raise FetchError(_message(code_int, payload.get("message") or "获取下载链接失败", guest))
    data = payload.get("data")
    if not isinstance(data, list) or not data:
        raise FetchError("获取下载链接失败：响应缺少 data")
    return data


def _message(code: int, message: str, guest: bool) -> str:
    """错误码 → 中文（QuarkApi.guestErrorMessage / noSaveErrorMessage）。"""
    if code == 31001:
        return "夸克登录态已失效（或该分享要求登录），请重新登录后再试"
    if code == 23018:
        return "该文件超出游客可获取的大小上限（夸克实测约 50MB），需登录夸克网盘" if guest else \
            "服务端按游客限制拒绝了该文件（夸克约 50MB 上限）"
    return message or "获取下载链接失败"


def _share_and_pwd(text: str) -> tuple[str, str]:
    """从链接或整段分享文案里取 share_id 与提取码。

    顺序对齐 ShareLinkParser.kt：URL 里的 `?pwd=` 优先，其次是文案「提取码：xxxx」；
    另外宽容支持 `链接-提取码` 口令形态（上游只对 115 定义，见文件头第 6 条）。
    """
    match = _SHARE_ID.search(text or "")
    if not match:
        raise FetchError(f"识别不出夸克分享链接：{text}")
    share_id = match.group(1)
    pwd = _PWD_IN_URL.search(text or "") or _PWD_IN_TEXT.search(text or "")
    if pwd:
        return share_id, pwd.group(1)
    return share_id, match.group(2) or ""


def _files(items: list) -> list[ShareFile]:
    """detail 列表项 → ShareFile。字段以抓包为准：file_name / size / dir / share_fid_token。"""
    out: list[ShareFile] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        try:
            size = int(item.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        out.append(
            ShareFile(
                fid=str(item.get("fid") or ""),
                name=str(item.get("file_name") or ""),
                size=size,
                is_dir=bool(item.get("dir")),
                extra={
                    "fid_token": str(item.get("share_fid_token") or ""),
                    "pdir_fid": str(item.get("pdir_fid") or ""),
                    "updated_at": str(item.get("updated_at") or ""),
                },
            )
        )
    return out


# ---------- 客户端 ----------


class Client:
    """夸克分享适配器（未实测，`verified = False`）。

    游客态 `__pugs` 在进程内复用（上游 `guestPugs`）：同批次后续文件不必每次重新等下发。
    """

    platform = platform
    patterns = patterns
    verified = False
    timeout = 30

    def __init__(self) -> None:
        self._pugs = ""

    # ----- 解析 -----

    def parse(self, url: str, pwd: str | None = None) -> ShareInfo:
        """识别链接 → 换分享凭证（stoken）→ 列根目录。"""
        share_id, parsed_pwd = _share_and_pwd(url)
        passcode = (pwd or "").strip() or parsed_pwd
        cookie = _cookie()
        token = self._token(share_id, passcode, cookie)
        stoken = str(token.get("stoken") or "")
        if not stoken:
            raise FetchError("夸克分享凭证里没有 stoken（响应结构变了？）")
        share = ShareInfo(
            platform=platform,
            share_id=share_id,
            passcode=passcode,
            title=str(token.get("title") or ""),
            raw={
                "stoken": stoken,
                "first_fid": str(token.get("first_fid") or ""),
                "guest": not cookie,
            },
        )
        share.files = self._list_all(share, ROOT_FID, cookie)
        return share

    def list_dir(self, share: ShareInfo, item: ShareFile) -> list[ShareFile]:
        """展开子目录；根目录用 `pdir_fid=0`。"""
        if not item.is_dir:
            return []
        if not item.fid:
            raise FetchError(f"目录项 {item.name} 没有 fid，无法展开")
        return self._list_all(share, item.fid, _cookie())

    # ----- 取直链 -----

    def direct(self, share: ShareInfo, item: ShareFile) -> DirectLink:
        """按分享凭证取直链：游客态用 `__pugs`，登录态用账号 Cookie（免转存路径）。"""
        if item.is_dir:
            raise FetchError(f"{item.name} 是目录，不能取直链")
        stoken = str(share.raw.get("stoken") or "")
        if not stoken:
            raise FetchError("ShareInfo.raw 里没有 stoken，请先用 parse() 解析")
        fid_token = str(item.extra.get("fid_token") or "")
        if not fid_token:
            raise FetchError(f"{item.name} 没有 share_fid_token，无法取直链（请重新 parse）")

        body = json.dumps(
            {
                "fids": [item.fid],
                "fids_token": [fid_token],
                "pwd_id": share.share_id,
                "stoken": stoken,
                "speedup_session": "",
                "token": "",
            },
            separators=(",", ":"),
        )
        cookie = _cookie()
        guest = not cookie
        headers = {
            "User-Agent": API_UA,
            "Content-Type": "application/json",
        }
        if guest:
            if self._pugs:  # 同一进程里上一次下发过就带上（上游 postJsonGuest 同此）
                headers["Cookie"] = self._pugs
        else:
            headers["Cookie"] = cookie
        resp = request(DOWNLOAD_URL, method="POST", headers=headers, data=body.encode("utf-8"), timeout=self.timeout)
        payload = _json(resp, DOWNLOAD_URL)
        first = _check_download(payload, guest)[0]
        if not isinstance(first, dict):
            raise FetchError("获取下载链接失败：data[0] 不是对象")
        url = str(first.get("download_url") or "")
        if not url:
            raise FetchError("获取下载链接失败：download_url 为空")

        if guest:
            pugs = _pugs(resp) or self._pugs
            if not pugs:
                # 上游是拿空 Cookie 硬发，结果 CDN 412；这里提前说清楚
                raise FetchError("取链响应没有下发游客态 __pugs，下载直链会被 CDN 拒（412）")
            self._pugs = pugs
            dl_headers = {"Cookie": pugs, "User-Agent": API_UA, "Referer": DOWNLOAD_REFERER}
        else:
            dl_headers = {
                "Cookie": _merged_cookie(cookie, resp),
                "User-Agent": API_UA,
                "Referer": DOWNLOAD_REFERER,
            }
        try:
            size = int(first.get("size") or item.size or 0)
        except (TypeError, ValueError):
            size = item.size
        return DirectLink(url=url, headers=dl_headers, size=size)

    # ----- 内部 -----

    def _token(self, share_id: str, passcode: str, cookie: str) -> dict:
        body = json.dumps(
            {
                "pwd_id": share_id,
                "passcode": passcode,
                "support_visit_limit_private_share": True,
            },
            separators=(",", ":"),
        )
        headers = {"User-Agent": API_UA, "Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        resp = request(TOKEN_URL, method="POST", headers=headers, data=body.encode("utf-8"), timeout=self.timeout)
        return _check_data(_json(resp, TOKEN_URL), "获取分享凭证失败")

    def _list_all(self, share: ShareInfo, dir_fid: str, cookie: str) -> list[ShareFile]:
        """翻页取全量：按 fid 去重，整页没有新条目即到尽头（服务端会截断单页，不靠「满页」判断）。"""
        seen: dict[str, ShareFile] = {}
        for page in range(1, MAX_PAGES + 1):
            batch = self._list_once(share, dir_fid, cookie, page)
            if not batch:
                break
            before = len(seen)
            for item in batch:
                key = item.fid or f"{item.extra.get('pdir_fid')}/{item.name}"
                seen.setdefault(key, item)
            if len(seen) == before:
                break
        return list(seen.values())

    def _list_once(self, share: ShareInfo, dir_fid: str, cookie: str, page: int) -> list[ShareFile]:
        stoken = str(share.raw.get("stoken") or "")
        url = (
            f"{DETAIL_URL}"
            f"&pwd_id={share.share_id}"
            f"&stoken={quote(stoken, safe='')}"
            f"&pdir_fid={dir_fid}"
            f"&ver=2&force=0&_page={page}&_size={PAGE_SIZE}"
            f"&_fetch_banner=0&_fetch_share=0&fetch_relate_conversation=0&_fetch_total=1"
            f"&_sort=file_type:asc,file_name:asc"
        )
        headers = {"User-Agent": API_UA, "Origin": WEB_ORIGIN, "Referer": DOWNLOAD_REFERER}
        if cookie:
            headers["Cookie"] = cookie
        resp = request(url, headers=headers, timeout=self.timeout)
        data = _check_data(_json(resp, DETAIL_URL), "获取文件列表失败")
        items = data.get("list")
        return _files(items if isinstance(items, list) else [])


client = Client()