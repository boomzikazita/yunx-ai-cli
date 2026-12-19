"""迅雷网盘（pan.xunlei.com）分享解析适配器。

手法来自 tidain/YunX-Desktop 的 XunleiApi / XunleiConstants / XunleiKouling /
XunleiResolveRepository（AGPL-3.0）；本文件按行为用标准库重写，未复制代码。

已确认的 endpoint（全部取自上述源码常量表与调用点，未编造）：
  GET  https://api-pan.xunlei.com/drive/v1/share
       分享顶层列表：share_id / pass_code / limit / page_token / thumbnail_size
  GET  https://api-pan.xunlei.com/drive/v1/share/detail
       分享子目录列表：share_id / parent_id / pass_code_token / limit / page_token / thumbnail_size
  GET  https://api-pan.xunlei.com/drive/v1/files
       个人网盘列表：parent_id / page_token / limit=100 / with_audit=true / filters
  POST https://api-pan.xunlei.com/drive/v1/files
       建目录：{"kind":"drive#folder","name":...,"parent_id":...,"space":""}
  POST https://api-pan.xunlei.com/drive/v1/share/restore
       转存：share_id / pass_code_token / parent_id / ancestor_ids / file_ids / specify_parent_id
  GET  https://api-pan.xunlei.com/drive/v1/files/{fid}
       文件详情（links["application/octet-stream"].url 即直链，兜底 web_content_link）
  GET  https://api-shoulei-ssl.xunlei.com/xlppc.searcher.api/jump
       中文口令跳转（ext.kouling_type == "share_page" 时 location 里带 pwd）

三条与上游一致的硬规则：
  1) 列目录不需要登录：请求必须**不带** Authorization 头；带失效 Bearer 反而被判
     unauthenticated（XunleiApi.panRequest 注释）。但**仍需 X-Captcha-Token**，见下面实测。
  2) 取直链必须登录：分享域 fid 不能直接换直链，要先转存到自己网盘的「YunX临时转存」目录，
     再对转存后的新 fid 查 /drive/v1/files/{fid}（XunleiResolveRepository.getShareDownloadLink）。
  3) share_status 非空时 files 为空数组但 HTTP 200：PASS_CODE_EMPTY / PASS_CODE_ERROR /
     PASS_CODE_NEED 必须当错误报，不能当「此目录为空」。

本机实测（2026-12-20，只读探测，没发任何登录请求）：
  - 匿名 GET /drive/v1/share 直接被打回：HTTP 400
    {"error":"captcha_invalid","error_details":[{"detail":"captcha_token is empty"}]}。
    也就是说上游注释里的「游客可列目录」在本机不成立——**列目录同样要 X-Captcha-Token**。
    带一个假的 X-Captcha-Token 后 detail 变成 "no client info found"：服务端认这个头，但 token
    还绑着客户端信息（具体头名未确认）。所以本适配器把 captcha_token 当必备项，缺了在发请求前
    明确抛 NotImplementedError，见 _captcha_token()。
  - 直链下载必须用官方 App UA（XunleiConstants.APP_UA）：ResolveViewModel 1905-1917 注释写明
    「迅雷直链 URL 自带签名，无需 Cookie」「浏览器 UA 会触发 CDN 降级（200 整文件）」。

不确定 / 未做的事（都留了口，不许糊过去）：
  - 登录换 token 全流程（xluser.core.login/v3/login、/v1/auth/signin/token、/v1/auth/token
    刷新）未实现：本适配器不发起任何登录请求。
  - captcha 换发（网页通道 9 盐签名打 POST https://xluser-ssl.xunlei.com/v1/shield/captcha/init，
    client_id Xqp0kJBXWhwaTpB6，token 约 300s 有效；App 通道另算 captcha_sign）未实现：
    只能吃外部导入的 captcha_token，缺了就 NotImplementedError，服务端回 captcha_invalid 也抛它。
  - 迅雷 pan 接口是否接受 Cookie 认证：源码里没有任何 Cookie 用法，只认 Authorization: Bearer；
    只给 cookie 时会明确报错要 access_token。
  - "no client info found" 到底缺哪个客户端头：未确认；因此除 UA 外不臆造其他直链头。
  - 转存后的临时文件不自动清理（少一次写操作）；要清理的话上游用的是
    POST /drive/v1/files:batchDelete（body: ids + space=""）。
  - 超大文件转存会占目标账号空间；上游转存前会查 GET /drive/v1/about 配额，这里没做。
"""

