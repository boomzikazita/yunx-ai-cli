"""光鸭云盘（guangyapan.com）分享解析：列目录 + 取直链。

手法来自 tidain/YunX-Desktop 的 GuangYaApi.kt / GuangYaConstants.kt（AGPL-3.0，按行为重写，只用标准库）。

端点（全部为 POST JSON，取自源码；未自行补造）：
  https://api.guangyapan.com/userres/v1/get_share_summary         {shareId} → data.title
  https://api.guangyapan.com/userres/v1/get_share_access_token    {shareId, code} → data.accessToken
  https://api.guangyapan.com/userres/v1/get_share_page_files_list {parentId, pageSize, orderBy,
                                                                   sortType, accessToken, cursor?}
  https://api.guangyapan.com/userres/v1/get_share_download_url    {fileId, accessToken} → data.signedURL
业务头：did（32 位十六进制设备 id）、dt: 4、traceparent；Origin/Referer = https://www.guangyapan.com/。

未实现：
  - 业务码 207（分享者未开免登录下载）：需登录后转存 /userres/v1/restore_share 到个人盘再取链，
    本适配器不做登录，直接抛 NotImplementedError；
  - 账号 API（account.guangyapan.com 的 signin/captcha/verification）与个人盘写操作。

凭据：cred("guangya") 可给 {"device_id": "32 位十六进制", "access_token": "<账号令牌>"}（也接受裸字符串
当 access_token）。没有 device_id 时每次进程随机生成一个匿名 did（业务 API 只要求头存在）。
"""

from __future__ import annotations

import json
import re
import secrets
from urllib.parse import parse_qs, urlparse

from ..core import UA_CHROME, FetchError, request
from .base import DirectLink, ShareFile, ShareInfo, cred

_UA = UA_CHROME
API_BASE = "https://api.guangyapan.com"
WEB_SITE = "https://www.guangyapan.com"
REFERER = f"{WEB_SITE}/"
PAGE_SIZE = 100

_SHARE_RE = re.compile(r"guangyapan\.com/s/([A-Za-z0-9_-]+)")


def _new_device_id() -> str:
    return secrets.token_hex(16)


def _new_traceparent() -> str:
    return f"00-{secrets.token_hex(16)}-{secrets.token_hex(8)}-01"


def _passcode_from_url(url: str) -> str:
    qs = parse_qs(urlparse(url).query)
    for key in ("pwd", "passcode", "password", "code", "p"):
        values = qs.get(key)
        if values and values[0]:
            return values[0]
    return ""


def _first(*values) -> str:
    for value in values:
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _cred() -> dict:
    raw = cred("guangya")
    if isinstance(raw, str) and raw:
        return {"access_token": raw}
    return raw if isinstance(raw, dict) else {}


