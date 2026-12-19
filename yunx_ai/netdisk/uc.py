"""UC 网盘分享适配器（游客态 + 可选登录态）。

手法来自 tidain/YunX-Desktop 的 `UCApi.kt` / `UCConstants.kt` / `UCResolveRepository.kt`
（AGPL-3.0，本项目按行为重写，未复制代码）。UC 与夸克 API 结构同源，差异在域名、`pr` 参数与 UA：

| 用途 | 端点 | 鉴权 |
|---|---|---|
| 换分享凭证 | POST https://pc-api.uc.cn/1/clouddrive/share/sharepage/token?pr=UCBrowser&fr=pc | 无（游客可打） |
| 列分享目录 | GET https://pc-api.uc.cn/1/clouddrive/transfer_share/detail?entry=ft&fr=pc&pr=UCBrowser | 无 cookie 也可打；必须带 stoken |
| 取下载直链 | POST https://pc-api.uc.cn/1/clouddrive/file/download?entry=ft&fr=pc&pr=UCBrowser | 游客靠响应下发的 `__pugs`；登录态用账号 Cookie |

关键参数（照上游抓包）：

- token：body `{"pwd_id": 短码, "passcode": 提取码或 "", "share_for_transfer": true}`
- 列目录：query `pwd_id / pdir_fid / fetch_file_list=1 / passcode=（恒空）/ _page / _size /
  _fetch_total=1 / _fetch_task=1 / _fetch_share=1 / _sort=（恒空）/ stoken`，`stoken` 要 URL 编码
- download：body `{"fids":[fid], "pwd_id": 短码, "stoken": stoken, "fids_token":[share_fid_token]}`

为什么列目录用 `transfer_share/detail` 而不是 `sharepage/v2/detail`：上游 `UCResolveRepository`
注释写明——`transfer_share/detail` 返回的 `share_fid_token` 与 stoken 绑定，download 才能过 token
校验；`sharepage/v2/detail`（UC 的 SHARE_DETAIL_URL）上游只给「转存」流程用，本文件不实现转存。

游客态要点：取链响应 `Set-Cookie` 下发的 `__pugs` 必须回带给 CDN（缺了 403
`RequestDeniedByCallback`）；取链请求本身不带 Referer/Origin，但**下载**必须带
`Referer: https://drive.uc.cn/` + `Origin: https://drive.uc.cn`（OSS 直链按 Referer 档位限速，
缺它被限到 ~100KB/s）；游客链路还要换 `uc-cloud-drive` 客户端 UA 配 `Sec-Ch-Ua`（风控比登录态严）。

已知缺口 / 没把握（写代码时刻意没猜的地方）
1. **全链路未实测**（没有 UC 账号，也没做任何网络实测）：`verified = False`。
2. **游客列目录未验证**：上游 `listFiles` 一律带账号 Cookie；`transfer_share/detail` 无 Cookie 是否放行
   上游无明确结论。若游客列目录被拒，这里的表现是服务端 message 原样抛出（不静默）。
3. **`passcode` 在列目录里恒传空**：上游就是这么写的（提取码在换 stoken 时已校验，stoken 里带着）。
   若某类分享要求列目录也带码，上游同样会失败，属未覆盖场景。
4. **缺 `__pugs` 时直接报错**：上游是硬着头皮用空 Cookie 发下载（然后 CDN 403）。这里改成抛
   FetchError 并说明原因，避免把「必失败的直链」当成功返回。
5. **视频原画未接**：上游对分享视频优先走 `share/sharepage/video_preview`（GET，取
   `data.play_info.url` 原画直链，绕过「非会员视频被换成宣传片」）。参数已知但依赖登录态，
   且原画直链的下载请求头上游未在本文件对应位置区分，故未实现；本文件只取普通 download 直链。
   后果：分享里的非会员视频可能拿到宣传片而不是正片。
6. **提取码形态 `链接-提取码`**：上游 `ShareLinkParser.kt` 只对 115 定义该口令形态，UC 只认
   `?pwd=` 与文案「提取码：xxxx」。按派活要求做了宽容解析（见 `_share_and_pwd`），未实测。
7. **`__puus` 刷新**：上游约 90 分钟主动刷新一次；本工具是一次性 CLI，只在取链响应里被动合并。
   长时间批量下同一个分享可能中途失效，那时重新 parse 即可。
"""

from __future__ import annotations

import json
import re
from urllib.parse import quote

from ..core import FetchError, request
from .base import DirectLink, ShareFile, ShareInfo, cred