from __future__ import annotations

import json
import re
import urllib.parse
import uuid

from ..core import UA_CHROME, FetchError, request
from .base import DirectLink, ShareFile, ShareInfo, cred

PAN_BASE = "https://api-pan.xunlei.com"
FILES_URL = f"{PAN_BASE}/drive/v1/files"
SHARE_URL = f"{PAN_BASE}/drive/v1/share"
SHARE_DETAIL_URL = f"{PAN_BASE}/drive/v1/share/detail"
RESTORE_URL = f"{PAN_BASE}/drive/v1/share/restore"

JUMP_URL = "https://api-shoulei-ssl.xunlei.com/xlppc.searcher.api/jump"
JUMP_ORIGIN = "https://sl-m-ssl.xunlei.com"
JUMP_REFERER = "https://sl-m-ssl.xunlei.com/"
JUMP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/108.0.5359.215 Safari/537.36 TBC/1.3.3.999 Thunder/12.4.4.3740"
)
# 渠道参数（前端固定值，抓包所得）
JUMP_TN = "15007414_5_dg"
JUMP_SRC = "lm"
JUMP_LS = "sm3016480"
JUMP_LM_EXTEND = "ctype:31"

CLIENT_VERSION = "8.31.0.9726"
# 迅雷直链必须用官方 App UA：浏览器 UA 会触发 CDN 降级（ResolveViewModel 1905-1917）
APP_UA = (
    "ANDROID-com.xunlei.downloadprovider/8.31.0.9726 netWorkType/5G appid/40 "
    "deviceName/Xiaomi_M2004j7ac deviceModel/M2004J7AC OSVersion/12 protocolVersion/301 "
    "platformVersion/10 sdkVersion/512000 Oauth2Client/0.9 "
    "(Linux 4_14_186-perf-gddfs8vbb238b) (JAVA 0)"
)
# 网页通道 OAuth client_id：localStorage 键名是 credentials_<id> / captcha_<id>
CAPTCHA_CLIENT_ID = "Xqp0kJBXWhwaTpB6"
PAGE_LIMIT = 100
MAX_PAGES = 100  # 100 页 × 100 条 = 1 万项封顶，防服务端异常时无限翻页
THUMBNAIL = "SIZE_SMALL"
TEMP_DIR_NAME = "YunX临时转存"
FILES_FILTERS = json.dumps({"trashed": {"eq": False}}, separators=(",", ":"))
FILE_DETAIL_WITH = ("hdr10", "subtitle_files", "task", "public_share_tag")

SHARE_ID_RE = re.compile(r"pan\.xunlei\.com/s/([A-Za-z0-9_-]+)", re.IGNORECASE)
PWD_IN_URL_RE = re.compile(r"[?&]pwd=([A-Za-z0-9]+)")
PWD_IN_TEXT_RE = re.compile(r"(?:提取码|访问码|密码)[：:]\s*([A-Za-z0-9]{4,8})")

# 口令判定（移植自 XunleiKouling）
KOULING_MAX_LENGTH = 64
KOULING_DECORATIONS = "「」『』【】《》〈〉“”‘’\"'`()（）[]{}<>.,，。;；:：!！?？、|"

_GUEST_DEVICE_ID = ""


class XunleiLoginRequired(RuntimeError):
    """需要登录态（access_token）才能继续。"""


def normalize_kouling(text: str) -> str:
    """去掉两侧空白与装饰符号，得到干净的口令文本。"""
    return (text or "").strip().strip(KOULING_DECORATIONS).strip()


