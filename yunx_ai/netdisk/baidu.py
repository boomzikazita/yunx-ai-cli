"""百度网盘分享解析：share/verify → xpan/share?method=list →（可选）locatedownload / filemetas。

手法来自 tidain/YunX-Desktop 的 BaiduApi.kt、BaiduConstants.kt、BaiduApiException.kt
（AGPL-3.0），本项目按行为重写、未复制代码。下面的每个 endpoint 与常量都标了上游文件行号，
抓取时间 2026-12-20，仓库 main 分支。

## 没把握 / 未实现（清单）

1. **分享内文件的直链**：上游唯一的直链手法是「先转存到自己网盘，再对**转存后的完整路径**调
   locatedownload」（BaiduApi.kt:291、296-298），转存 share/transfer 是写操作
   （BaiduApi.kt:249-291）。本仓库 netdisk/base.py 约定只做读，所以 `direct()` 对不在自己账号里的
   分享文件直接 `NotImplementedError` 并说明原因；只有调用方显式给出自己的路径/fs_id 才走两条
   上游已记录的取链路径：
   - `item.extra["own_path"]`  → POST d.pcs.baidu.com/…?method=locatedownload（BaiduApi.kt:301-315）
   - `item.extra["own_fs_id"]` → GET /api/filemetas?dlink=1（BaiduApi.kt:347-363）
   - `Client.direct_via_transfer()`：显式开关（CLI `--allow-transfer`）才走的写链路 ——
     建目录 api/create（BaiduApi.kt:202-221）→ share/transfer（249-285）→ 对转存后路径
     locatedownload。**只支持单个文件**（目录转存上游无证据），且**不自动删除**转存副本
     （删除是破坏性动作，留人工清理），会真实占用用户网盘空间。
2. **bdstoken 并非所有直链都要**：上游 locatedownload 只靠 BDUSS Cookie（BaiduApi.kt:292-295），
   只有 filemetas / transfer 这类按 fs_id 的接口才要 bdstoken（BaiduApi.kt:348-351）。
   本模块照此实现，不把 bdstoken 当 locatedownload 的必需参数。
3. **randsk 是否已是 URL 编码形式**：上游注释称「URL 编码形式，直接作为 sekey 使用」
   （BaiduApi.kt:109），代码也是原样拼接（143、150）。这里照抄；若哪天响应变成未编码值，
   sekey 拼接处要改成 quote。
4. **分页**：上游 listShare 只发 page 参数、不循环（BaiduApi.kt:139-147）；这里按 num=100 翻页，
   上限 MAX_PAGES=20。超过 100 项的真实分享未实测。
5. **errno 语义**：上游只透传 err_msg / show_msg（BaiduApi.kt:638-645），注释列出
   -12 提取码错误 / 403 分享已失效 / 31066 文件不存在；这里同样透传，只对 -6 额外提示「未登录」。
6. **游客能力边界**：上游 cookie 是必填参数，没记录无 Cookie 时能列哪些分享；这里允许空 Cookie，
   加密分享由服务端 errno 拒掉，不做猜测。
7. **`verified = False`**：本机没有百度账号 Cookie，所有 endpoint 均未实测（仓库约定：未实测不置真）。

## 实测记录（2026-12-20，本机）

- 匿名 GET `/rest/2.0/xpan/share?method=list&shorturl=<不存在的 id>`：HTTP 200，
  `application/json`，`{"errno":140,"show_msg":"啊哦，链接出错了"}` —— 说明 endpoint 与 `errno`/`show_msg`
  契约真实、匿名可达；成功路径（带 sekey 列目录、取链）仍未实测。
- 因此 `verified` 保持 False：没有真实分享 + 提取码 + 登录态，不算验过。
"""

from __future__ import annotations

import json
import re
import time
from urllib.parse import quote_plus

from ..core import FetchError, request
from .base import DirectLink, ShareFile, ShareInfo, cred

PAN = "https://pan.baidu.com"
D_PCS = "https://d.pcs.baidu.com"

# 百度网盘统一 app_id（BaiduConstants.kt:23）
APP_ID = "250528"

# 转存临时目录名（BaiduConstants.kt:26）；direct_via_transfer 的默认落点
TEMP_DIR_NAME = "YunX临时转存"