platform = "uc"
patterns = (
    r"drive\.uc\.cn/s/[A-Za-z0-9]+",
)
verified = False

# ---------- 端点与常量（与 UCConstants.kt 一一对应） ----------

API_BASE = "https://pc-api.uc.cn"
TOKEN_URL = f"{API_BASE}/1/clouddrive/share/sharepage/token?pr=UCBrowser&fr=pc"
TRANSFER_DETAIL_URL = f"{API_BASE}/1/clouddrive/transfer_share/detail?entry=ft&fr=pc&pr=UCBrowser"
DOWNLOAD_URL = f"{API_BASE}/1/clouddrive/file/download?entry=ft&fr=pc&pr=UCBrowser"

WEB_ORIGIN = "https://drive.uc.cn"
DOWNLOAD_REFERER = "https://drive.uc.cn/"
LIST_ORIGIN = "https://fast.uc.cn"  # 列目录抓包里的 Origin/Referer，与下载域名不同
LIST_REFERER = "https://fast.uc.cn/"

# 登录态 UA（UCConstants.USER_AGENT）
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)
# 游客链路专用 UA + Sec-Ch-Ua（UCConstants.GUEST_UA / GUEST_SEC_CH_UA）
GUEST_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "uc-cloud-drive/2.5.20 Chrome/100.0.4896.160 Electron/18.3.5.4-b478491100 "
    "Safari/537.36 Channel/pckk_other_ch"
)
GUEST_SEC_CH_UA = '"Not=A?Brand";v="99", "Chromium";v="100", "Google Chrome";v="100"'

ROOT_FID = "0"  # UCConstants.DEFAULT_PDIR_FID
PAGE_SIZE = 50  # 上游 getTransferShareFiles 默认 50
MAX_PAGES = 200
TRACKED_COOKIES = ("__puus", "__pus")

_SHARE_ID = re.compile(r"drive\.uc\.cn/s/([A-Za-z0-9]+)(?:-([A-Za-z0-9]{4,8}))?", re.I)
_PWD_IN_URL = re.compile(r"[?&](?:pwd|password|passcode)=([A-Za-z0-9]{4,8})", re.I)
_PWD_IN_TEXT = re.compile(r"(?:提取码|访问码|密码)[：:]\s*([A-Za-z0-9]{4,8})")
_SET_COOKIE_PUGS = re.compile(r"__pugs=([^;,\s]+)")


def _cookie() -> str:
    """creds.json 的 uc 值：字符串形式的 Cookie，或 {"cookie": "..."}。空 = 游客态。"""
    value = cred("uc")
    if isinstance(value, dict):
        value = value.get("cookie", "")
    return value.strip() if isinstance(value, str) else ""


def _merged_cookie(cookie: str, resp) -> str:
    """把响应 Set-Cookie 里的最新 __puus/__pus 合并回 Cookie 串（UCCookieUtil.mergeFromSetCookies）。"""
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
        raise FetchError(f"{url} 返回的不是 JSON（HTTP {resp.status}，可能是风控页）") from e
    if not isinstance(payload, dict):
        raise FetchError(f"{url} 返回结构不是对象")
    return payload


def _status(payload: dict) -> int:
    try:
        return int(payload.get("status") or 0)
    except (TypeError, ValueError):
        return 0


def _code(payload: dict) -> int:
    try:
        return int(payload.get("code") or 0)
    except (TypeError, ValueError):
        return 0


def _check_data(payload: dict, fallback: str) -> dict:
    """token / 列表的判定：status != 200 即失败（上游 parseData）。"""
    if _status(payload) != 200:
        raise FetchError(payload.get("message") or fallback)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise FetchError(f"{fallback}：响应缺少 data")
    return data


def _check_download(payload: dict) -> list:
    """download 的判定：status != 200 且 code != 0 才算失败（上游两条取链路径同此）。"""
    if _status(payload) != 200 and _code(payload) != 0:
        raise FetchError(_message(_code(payload), payload.get("message") or "获取下载链接失败"))
    data = payload.get("data")
    if not isinstance(data, list) or not data:
        raise FetchError("获取下载链接失败：响应缺少 data")
    return data


def _message(code: int, message: str) -> str:
    """错误码 → 中文（UCApi.guestErrorMessage）。"""
    if code == 31001:
        return "该分享需要登录 UC 网盘后才能下载"
    if code == 23018:
        return "该文件超出游客可获取的大小上限，需登录 UC 网盘再下载"
    if code == 14001:
        return "分享已失效或提取码有误，请重新解析"
    if code == 41020:
        return "文件令牌已过期，请重新解析分享"
    return message or "获取下载链接失败"