def looks_like_kouling(text: str) -> bool:
    """非空、不超过 64 字、只含汉字/字母/数字、且至少有一个汉字。

    调用方必须先确认它不是分享链接——带空格或标点的多半是整段分享文案，
    纯英文/纯数字也不是中文口令，这类都不该去打跳转接口。
    """
    t = normalize_kouling(text)
    if not t or len(t) > KOULING_MAX_LENGTH:
        return False
    if not t.isalnum():
        return False
    return any("\u4e00" <= ch <= "\u9fff" for ch in t)


def build_jump_url(keyword: str) -> str:
    """拼口令跳转 URL（wd 必须 URL 编码）。"""
    wd = urllib.parse.quote(keyword, safe="")
    return (
        f"{JUMP_URL}?noredirect=1&t=20&wd={wd}&tn={JUMP_TN}"
        f"&src={JUMP_SRC}&ls={JUMP_LS}&lm_extend={JUMP_LM_EXTEND}"
    )


def share_url_from_location(location: str | None) -> str | None:
    """从跳转响应的 location 里取干净分享链接，丢掉 channel/from/wd 等业务参数。"""
    loc = (location or "").strip()
    if not loc:
        return None
    sid = SHARE_ID_RE.search(loc)
    if not sid:
        return None
    pwd = PWD_IN_URL_RE.search(loc)
    base = f"https://pan.xunlei.com/s/{sid.group(1)}"
    return f"{base}?pwd={pwd.group(1)}" if pwd else base


def extract_share(text: str) -> tuple[str, str] | None:
    """从链接或分享文案里取 (share_id, pwd)；不是迅雷分享返回 None。"""
    m = SHARE_ID_RE.search(text or "")
    if not m:
        return None
    pwd = PWD_IN_URL_RE.search(text) or PWD_IN_TEXT_RE.search(text)
    return m.group(1), (pwd.group(1) if pwd else "")


def _cred() -> dict:
    """读 creds.json 里的 xunlei 段；字符串形态按 access_token 处理。"""
    raw = cred("xunlei") or {}
    if isinstance(raw, str):
        if "=" in raw:  # 像是 cookie 串
            return {"cookie": raw}
        return {"access_token": raw}
    return dict(raw) if isinstance(raw, dict) else {}


def _access_token() -> str:
    c = _cred()
    token = str(c.get("access_token") or c.get("token") or "").strip()
    if token:
        return token
    if c.get("cookie"):
        raise XunleiLoginRequired(
            "迅雷 pan 接口只认 Authorization: Bearer，不接受 Cookie。"
            "请在 creds.json 的 xunlei 段提供 access_token（浏览器登录 pan.xunlei.com 后，"
            "localStorage 的 credentials_Xqp0kJBXWhwaTpB6 里的 access_token/refresh_token/device_id）。"
        )
    raise XunleiLoginRequired(
        "取迅雷分享文件的直链需要登录态：未找到 cred(\"xunlei\").access_token。"
        "请把 {\"xunlei\": {\"access_token\": \"...\", \"device_id\": \"...\"}} 写进 "
        "YUNX_AI_HOME/creds.json（默认 ~/.cache/yunx-ai/creds.json）。"
        "列目录不需要它，但取链必须转存到自己网盘，所以绕不开登录。"
    )


def _device_id() -> str:
    """迅雷请求必须带 X-Device-Id：优先用 creds 里的，否则进程内生成一次 32 位 hex。"""
    global _GUEST_DEVICE_ID
    did = str(_cred().get("device_id") or "").strip()
    if did:
        return did
    if not _GUEST_DEVICE_ID:
        _GUEST_DEVICE_ID = uuid.uuid4().hex
    return _GUEST_DEVICE_ID


def _captcha_token() -> str:
    """X-Captcha-Token 是硬前置：实测连匿名列目录都被打回 captcha_invalid。"""
    tok = str(_cred().get("captcha_token") or "").strip()
    if tok:
        return tok
    raise NotImplementedError(
        "迅雷 pan 接口连列目录都要 X-Captcha-Token，而本适配器没有实现 captcha 换发"
        "（上游用网页通道 9 盐本地签名打 POST https://xluser-ssl.xunlei.com/v1/shield/captcha/init，"
        f"client_id {CAPTCHA_CLIENT_ID}，换来的 token 约 300s 有效）。"
        "实测：不带该头 → error_details.detail=\"captcha_token is empty\"；随便填一个 → "
        "\"no client info found\"。请把登录浏览器 localStorage 里 captcha_<client_id> 的 token "
        "写进 creds.json 的 xunlei.captcha_token；否则本模块只能做纯字符串识别（链接/口令判定）。"
    )