# PC 网页 UA：share/verify、xpan/share、gettemplatevariable、filemetas 使用（BaiduConstants.kt:15-16）
UA_WEB = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# 百度客户端 UA：locatedownload 使用（BaiduConstants.kt:19-20）
UA_NETDISK = "netdisk;12.24.6;piano;android-android;16;JSbridge4.4.0;jointBridge;1.1.0"

# locatedownload 的抓包常量（BaiduApi.kt:303-315；上游注明 psign 写死、rand/devuid 复用抓包值）
LOCATE_RAND = "5ed606e9da222cde0474cdf70eda884b"  # BaiduApi.kt:310
LOCATE_DEVUID = "0F1E9FC2E084472DA5A61C4CF4C759AF"  # BaiduApi.kt:311
LOCATE_CUID = "0F1E9FC2E084472DA5A61C4CF4C759AF"  # BaiduApi.kt:312（与 devuid 同值）
LOCATE_DEVICEID = "348642637967375013"  # BaiduApi.kt:313
LOCATE_PSIGN = "860a071f77c860e8cea06e4e54c518f3"  # BaiduApi.kt:314

MAX_PAGES = 20

PATTERNS = (
    r"pan\.baidu\.com/s/[0-9A-Za-z_-]+",
    r"pan\.baidu\.com/share/init\?[^#\s]*surl=[0-9A-Za-z_-]+",
)

# 模块级镜像：netdisk/__init__.py 的 detect() 按模块级 patterns 判平台（与 c139.py 一致）
platform = "baidu"
patterns = PATTERNS
verified = False

_SURL = re.compile(
    r"pan\.baidu\.com/(?:s/([0-9A-Za-z_-]+)|share/init\?[^#\s]*?surl=([0-9A-Za-z_-]+))"
)
_PWD_IN_URL = re.compile(r"[?&#]pwd=([0-9A-Za-z]{4})(?![0-9A-Za-z])")


class BaiduApiError(FetchError):
    """服务端 errno != 0；保留 errno 供调用方区分（-6 未登录 / -12 提取码错 / 403 失效）。"""

    def __init__(self, message: str, errno: int | None = None):
        super().__init__(message)
        self.errno = errno


class NeedLoginError(FetchError):
    """百度直链需要登录态：creds.json 的 baidu 键里没有含 BDUSS 的 Cookie。"""


def _split_url(url: str) -> tuple[str, str]:
    """拆出 (surl, 提取码)；提取码只认 URL 里的 pwd 参数。"""
    match = _SURL.search(url)
    if not match:
        raise FetchError(f"识别不出百度网盘分享链接：{url}")
    surl = match.group(1) or match.group(2)
    pwd = _PWD_IN_URL.search(url)
    return surl, pwd.group(1) if pwd else ""


def _cookie() -> str:
    """creds.json 的 baidu 值：字符串形式的 Cookie，或 {"cookie": "..."}。"""
    value = cred("baidu")
    if isinstance(value, dict):
        value = value.get("cookie", "")
    return value.strip() if isinstance(value, str) else ""


def _login_cookie() -> str:
    cookie = _cookie()
    if "BDUSS=" not in cookie:
        raise NeedLoginError(
            "百度网盘直链需要登录：请把含 BDUSS 的 Cookie 写入 creds.json 的 baidu 键"
            "（$YUNX_AI_HOME/creds.json）"
        )
    return cookie


def _with_bdclnd(cookie: str, sekey: str) -> str:
    """子目录列表要带 BDCLND=sekey，否则 errno=2（BaiduApi.kt:148-150）。"""
    if sekey and "BDCLND=" not in cookie:
        return f"{cookie}; BDCLND={sekey}".lstrip("; ")
    return cookie


def _get_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict | None = None,
    data: bytes | None = None,
) -> dict:
    resp = request(url, method=method, headers=headers or {}, data=data, timeout=30)
    try:
        payload = json.loads(resp.text)
    except json.JSONDecodeError as e:
        raise FetchError(f"百度接口返回不是 JSON（HTTP {resp.status}）：{e}") from e
    if not isinstance(payload, dict):
        raise FetchError(f"百度接口返回结构异常（HTTP {resp.status}）")
    return payload