def _share_and_pwd(text: str) -> tuple[str, str]:
    """从链接或整段分享文案里取 share_id 与提取码；顺序对齐 ShareLinkParser.kt。"""
    match = _SHARE_ID.search(text or "")
    if not match:
        raise FetchError(f"识别不出 UC 网盘分享链接：{text}")
    share_id = match.group(1)
    pwd = _PWD_IN_URL.search(text or "") or _PWD_IN_TEXT.search(text or "")
    if pwd:
        return share_id, pwd.group(1)
    return share_id, match.group(2) or ""


def _files(data: dict) -> list[ShareFile]:
    """列表项 → ShareFile；兼容 `data.list` 与 `data.detail_info.list` 两种结构。"""
    items = data.get("list")
    if not isinstance(items, list):
        detail = data.get("detail_info")
        items = detail.get("list") if isinstance(detail, dict) else None
    out: list[ShareFile] = []
    for item in items if isinstance(items, list) else []:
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
    """UC 分享适配器（未实测，`verified = False`）。"""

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
            raise FetchError("UC 分享凭证里没有 stoken（响应结构变了？）")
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
        """按分享凭证取直链（UC 官方流程不用先转存）：游客态用 `__pugs`，登录态用账号 Cookie。"""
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
                "pwd_id": share.share_id,
                "stoken": stoken,
                "fids_token": [fid_token],
            },
            separators=(",", ":"),
        )
        cookie = _cookie()
        guest = not cookie
        headers = {"Content-Type": "application/json"}
        if guest:
            headers["User-Agent"] = GUEST_UA
            headers["Sec-Ch-Ua"] = GUEST_SEC_CH_UA
            if self._pugs:  # 同一进程里上一次下发过就带上（上游 postJsonGuest 同此）
                headers["Cookie"] = self._pugs
        else:
            headers["User-Agent"] = UA
            headers["Cookie"] = cookie
        resp = request(DOWNLOAD_URL, method="POST", headers=headers, data=body.encode("utf-8"), timeout=self.timeout)
        first = _check_download(_json(resp, DOWNLOAD_URL))[0]
        if not isinstance(first, dict):
            raise FetchError("获取下载链接失败：data[0] 不是对象")
        url = str(first.get("download_url") or "")
        if not url:
            raise FetchError("获取下载链接失败：download_url 为空")

        if guest:
            pugs = _pugs(resp) or self._pugs
            if not pugs:
                raise FetchError("取链响应没有下发游客态 __pugs，下载直链会被 CDN 拒（403）")
            self._pugs = pugs
            dl_headers = {
                "Cookie": pugs,
                "User-Agent": GUEST_UA,
                "Sec-Ch-Ua": GUEST_SEC_CH_UA,
                "Referer": DOWNLOAD_REFERER,
                "Origin": WEB_ORIGIN,
            }
        else:
            dl_headers = {
                "Cookie": _merged_cookie(cookie, resp),
                "User-Agent": UA,
                "Referer": DOWNLOAD_REFERER,
                "Origin": WEB_ORIGIN,
            }
        try:
            size = int(first.get("size") or item.size or 0)
        except (TypeError, ValueError):
            size = item.size
        return DirectLink(url=url, headers=dl_headers, size=size)

    # ----- 内部 -----

    def _token(self, share_id: str, passcode: str, cookie: str) -> dict:
        body = json.dumps(
            {"pwd_id": share_id, "passcode": passcode, "share_for_transfer": True},
            separators=(",", ":"),
        )
        headers = {"User-Agent": UA, "Content-Type": "application/json"}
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
        # 上游 getTransferShareFiles 的 query 顺序与空值占位：passcode= 与 _sort= 一律留空
        url = (
            f"{TRANSFER_DETAIL_URL}"
            f"&pwd_id={share.share_id}"
            f"&pdir_fid={dir_fid}"
            f"&fetch_file_list=1"
            f"&passcode="
            f"&_page={page}&_size={PAGE_SIZE}"
            f"&_fetch_total=1&_fetch_task=1&_fetch_share=1"
            f"&_sort="
            f"&stoken={quote(stoken, safe='')}"
        )
        headers = {"User-Agent": UA, "Origin": LIST_ORIGIN, "Referer": LIST_REFERER}
        if cookie:
            headers["Cookie"] = cookie
        resp = request(url, headers=headers, timeout=self.timeout)
        return _files(_check_data(_json(resp, TRANSFER_DETAIL_URL), "获取文件列表失败"))


client = Client()