def _headers(token: str = "", captcha_token: str = "") -> dict:
    h = {
        "User-Agent": UA_CHROME,
        "X-Device-Id": _device_id(),
        "X-Client-Version": CLIENT_VERSION,
        "Content-Type": "application/json",
        "Origin": "https://pan.xunlei.com",
        "Referer": "https://pan.xunlei.com/",
    }
    if token:
        h["Authorization"] = f"Bearer {token}"
    if captcha_token:
        h["X-Captcha-Token"] = captcha_token
    return h


def _parse_files(array) -> list[ShareFile]:
    out: list[ShareFile] = []
    for item in array or []:
        if not isinstance(item, dict):
            continue
        out.append(
            ShareFile(
                fid=str(item.get("id") or ""),
                name=str(item.get("name") or ""),
                size=int(item.get("size") or 0),
                is_dir=str(item.get("kind") or "") == "drive#folder",
                extra={"parent_id": str(item.get("parent_id") or ""), "modified_time": str(item.get("modified_time") or "")},
            )
        )
    return out


def _call(url: str, method: str = "GET", body: dict | None = None, token: str = "", captcha_token: str = ""):
    """发一次 pan 请求，返回 data 段（服务端把业务数据包在 data 里，出错时给 error 字段）。"""
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    resp = request(url, method=method, headers=_headers(token, captcha_token), data=data)
    try:
        payload = json.loads(resp.text or "{}")
    except ValueError:
        raise FetchError(f"迅雷响应不是 JSON（HTTP {resp.status}）：{(resp.text or '')[:120]!r}") from None
    err = str(payload.get("error") or "")
    if not 200 <= resp.status < 300 or err:
        if resp.status == 401 or err == "unauthenticated":
            raise XunleiLoginRequired(
                f"迅雷登录态无效或已过期（{err or resp.status}）：请重新登录并更新 creds.json 的 xunlei.access_token"
            )
        if err == "captcha_invalid":
            raise NotImplementedError(
                "迅雷要求 captcha 校验，而本适配器没有实现 captcha 续签"
                "（网页通道 9 盐签名 / App 通道 captcha_sign）。请更新 creds.json 里的 access_token。"
            )
        msg = payload.get("error_description") or payload.get("message") or err or f"HTTP {resp.status}"
        raise FetchError(f"迅雷 {method} {urllib.parse.urlsplit(url).path}：{msg}")
    data_obj = payload.get("data")
    return data_obj if isinstance(data_obj, dict) else payload