def _raise_errno(payload: dict, fallback: str) -> None:
    """errno != 0 抛异常，错误文案优先用服务端 err_msg / show_msg（BaiduApi.kt:638-645）。"""
    errno = payload.get("errno", 0)
    if errno in (0, None):
        return
    message = payload.get("err_msg") or payload.get("show_msg") or fallback
    hint = "；errno=-6 通常是未登录或身份校验失败" if errno == -6 else ""
    raise BaiduApiError(f"{message}（errno={errno}）{hint}", errno)


def bdstoken(cookie: str) -> str:
    """gettemplatevariable 取 bdstoken（BaiduApi.kt:85-104）。"""
    url = (
        f"{PAN}/api/gettemplatevariable?clienttype=0&app_id={APP_ID}&web=1&fields="
        + quote_plus('["bdstoken"]')
    )
    try:
        payload = _get_json(url, headers={"Cookie": cookie, "User-Agent": UA_WEB})
        _raise_errno(payload, "获取 bdstoken 失败")
    except FetchError as e:
        raise NeedLoginError(f"取 bdstoken 失败，百度登录态可能已失效：{e}") from e
    token = (payload.get("result") or {}).get("bdstoken") or ""
    if not token:
        raise NeedLoginError("gettemplatevariable 未返回 bdstoken，请重新导出百度 Cookie")
    return token