class Client:
    """光鸭云盘匿名分享：parse() 列目录，direct() 取直链。"""

    platform = "guangya"
    patterns = (
        r"(?i)^(?:https?://)?(?:[a-z0-9-]+\.)*guangyapan\.com/s/",
    )
    verified = False

    def __init__(self) -> None:
        self.device_id = str(_cred().get("device_id") or "") or _new_device_id()
        self._account_token = str(_cred().get("access_token") or "")

    # ---- 业务请求 ----

    def _post(self, path: str, body: dict, token: str = "") -> dict:
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "User-Agent": _UA,
            "Origin": WEB_SITE,
            "Referer": REFERER,
            "dt": "4",
            "traceparent": _new_traceparent(),
            "did": self.device_id,
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        resp = request(
            f"{API_BASE}{path}",
            method="POST",
            headers=headers,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        )
        if not (200 <= resp.status < 300):
            raise FetchError(f"光鸭接口请求失败（HTTP {resp.status}）")
        try:
            return json.loads(resp.text)
        except json.JSONDecodeError as e:
            raise FetchError("光鸭接口返回不是 JSON") from e

    @staticmethod
    def _is_success(data: dict) -> bool:
        if data.get("success") is False:
            return False
        if data.get("error"):
            return False
        code = str(data.get("code") if data.get("code") is not None else "")
        return code in ("", "0")

    def _check(self, data: dict, fallback: str) -> None:
        if self._is_success(data):
            return
        code = str(data.get("code") or "")
        message = _first(data.get("msg"), data.get("message"), data.get("error_description"))
        mapped = {
            "209": "光鸭分享提取码错误或缺失",
            "200": "光鸭分享已取消、过期或不可访问",
            "201": "光鸭分享已取消、过期或不可访问",
            "202": "光鸭分享已取消、过期或不可访问",
            "205": "光鸭分享下载受限，请在官网确认该分享的下载权限",
            "206": "光鸭分享下载受限，请在官网确认该分享的下载权限",
            "207": "光鸭分享下载受限，请在官网确认该分享的下载权限",
            "504": "光鸭分享下载受限，请在官网确认该分享的下载权限",
            "157": "光鸭网盘空间不足",
        }.get(code)
        raise FetchError(mapped or message or f"{fallback}（code={code}）")

    @staticmethod
    def _data(data: dict) -> dict:
        node = data.get("data")
        return node if isinstance(node, dict) else {}

    # ---- 分享接口 ----

    def _share_access_token(self, share_id: str, passcode: str) -> str:
        data = self._post(
            "/userres/v1/get_share_access_token",
            {"shareId": share_id, "code": passcode or ""},
        )
        self._check(data, "获取分享访问令牌失败")
        node = self._data(data)
        token = _first(node.get("accessToken"), node.get("access_token"))
        if not token:
            raise FetchError("光鸭分享链接无效")
        return token

    def _list_page(self, access_token: str, parent_id: str, cursor: str) -> tuple[list[ShareFile], str]:
        body = {
            "parentId": parent_id,
            "pageSize": PAGE_SIZE,
            "orderBy": 0,
            "sortType": 0,
            "accessToken": access_token,
        }
        if cursor:
            body["cursor"] = cursor
        data = self._post("/userres/v1/get_share_page_files_list", body)
        self._check(data, "获取分享文件列表失败")
        node = self._data(data)
        if not node:
            return [], ""
        items = None
        for key in ("list", "items", "files", "records", "content"):
            if isinstance(node.get(key), list):
                items = node[key]
                break
        files = [entry for entry in (self._parse_file(item) for item in items or []) if entry]
        has_more = bool(node.get("hasMore"))
        next_cursor = str(node.get("cursor") or "")
        effective = next_cursor if has_more and next_cursor else ""
        return files, effective

    @staticmethod
    def _parse_file(item: dict) -> ShareFile | None:
        if not isinstance(item, dict):
            return None
        fid = _first(
            item.get("fileId"), item.get("file_id"), item.get("id"),
            item.get("resId"), item.get("resourceId"),
        )
        if not fid:
            return None
        name = _first(
            item.get("fileName"), item.get("name"), item.get("filename"),
            item.get("dirName"), item.get("title"),
        )
        try:
            size = int(_first(item.get("fileSize"), item.get("size"), item.get("file_size")) or 0)
        except ValueError:
            size = 0
        res_type = str(item.get("resType") or "")
        if res_type == "2":
            is_dir = True
        elif res_type == "1":
            is_dir = False
        else:
            is_dir = bool(
                item.get("isDir") or item.get("isdir") or item.get("dir")
                or item.get("isFolder") or item.get("folder")
                or str(item.get("dirName") or "")
                or str(item.get("type") or "").lower() in ("folder", "dir", "directory", "0")
                or str(item.get("fileType") or "").lower() in ("folder", "dir", "directory", "0")
                or ("." not in name and str(item.get("dirType") or "") == "1")
            )
        modify_time = _first(
            item.get("updatedAt"), item.get("updateAt"), item.get("updated_at"),
            item.get("updateTime"), item.get("mtime"), item.get("utime"),
            item.get("createdAt"), item.get("createTime"), item.get("ctime"),
        )
        return ShareFile(
            fid=fid,
            name=name or fid,
            size=size,
            is_dir=is_dir,
            extra={"time": modify_time},
        )

    # ---- 适配器接口 ----

    def parse(self, url: str) -> ShareInfo:
        m = _SHARE_RE.search(url or "")
        if not m:
            raise FetchError(f"识别不出光鸭分享 id：{url}")
        share_id = m.group(1)
        passcode = _passcode_from_url(url)

        title = ""
        try:
            data = self._post("/userres/v1/get_share_summary", {"shareId": share_id})
            if self._is_success(data):
                node = self._data(data) or data
                title = _first(node.get("title"), node.get("shareName"))
        except FetchError:
            title = ""  # 摘要取不到不影响列目录（上游同样容错）

        access_token = self._share_access_token(share_id, passcode)
        files: list[ShareFile] = []
        seen: set[str] = set()
        cursor = ""
        for _ in range(100):
            page_files, cursor = self._list_page(access_token, "", cursor)
            if not page_files:
                break
            added = 0
            for entry in page_files:
                if entry.fid in seen:
                    continue
                seen.add(entry.fid)
                files.append(entry)
                added += 1
            if not cursor or added == 0:
                break

        return ShareInfo(
            platform=self.platform,
            share_id=share_id,
            passcode=passcode,
            title=title,
            files=files,
            raw={"access_token": access_token, "account_token": self._account_token},
        )

    def direct(self, share: ShareInfo, item: ShareFile) -> DirectLink:
        if item.is_dir:
            raise NotImplementedError("光鸭目录项没有直链；请先 parse() 列出该目录下的文件。")
        access_token = str((share.raw or {}).get("access_token") or "")
        if not access_token:
            access_token = self._share_access_token(share.share_id, share.passcode)
        data = self._post(
            "/userres/v1/get_share_download_url",
            {"fileId": item.fid, "accessToken": access_token},
        )
        if str(data.get("code") or "") == "207":
            raise NotImplementedError(
                "光鸭分享下载受限（业务码 207）：分享者未开启免登录下载，需登录后转存到个人盘再取链；"
                "本适配器未实现登录/转存。"
            )
        self._check(data, "获取下载地址失败")
        node = self._data(data)
        if not node:
            raise FetchError("光鸭未返回有效下载地址，请确认下载权限")
        url = _first(
            node.get("signedURL"), node.get("signedUrl"), node.get("downloadUrl"),
            node.get("download_url"), node.get("url"), node.get("cdnUrl"),
        )
        if not url:
            raise FetchError("光鸭未返回有效下载地址，请确认下载权限")
        try:
            size = int(_first(node.get("size")) or item.size)
        except ValueError:
            size = item.size
        return DirectLink(
            url=url,
            headers={"User-Agent": _UA, "Referer": REFERER},
            size=size,
        )


platform = Client.platform
patterns = Client.patterns
verified = False
client = Client()