class Client:
    platform = "xunlei"
    patterns = (
        r"pan\.xunlei\.com/s/([A-Za-z0-9_-]+)",
        r"[?&]pwd=([A-Za-z0-9]+)",
    )
    verified = False  # 未实测：本适配器只按上游源码移植，没跑通过真实分享

    # ---------- 口令 ----------

    @staticmethod
    def resolve_kouling(keyword: str) -> str:
        """中文口令 → 带提取码的分享链接（免登录）。无对应资源时抛 ValueError。"""
        resp = request(
            build_jump_url(normalize_kouling(keyword)),
            headers={
                "User-Agent": JUMP_UA,
                "Accept": "*/*",
                "Origin": JUMP_ORIGIN,
                "Referer": JUMP_REFERER,
                "Accept-Language": "zh-CN",
            },
        )
        if not 200 <= resp.status < 300:
            raise FetchError(f"口令解析失败（HTTP {resp.status}）")
        try:
            payload = json.loads(resp.text or "{}")
        except ValueError:
            raise FetchError("口令解析失败：响应格式异常") from None
        ext = payload.get("ext") or {}
        if str(ext.get("kouling_type") or "") != "share_page":
            raise ValueError(f"口令「{keyword}」没有对应的网盘分享")
        url = share_url_from_location(payload.get("location"))
        if not url:
            raise ValueError(f"口令「{keyword}」没有对应的网盘分享")
        return url

    # ---------- 分享 ----------

    def parse(self, url: str) -> ShareInfo:
        """解析分享链接/口令，并列出根目录（分页拉完）。"""
        text = (url or "").strip()
        found = extract_share(text)
        if not found:
            if not looks_like_kouling(text):
                raise ValueError(f"认不出迅雷分享：{url}")
            text = self.resolve_kouling(text)
            found = extract_share(text)
            if not found:
                raise ValueError(f"口令换到的地址不是迅雷分享：{text}")
        share_id, pwd = found
        share = ShareInfo(platform=self.platform, share_id=share_id, passcode=pwd)
        files, title, stoken = self._list_pages(share, "")
        return ShareInfo(
            platform=self.platform,
            share_id=share_id,
            passcode=pwd,
            title=title,
            files=files,
            raw={"pass_code_token": stoken, "share_url": text},
        )

    def list_dir(self, share: ShareInfo, parent_id: str = "") -> list[ShareFile]:
        """列分享子目录（parent_id 为空/0 时列根目录）。分页拉完，按 fid 去重。"""
        files, _title, _stoken = self._list_pages(share, parent_id)
        return files

    def _list_pages(self, share: ShareInfo, parent_id: str) -> tuple[list[ShareFile], str, str]:
        token = str(_cred().get("access_token") or "").strip()
        captcha = _captcha_token()
        all_files: list[ShareFile] = []
        seen: set[str] = set()
        title = ""
        stoken = str(share.raw.get("pass_code_token") or "")
        page_token = ""
        pages = 0
        while pages < MAX_PAGES:
            try:
                data = self._list_once(share, parent_id, stoken, page_token, token, captcha)
            except XunleiLoginRequired:
                # 登录态失效时退回匿名请求：不带 Authorization（带失效 Bearer 会被判 unauthenticated）
                if not token:
                    raise
                token = ""
                data = self._list_once(share, parent_id, stoken, page_token, "", captcha)
            if not title:
                title = str(data.get("title") or "")
            if not stoken:
                stoken = str(data.get("pass_code_token") or "")
            for f in _parse_files(data.get("files")):
                if f.fid and f.fid in seen:
                    continue
                if f.fid:
                    seen.add(f.fid)
                all_files.append(f)
            pages += 1
            page_token = str(data.get("next_page_token") or "")
            if not page_token:
                break
        return all_files, title, stoken

    def _list_once(
        self,
        share: ShareInfo,
        parent_id: str,
        stoken: str,
        page_token: str,
        token: str,
        captcha: str,
    ) -> dict:
        if not parent_id or parent_id == "0":
            params = {
                "share_id": share.share_id,
                "pass_code": share.passcode or "",
                "limit": PAGE_LIMIT,
                "page_token": page_token,
                "thumbnail_size": THUMBNAIL,
            }
            data = _call(f"{SHARE_URL}?{urllib.parse.urlencode(params)}", token=token, captcha_token=captcha)
        else:
            params = {
                "share_id": share.share_id,
                "parent_id": parent_id,
                "pass_code_token": stoken,
                "limit": PAGE_LIMIT,
                "page_token": page_token,
                "thumbnail_size": THUMBNAIL,
            }
            data = _call(f"{SHARE_DETAIL_URL}?{urllib.parse.urlencode(params)}", token=token, captcha_token=captcha)
        status = str(data.get("share_status") or "")
        if status in ("PASS_CODE_EMPTY", "PASS_CODE_NEED"):
            raise ValueError("该分享需要提取码（链接里没有 ?pwd=，也没识别到提取码）")
        if status == "PASS_CODE_ERROR":
            raise ValueError("提取码错误")
        return data

    # ---------- 直链 ----------

    def direct(self, share: ShareInfo, item: ShareFile) -> DirectLink:
        """取分享文件的下载直链：登录 → 建临时目录 → 转存 → 查详情。

        分享域 fid 不能直接换直链（上游同样走转存），所以这里必须有登录态。
        """
        if item.is_dir:
            raise ValueError(f"{item.name} 是目录，不能直接取直链；请对目录内文件逐个取")
        token = _access_token()  # 没登录/只给了 cookie 会在这里明确报错
        captcha = _captcha_token()
        folder = self._ensure_temp_dir(token, captcha)
        new_fid = self._restore(share, item, folder, token, captcha)
        url, size = self._file_detail(new_fid, token, captcha)
        if not url:
            raise FetchError(f"{item.name} 的详情里没有 application/octet-stream 直链（可能被审核或会员限制）")
        # 直链自带签名；UA 必须是官方 App UA，浏览器 UA 会触发 CDN 降级（见文件头实测）
        return DirectLink(url=url, headers={"User-Agent": APP_UA}, size=size or item.size)

    def _ensure_temp_dir(self, token: str, captcha: str) -> str:
        page_token = ""
        pages = 0
        while pages < MAX_PAGES:
            params = {
                "parent_id": "",
                "page_token": page_token,
                "limit": PAGE_LIMIT,
                "with_audit": "true",
                "filters": FILES_FILTERS,
            }
            data = _call(f"{FILES_URL}?{urllib.parse.urlencode(params)}", token=token, captcha_token=captcha)
            for f in _parse_files(data.get("files")):
                if f.is_dir and f.name == TEMP_DIR_NAME and f.fid:
                    return f.fid
            pages += 1
            page_token = str(data.get("next_page_token") or "")
            if not page_token:
                break
        body = {"kind": "drive#folder", "name": TEMP_DIR_NAME, "parent_id": "", "space": ""}
        data = _call(FILES_URL, method="POST", body=body, token=token, captcha_token=captcha)
        fid = str(data.get("id") or "")
        if not fid:
            raise FetchError("创建迅雷临时转存目录失败（响应里没有文件夹 id）")
        return fid

    def _restore(self, share: ShareInfo, item: ShareFile, folder: str, token: str, captcha: str) -> str:
        body = {
            "share_id": share.share_id,
            "pass_code_token": str(share.raw.get("pass_code_token") or ""),
            "parent_id": folder,
            "ancestor_ids": [],
            "file_ids": [item.fid],
            "specify_parent_id": True,
        }
        data = _call(RESTORE_URL, method="POST", body=body, token=token, captcha_token=captcha)
        # params.trace_file_ids 是 JSON 字符串：{"分享文件id":"转存后新id"}（偶尔被再包一层字符串）
        trace = (data.get("params") or {}).get("trace_file_ids")
        mapping: dict = {}
        for _ in range(2):
            if isinstance(trace, str) and trace.strip():
                try:
                    trace = json.loads(trace)
                except ValueError:
                    trace = None
            if isinstance(trace, dict):
                mapping = trace
                break
        new_fid = str(mapping.get(item.fid) or data.get("file_id") or "")
        if not new_fid:
            raise FetchError(f"转存 {item.name} 失败（响应里没有新文件 id）")
        return new_fid

    def _file_detail(self, fid: str, token: str, captcha: str) -> tuple[str, int]:
        params = [("_magic", "2021"), ("usage", "PLAY"), ("thumbnail_size", "SIZE_LARGE")]
        params += [("with", w) for w in FILE_DETAIL_WITH]
        url = f"{FILES_URL}/{fid}?{urllib.parse.urlencode(params)}"
        data = _call(url, token=token, captcha_token=captcha)
        links = data.get("links") or {}
        octet = links.get("application/octet-stream") or {}
        direct = str(octet.get("url") or "") or str(data.get("web_content_link") or "")
        return direct, int(data.get("size") or 0)

# ---- 模块级入口：netdisk/__init__.py 的 detect() 读模块级属性 ----
# 只登记「主机名」形态做分派（Client.patterns 里那条 `pwd=` 会误伤其他网盘链接，不能用于分派）
platform = Client.platform
patterns = (r"pan\.xunlei\.com/s/[A-Za-z0-9_-]+",)
verified = Client.verified
client = Client()