def verify(surl: str, pwd: str, cookie: str = "") -> str:
    """校验提取码（BaiduApi.kt:112-127），返回 randsk 充当 sekey。"""
    body = f"pwd={quote_plus(pwd)}&vcode_str=&vcode=".encode("utf-8")  # BaiduApi.kt:114
    headers = {
        "User-Agent": UA_WEB,
        "Referer": f"{PAN}/s/{surl}",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    if cookie:
        headers["Cookie"] = cookie
    payload = _get_json(
        f"{PAN}/share/verify?surl={surl}", method="POST", headers=headers, data=body
    )
    _raise_errno(payload, "验证提取码失败")
    sekey = payload.get("randsk") or ""
    if not sekey:
        raise FetchError("分享校验未返回 randsk（sekey）")
    return sekey


def list_share(
    surl: str,
    sekey: str = "",
    dir_path: str = "/",
    cookie: str = "",
    page: int = 1,
) -> tuple[dict, list[ShareFile]]:
    """列分享目录（BaiduApi.kt:139-197）：顶层 root=1，子目录 root=0。

    返回 (meta, files)；meta 含 title / share_id / uk。
    """
    is_root = dir_path in ("", "/")
    query = (
        f"method=list&shorturl={surl}&page={page}&num=100"
        f"&root={'1' if is_root else '0'}&dir={quote_plus(dir_path or '/')}"
    )
    if sekey:
        query += f"&sekey={sekey}"  # 上游原样拼接（BaiduApi.kt:143）

    headers = {"User-Agent": UA_WEB, "Referer": f"{PAN}/s/{surl}"}
    auth = _with_bdclnd(cookie, sekey)
    if auth:
        headers["Cookie"] = auth

    payload = _get_json(f"{PAN}/rest/2.0/xpan/share?{query}", headers=headers)
    errno = payload.get("errno", 0)
    if errno not in (0, None):
        if sekey:
            _raise_errno(payload, "获取分享文件列表失败")
        # 没 sekey 却失败：多为加密分享；-6 是未登录/身份校验失败，要分开提示（BaiduApi.kt:160-170）。
        # 服务端 show_msg 更具体（实测 errno=140 → "啊哦，链接出错了"），优先透传，别拿「缺少提取码」掩盖链接失效。
        server_msg = payload.get("err_msg") or payload.get("show_msg") or ""
        message = server_msg or (
            "该分享需要提取码，或需要登录百度网盘"
            if errno == -6
            else "该分享需要提取码"
        )
        raise BaiduApiError(f"{message}（errno={errno}）", errno)

    files: list[ShareFile] = []
    for item in payload.get("list") or []:
        if not isinstance(item, dict):
            continue
        is_dir = str(item.get("isdir", "0")) == "1"
        path = item.get("path") or ""
        fs_id = item.get("fs_id")
        files.append(
            ShareFile(
                # 目录用 path 作 fid（展开时要传 dir），文件用 fs_id（转存/取链要传）
                fid=path if is_dir else str(fs_id or ""),
                name=item.get("server_filename") or path.rsplit("/", 1)[-1],
                size=0 if is_dir else int(item.get("size") or 0),
                is_dir=is_dir,
                extra={
                    "path": path,
                    "fs_id": "" if fs_id is None else str(fs_id),
                    "mtime": item.get("server_mtime") or "",
                },
            )
        )
    meta = {
        "title": payload.get("title") or "",
        "share_id": payload.get("share_id") or "",
        "uk": payload.get("uk") or "",
    }
    return meta, files


def create_dir(path: str, cookie: str) -> bool:
    """在个人网盘建目录（BaiduApi.kt:202-221，api/create?a=commit）。

    已存在 / 建失败一律返回 False，不抛异常（上游用 runCatching 吞掉，见 202、222-225）。
    """
    try:
        token = bdstoken(cookie)
        url = (
            f"{PAN}/api/create?a=commit&channel=chunlei&web=1&app_id={APP_ID}"
            f"&clienttype=0&bdstoken={token}"
        )
        # 上游 body 里 `size` 是不带等号的裸字段（BaiduApi.kt:207），照抄
        body = (
            f"path={quote_plus(path)}&isdir=1&size&block_list=%5B%5D"
            f"&method=post&dataType=json"
        ).encode("utf-8")
        payload = _get_json(
            url,
            method="POST",
            headers={
                "Cookie": cookie,
                "User-Agent": UA_WEB,
                "Referer": f"{PAN}/disk/main",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            },
            data=body,
        )
        return payload.get("errno", 0) == 0
    except FetchError:
        return False


def transfer(share: ShareInfo, fs_id: str, to_dir: str, cookie: str) -> tuple[str, str]:
    """把分享里的单个文件转存到个人网盘 to_dir（BaiduApi.kt:249-285）。

    **写操作**：会在用户网盘里真实复制一份、占用空间；本函数不负责删除副本。
    返回 (转存后的完整路径, 转存后的 to_fs_id)。
    """
    token = bdstoken(cookie)
    share_id = str(share.raw.get("share_id") or "")
    uk = str(share.raw.get("uk") or "")
    if not share_id or not uk:
        raise FetchError("缺少 share_id/uk：先调 parse() 成功一次再转存")
    sekey = str(share.raw.get("sekey") or "")
    url = (
        f"{PAN}/share/transfer?shareid={share_id}&from={uk}&channel=chunlei"
        f"&sekey={sekey}&ondup=newcopy&web=1&app_id={APP_ID}&bdstoken={token}&clienttype=0"
    )
    body = (
        f"fsidlist={quote_plus(json.dumps([fs_id], separators=(',', ':')))}"
        f"&path={quote_plus(to_dir)}"
    ).encode("utf-8")
    payload = _get_json(
        url,
        method="POST",
        headers={
            # 分享验证标识：缺 BDCLND 会 errno=2（BaiduApi.kt:265-266）
            "Cookie": _with_bdclnd(cookie, sekey),
            "User-Agent": UA_WEB,
            "Origin": PAN,
            "Referer": f"{PAN}/s/",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        },
        data=body,
    )
    _raise_errno(payload, "转存失败")
    extra = payload.get("extra") or {}
    items = extra.get("list") or []
    first = items[0] if items and isinstance(items[0], dict) else {}
    fs_id_new = str(first.get("to_fs_id") or "")
    if not fs_id_new:
        raise FetchError("转存失败：未返回 to_fs_id")
    return str(first.get("to") or "") or f"{to_dir}/", fs_id_new


def _list_all(
    surl: str, sekey: str, dir_path: str, cookie: str
) -> tuple[dict, list[ShareFile]]:
    """翻页列完一个目录（num=100）；未实测超过 100 项的分享。"""
    meta: dict = {}
    files: list[ShareFile] = []
    for page in range(1, MAX_PAGES + 1):
        page_meta, batch = list_share(surl, sekey, dir_path, cookie, page=page)
        if not meta:
            meta = page_meta
        files.extend(batch)
        if len(batch) < 100:
            break
    return meta, files


class Client:
    """百度网盘分享适配器（未实测，`verified = False`）。"""

    platform = "baidu"
    patterns = PATTERNS
    verified = False

    def parse(self, url: str) -> ShareInfo:
        """识别链接 → 校验提取码 → 列根目录。"""
        surl, pwd = _split_url(url)
        cookie = _cookie()
        sekey = verify(surl, pwd, cookie) if pwd else ""
        meta, files = _list_all(surl, sekey, "/", cookie)
        return ShareInfo(
            platform=self.platform,
            share_id=surl,
            passcode=pwd,
            title=meta.get("title") or "",
            files=files,
            raw={
                "surl": surl,
                "sekey": sekey,
                "share_id": meta.get("share_id") or "",
                "uk": meta.get("uk") or "",
                "logged_in": "BDUSS=" in cookie,
            },
        )

    def list_dir(self, share: ShareInfo, item: ShareFile) -> list[ShareFile]:
        """展开子目录：root=0 + sekey + BDCLND（BaiduApi.kt:139-156）。"""
        if not item.is_dir:
            return []
        path = item.extra.get("path") or item.fid
        if not path:
            raise FetchError(f"目录项 {item.name} 没有 path，无法展开")
        meta, files = _list_all(share.share_id, share.raw.get("sekey") or "", path, _cookie())
        if meta.get("share_id") and not share.raw.get("share_id"):
            share.raw["share_id"] = meta["share_id"]
        if meta.get("uk") and not share.raw.get("uk"):
            share.raw["uk"] = meta["uk"]
        return files

    def direct(self, share: ShareInfo, item: ShareFile) -> DirectLink:
        """取下载直链：只支持「已在自己的百度网盘里」的文件（见文件头清单第 1 条）。"""
        if item.is_dir:
            raise FetchError(f"{item.name} 是目录，不能取直链")
        cookie = _login_cookie()
        own_fs_id = str(item.extra.get("own_fs_id") or "")
        own_path = str(item.extra.get("own_path") or "")
        # 路径优先：locatedownload 是上游转存链路的取链口，且不需要 bdstoken
        if own_path:
            return self._locate(own_path, cookie, item.size)
        if own_fs_id:
            return self._filemetas(own_fs_id, cookie, item.size)
        raise NotImplementedError(
            "百度分享内的文件没有只读直链接口：上游的唯一手法是先转存到自己网盘，"
            "再对转存后的完整路径调 locatedownload（BaiduApi.kt:291-315），转存是写操作，"
            "本适配器按 netdisk/base.py 约定不做转存。先自行转存，再把转存后的路径填到 "
            "item.extra['own_path']（或 fs_id 填到 item.extra['own_fs_id']）再调 direct()；"
            "要一条龙就显式调 direct_via_transfer()（写操作，会占用户网盘空间）。"
        )

    def direct_via_transfer(
        self, share: ShareInfo, item: ShareFile, to_dir: str = ""
    ) -> DirectLink:
        """转存到自己网盘后再取直链（**写操作，只在调用方显式同意时使用**，如 CLI `--allow-transfer`）。

        流程（上游链路见 BaiduApi.kt:36）：bdstoken → api/create 建目录（已存在忽略）→
        share/transfer 转存 → 对转存后的完整路径 locatedownload。

        调用前必须知情：
        - **会占用你的百度网盘空间**：文件会被真实复制一份到 to_dir（转存属于写操作）；
        - **需要账号 Cookie**：cred("baidu") 里要有含 BDUSS 的 Cookie，否则抛 NeedLoginError；
        - **不删除转存副本**：删除是破坏性动作，本方法不做清理，需要时人工或用平台自行删除；
        - **只支持单个文件**：目录转存上游没有证据，传目录会抛 FetchError（先 list_dir 展开）；
        - 转存成功后会把新路径 / 新 fs_id 回写到 `item.extra["own_path"]`、`["own_fs_id"]`，
          后续再要直链走 `direct()` 即可，不会重复转存。

        目标目录优先级：参数 to_dir > `item.extra["to_dir"]` > `share.raw["to_dir"]`
        > 默认 `/<TEMP_DIR_NAME>`。
        """
        if item.is_dir:
            raise FetchError(
                f"{item.name} 是目录：目录转存上游没有证据，请先用 list_dir() 展开到文件再转存"
            )
        cookie = _login_cookie()
        target = (
            to_dir
            or str(item.extra.get("to_dir") or "")
            or str(share.raw.get("to_dir") or "")
            or f"/{TEMP_DIR_NAME}"
        )
        fs_id = str(item.extra.get("fs_id") or item.fid or "")
        if not fs_id:
            raise FetchError(f"文件项 {item.name} 没有 fs_id，无法转存")
        create_dir(target, cookie)  # 已存在/失败都不拦，交给 transfer 报真实原因
        path_new, fs_id_new = transfer(share, fs_id, target, cookie)
        item.extra["own_path"] = path_new
        item.extra["own_fs_id"] = fs_id_new
        return self._locate(path_new, cookie, item.size)

    def _filemetas(self, fs_id: str, cookie: str, size: int) -> DirectLink:
        """按 fs_id 取链（BaiduApi.kt:347-363）；dlink 在文件被删除后立即失效。"""
        token = bdstoken(cookie)
        fsids = quote_plus(f'["{fs_id}"]')
        url = (
            f"{PAN}/api/filemetas?dlink=1&fsids={fsids}&bdstoken={token}"
            f"&clienttype=0&app_id={APP_ID}&web=1"
        )
        payload = _get_json(url, headers={"Cookie": cookie, "User-Agent": UA_WEB})
        _raise_errno(payload, "获取下载链接失败")
        info = payload.get("info") or []
        first = info[0] if info and isinstance(info[0], dict) else {}
        dlink = first.get("dlink") or ""
        if not dlink:
            raise FetchError("filemetas 未返回 dlink")
        return DirectLink(
            url=dlink,
            headers={"User-Agent": UA_WEB, "Cookie": cookie, "Referer": f"{PAN}/"},
            size=int(first.get("size") or size or 0),
        )

    def _locate(self, own_path: str, cookie: str, size: int) -> DirectLink:
        """locatedownload（BaiduApi.kt:301-321）：候选直链里优先 encrypt=0 的 https 明文通道。"""
        now = str(int(time.time()))
        query = (
            f"method=locatedownload&app_id={APP_ID}&clienttype=17&ver=4.0"
            f"&ant=1&check_blue=1&es=1&esl=1&apn_id=1_-1"
            f"&freeisp=0&queryfree=0&use=1&dtype=1&eck=1&ehps=1"
            f"&err_ver=1.0&network_type=WIFI&channel=0"
            f"&path={quote_plus(own_path)}&time={now}"
            f"&rand={LOCATE_RAND}&devuid={LOCATE_DEVUID}&cuid={LOCATE_CUID}"
            f"&deviceid={LOCATE_DEVICEID}&psign={LOCATE_PSIGN}"
            f"&version=2.2.111.34&version_app=12.24.6&vip=0"
        )
        payload = _get_json(
            f"{D_PCS}/rest/2.0/pcs/file?{query}",
            method="POST",
            headers={
                "Cookie": cookie,
                "User-Agent": UA_NETDISK,
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data=b"0",  # 上游 POST 体就是一个 "0"（BaiduApi.kt:321）
        )
        _raise_errno(payload, "获取高速下载链接失败")

        candidates = [
            item
            for item in payload.get("urls") or []
            if isinstance(item, dict) and item.get("url")
        ]
        plain = [item for item in candidates if str(item.get("encrypt", 1)) == "0"]
        pick = next(
            (item for item in plain if str(item["url"]).startswith("https")), None
        ) or next(
            (item for item in candidates if str(item["url"]).startswith("https")), None
        ) or (candidates[0] if candidates else None)
        if pick is None:
            raise FetchError("locatedownload 未返回下载链接")
        return DirectLink(
            url=str(pick["url"]),
            headers={
                "User-Agent": UA_NETDISK,
                "Cookie": cookie,
                "Referer": f"{PAN}/",
            },
            size=size,
        )


# ---- 模块级实例：netdisk 适配层按 mod.client.parse/direct 调用 ----
client = Client()
