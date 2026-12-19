"""蓝奏云（`lanzou*` / `lan[zs]o[ux]` 域名族）分享解析：页面解析 + 直链 + acw_sc__v2。

手法来自 tidain/YunX-Desktop 的 LanzouApi.kt / LanzouConstants.kt / LanzouCrypto.kt
（AGPL-3.0，本项目按行为重写，只用标准库）。

端点（全部取自源码，未自行补造）：
  分享页      GET  https://<host>/<shareId>            首页 HTML（可能先回 acw_sc__v2 校验页）
  文件夹分页   POST https://<host>/filemoreajax.php     字段 lx/fid/t/k/pwd/pg → {zt, text[]}
  下载参数     POST https://<host>/ajaxm.php?file=<id>   无提取码
              POST https://<host>/ajaxfile.php?file=<id> 有提取码
              字段 action=downprocess, sign, [p,kd] 或 [signs,websignkey,websign,kd,ves]
              新版页面 domain1/domain2 可能给出 apifile.woozooo.com 的完整地址，优先用它
  节点确认页   POST https://<node>/ajax.php             file/el=2/sign → {zt, url}（“验证并下载”）
  直链         GET  https://<node>/file/<rel>           需 Cookie down_ip=1；先 HEAD 探测大小

未实现（源码里同样没有可用做法，故 NotImplementedError）：
  - 文件夹分享里单个文件的直链：LanzouApi.getShareDownloadLink 只按分享页级的 `file=<id>` 取链，
    不按 item.fid 定位子文件页；本适配器不猜 URL，请改走网页下载。
  - 带提取码的单文件分享：源码未包含「用 pwd 重载分享页取 sign」这一步，缺 sign 无法取链。

边界：`ilanzou.com` 属蓝奏优享版（见 ilanzou.py），不在本模块域名内；
      is_lanzou_host() 对 ilanzou.* 返回 False（域名正则本身也不吃它）。
"""

from __future__ import annotations

import json
import re
import time
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

from ..core import UA_CHROME, FetchError, request
from .base import DirectLink, ShareFile, ShareInfo

_UA = UA_CHROME

# 域名族：lanzou*、lan[zs]o[ux]，后缀 com/net/org/cn（与 LanzouConstants.HOST_REGEX 一致）
_HOST_RE = re.compile(
    r"^(?:[a-z0-9-]+\.)*(?:lanzou[a-z]?|lan[zs]o[ux])\.(?:com|net|org|cn)$", re.IGNORECASE
)

_FRAME_RE = re.compile(r"""<iframe[^>]+src=["']([^"']+)["']""", re.IGNORECASE)
_AJAX_FILE_RE = re.compile(r"(?:ajaxm|ajaxfile)\.php\?file=(\d+)")
_FILE_INPUT_RE = re.compile(r"""name=["']file["']\s+value=["'](\d+)["']""")
_FILE_ANY_RE = re.compile(r"file=(\d+)")
_DISPLAY_SIZE_RE = re.compile(
    r"""(?:文件大小|大小)\s*[:：]\s*([\d.]+)\s*([KMGT]?)(?:i?B)?""", re.IGNORECASE
)
_TITLE_RE = re.compile(r"<title>([^<]*)</title>", re.IGNORECASE)

_MAX_PAGES = 500


# ---------------------------------------------------------------- acw_sc__v2

# 重排位置表：把 arg1 的第 POS[z] 个字符放到第 z 位（1-based），与 LanzouCrypto.POS 逐项一致
_ACW_POS = (
    15, 35, 29, 24, 33, 16, 1, 38, 10, 9, 19, 31, 40, 27, 22, 23, 25, 13, 6, 11,
    39, 18, 20, 8, 14, 21, 32, 26, 2, 30, 7, 4, 17, 5, 3, 28, 34, 37, 12, 36,
)

# 异或掩码（40 位十六进制 = 20 字节）
_ACW_MASK = "3000176000856006061501533003690027800375"


def acw_sc_v2(arg1: str) -> str:
    """LanzouCrypto.acwScV2 的逐行翻译：重排 → 与掩码逐字节异或 → 40 位小写十六进制（20 字节）。

    源码是「对每个源下标 x，找到 POS 里等于 x+1 的位置 z」的逆置换写法；
    它与 `q[z] = arg1[POS[z]-1]` 等价（见 selftest 的等价性断言）。
    注：Kotlin 注释写「20 位十六进制」，但 40 位输入换出 20 字节，实际是 40 个十六进制字符
    （已用已知向量核对；源码注释该处不准确）。
    """
    q = [""] * len(_ACW_POS)
    for x in range(len(arg1)):
        for z in range(len(_ACW_POS)):
            if _ACW_POS[z] == x + 1:
                q[z] = arg1[x]
    u = "".join(q)
    out = []
    i = 0
    while i + 2 <= len(u) and i + 2 <= len(_ACW_MASK):
        a = int(u[i:i + 2], 16)
        b = int(_ACW_MASK[i:i + 2], 16)
        out.append("%02x" % (a ^ b))
        i += 2
    return "".join(out)


_ARG1_RE = re.compile(r"\barg1\s*=\s*'([0-9A-Fa-f]{40})'")


def challenge_cookie(source: str) -> str | None:
    """页面若是 acw_sc__v2 校验页，返回应写入 Cookie 的值；没有 arg1 返回 None。"""
    m = _ARG1_RE.search(source or "")
    return acw_sc_v2(m.group(1)) if m else None


def selftest() -> dict:
    """acw_sc__v2 自测：外部已知向量 + 两种写法等价 + 结构检查。

    已知向量来自公开博客对同一算法的复现（源码里没有给向量）：
    arg1=274E1264B626E35EEB058EECE01149F3496502CE
    → 664c59426b8a81e8e837ca070833106ec6c19310
    """
    vector_arg1 = "274E1264B626E35EEB058EECE01149F3496502CE"
    vector_want = "664c59426b8a81e8e837ca070833106ec6c19310"

    def direct(arg1: str) -> str:  # 正置换写法，用来交叉验证逐行翻译
        q = [""] * len(_ACW_POS)
        for z, pos in enumerate(_ACW_POS):
            if pos - 1 < len(arg1):
                q[z] = arg1[pos - 1]
        u = "".join(q)
        return "".join(
            "%02x" % (int(u[i:i + 2], 16) ^ int(_ACW_MASK[i:i + 2], 16))
            for i in range(0, min(len(u), len(_ACW_MASK)), 2)
        )

    samples = [vector_arg1, "0123456789abcdef0123456789abcdef01234567",
               "F" * 40, "aB3dE9f0123456789ABCDEF0123456789abcdeF1"]
    same = all(acw_sc_v2(s) == direct(s) for s in samples if len(s) == 40)
    values = [acw_sc_v2(s) for s in samples if len(s) == 40]
    return {
        "vector_ok": acw_sc_v2(vector_arg1) == vector_want,
        "vector_arg1": vector_arg1,
        "vector_got": acw_sc_v2(vector_arg1),
        "vector_want": vector_want,
        "formulations_equal": same,
        "length_ok": all(len(v) == 40 for v in values),
        "hex_ok": all(re.fullmatch(r"[0-9a-f]{40}", v) for v in values),
        "challenge_page_parse": challenge_cookie(
            "var arg1='%s';document.cookie='acw_sc__v2='+arg2" % vector_arg1
        ) == vector_want,
        "no_arg1_returns_none": challenge_cookie("<html>正常页面</html>") is None,
    }


# ---------------------------------------------------------------- 小工具

def is_lanzou_host(host: str) -> bool:
    """是否为蓝奏云域名（ilanzou.* 不匹配）。"""
    return bool(host) and bool(_HOST_RE.match(host))


def _normalize_share_url(url: str) -> str:
    """规范为 https、去掉 fragment、去掉结尾斜杠（LanzouConstants.normalizeShareUrl）。"""
    u = (url or "").strip()
    u = re.sub(r"(?i)^http://", "https://", u)
    u = u.split("#", 1)[0]
    return u.rstrip("/")


def _passcode_from_url(url: str) -> str:
    qs = parse_qs(urlparse(url).query)
    for key in ("pwd", "passcode", "password", "p", "code"):
        values = qs.get(key)
        if values and values[0]:
            return values[0]
    return ""


def _absolutize(base: str, target: str) -> str:
    if target.startswith(("http://", "https://")):
        return target
    u = urlparse(base)
    root = f"{u.scheme}://{u.netloc}"
    return root + target if target.startswith("/") else f"{root}/{target}"


def _js_var(html: str, name: str) -> str | None:
    m = re.search(r"""(?:(?:var|let|const)\s+)?%s\s*=\s*['"]([^'"]*)['"]""" % re.escape(name), html)
    return m.group(1) if m else None


def _js_var_raw(html: str, name: str) -> str | None:
    m = re.search(r"""(?:var|let|const)\s+%s\s*=\s*([^;,\n\r]+)""" % re.escape(name), html)
    return m.group(1).strip().strip("'\"") if m else None


def _input_value(html: str, name: str) -> str | None:
    for pattern in (
        r"""<input[^>]*name=["']%s["'][^>]*value=["']([^"']*)["']""",
        r"""<input[^>]*value=["']([^"']*)["'][^>]*name=["']%s["']""",
    ):
        m = re.search(pattern % re.escape(name), html)
        if m:
            return m.group(1)
    return None


def _parse_display_size(text: str) -> int:
    """把「1.5 M」这类展示大小换算成字节。"""
    t = (text or "").strip()
    if not t:
        return 0
    m = re.search(r"([\d.]+)\s*([KMGT]?)", t, re.IGNORECASE)
    if not m:
        return 0
    try:
        value = float(m.group(1))
    except ValueError:
        return 0
    factor = {"K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4}.get(m.group(2).upper(), 1)
    return int(value * factor)


def _extract_title(html: str) -> str:
    m = _TITLE_RE.search(html)
    if m:
        clean = m.group(1).replace(" - 蓝奏云", "").replace("蓝奏云", "").strip()
        if clean and "密码" not in clean:
            return clean
    m = re.search(r"""class=["']n["']>([^<]+)<""", html)
    if m:
        return m.group(1).strip()
    m = re.search(r"""var\s+filename\s*=\s*['"]([^'"]+)['"]""", html)
    return m.group(1) if m else ""


def _resolve_ajax_url(html: str, origin: str, file_id: str, with_pwd: bool) -> str:
    """下载接口 URL：优先 domain1/domain2，其次页面里的绝对 ajaxm/ajaxfile 地址，最后同源。"""
    for name in ("domain1", "domain2"):
        value = _js_var(html, name)
        if value and "/ajax" in value:
            return value
    m = re.search(r"""https?://[^'"\s]+/(?:ajaxm|ajaxfile)\.php\?file=\d+""", html)
    if m:
        return m.group(0)
    return f"{origin}/{'ajaxfile' if with_pwd else 'ajaxm'}.php?file={file_id}"


def _validate_ajax(data: dict) -> None:
    if int(data.get("zt") or 0) == 1:
        return
    inf = str(data.get("inf") or "")
    if "密码" in inf or "提取码" in inf:
        raise FetchError("蓝奏提取码错误，请检查后重新解析")
    if any(k in inf for k in ("不存在", "取消", "过期", "删除")):
        raise FetchError("蓝奏文件已取消分享或不存在")
    if any(k in inf for k in ("频繁", "次数", "稍后")):
        raise FetchError("蓝奏请求过于频繁，请稍后再试")
    raise FetchError("蓝奏解析失败，请确认分享链接和提取码后重试")


def _size_of(resp) -> int:
    content_range = resp.header("Content-Range")
    if content_range:
        tail = content_range.rsplit("/", 1)[-1].strip()
        if tail.isdigit():
            return int(tail)
    length = resp.header("Content-Length")
    if resp.status == 200 and length and length.isdigit():
        return int(length)
    return 0


# ---------------------------------------------------------------- 适配器

class Client:
    """蓝奏云匿名分享：parse() 列目录，direct() 取直链。"""

    platform = "lanzou"
    # 域名族锚在整串开头，ilanzou.com 不会被这条规则吞掉（见模块 docstring 的边界说明）
    patterns = (
        r"(?i)^(?:https?://)?(?:[a-z0-9-]+\.)*(?:lanzou[a-z]?|lan[zs]o[ux])\.(?:com|net|org|cn)(?::\d+)?/",
    )
    verified = False

    def __init__(self) -> None:
        self._jar: dict[str, dict[str, str]] = {}

    # ---- Cookie 罐（按 host 记录 acw_sc__v2 / down_ip） ----

    def _set_cookie(self, host: str, name: str, value: str) -> None:
        if host:
            self._jar.setdefault(host, {})[name] = value

    def _cookie_header(self, host: str) -> str:
        return "; ".join(f"{k}={v}" for k, v in self._jar.get(host, {}).items())

    # ---- HTTP ----

    def _fetch_page(self, url: str, referer: str | None = None) -> str:
        """取分享页：手动跟随跳转（只允许蓝奏域名），遇 acw_sc__v2 校验页算 Cookie 后重放。"""
        current = url
        challenged: set[str] = set()
        for _ in range(8):
            host = urlparse(current).hostname or ""
            headers = {"User-Agent": _UA, "Referer": referer or current}
            cookie = self._cookie_header(host)
            if cookie:
                headers["Cookie"] = cookie
            resp = request(current, headers=headers, follow=False)
            if 300 <= resp.status < 400:
                location = resp.header("Location")
                if not location:
                    raise FetchError("蓝奏页面跳转次数过多，请重新解析")
                nxt = urljoin(current, location)
                next_host = urlparse(nxt).hostname or ""
                if not next_host or not is_lanzou_host(next_host):
                    raise FetchError("蓝奏分享链接无效")
                current = nxt
                continue
            body = resp.text
            if len(body) > 2_000_000:
                raise FetchError("蓝奏分享页面过大或异常")
            challenge = challenge_cookie(body)
            if challenge is not None:
                if host in challenged:
                    raise FetchError("蓝奏需要进一步验证，请在分享页完成验证后重试")
                challenged.add(host)
                self._set_cookie(host, "acw_sc__v2", challenge)
                continue
            if "文件已取消" in body or "不存在" in body:
                raise FetchError("蓝奏文件已取消分享或不存在")
            if "请求过于频繁" in body or "稍后再试" in body:
                raise FetchError("蓝奏请求过于频繁，请稍后再试")
            if resp.status >= 400:
                raise FetchError(f"蓝奏分享页请求失败（HTTP {resp.status}）")
            return body
        raise FetchError("蓝奏页面跳转次数过多，请重新解析")

    def _get_text(self, url: str, referer: str) -> str:
        host = urlparse(url).hostname or ""
        headers = {"User-Agent": _UA, "Referer": referer}
        cookie = self._cookie_header(host)
        if cookie:
            headers["Cookie"] = cookie
        return request(url, headers=headers).text

    def _form_post(self, url: str, fields: list[tuple[str, str]], referer: str, origin: str) -> str:
        host = urlparse(url).hostname or ""
        headers = {
            "User-Agent": _UA,
            "Referer": referer,
            "Origin": origin,
            "X-Requested-With": "XMLHttpRequest",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        }
        cookie = self._cookie_header(host)
        if cookie:
            headers["Cookie"] = cookie
        resp = request(url, method="POST", headers=headers, data=urlencode(fields).encode(), follow=False)
        if resp.status == 429:
            raise FetchError("蓝奏请求过于频繁，请稍后再试")
        body = resp.text
        if len(body) > 4_000_000:
            raise FetchError("蓝奏解析服务返回内容过大，请稍后重试")
        if not (200 <= resp.status < 300) and not body.strip():
            raise FetchError(f"蓝奏解析服务响应异常（HTTP {resp.status}），请稍后重试")
        return body

    def _form_json(self, url: str, fields: list[tuple[str, str]], referer: str, origin: str) -> dict:
        body = self._form_post(url, fields, referer, origin)
        try:
            return json.loads(body)
        except json.JSONDecodeError as e:
            if body.lstrip().startswith("<"):
                raise FetchError("蓝奏返回了验证页面，请稍后重试或在分享页完成验证") from e
            raise FetchError("蓝奏解析服务响应异常，请稍后重试") from e

    # ---- 解析 ----

    def parse(self, url: str) -> ShareInfo:
        share_url = _normalize_share_url(url)
        parsed = urlparse(share_url)
        if not is_lanzou_host(parsed.hostname or ""):
            raise FetchError(f"不是蓝奏云域名：{url}")
        passcode = _passcode_from_url(url)
        html = self._fetch_page(share_url)
        base_url = f"{parsed.scheme}://{parsed.netloc}"
        title = _extract_title(html)

        needs_pwd = (
            "请输入密码" in html
            or 'id="pwbox"' in html
            or "input_password" in html
            or "密码不正确" in html
        )
        is_folder = "filemoreajax" in html or 'class="filemore"' in html or "file_more" in html

        iframe_url = ""
        m = _FRAME_RE.search(html)
        if m:
            iframe_url = _absolutize(base_url, m.group(1))

        file_id = ""
        for pattern in (_AJAX_FILE_RE, _FILE_INPUT_RE, _FILE_ANY_RE):
            m = pattern.search(html)
            if m:
                file_id = m.group(1)
                break

        folder_params: dict[str, str] = {}
        if is_folder:
            lx, t, k = _js_var(html, "lx"), _js_var(html, "t"), _js_var(html, "k")
            fid = _js_var(html, "fid") or parsed.path.rstrip("/").rsplit("/", 1)[-1]
            if lx and t and k:
                folder_params = {"lx": lx, "fid": fid, "t": t, "k": k}

        share_id = parsed.path.strip("/").rsplit("/", 1)[-1] or parsed.path.strip("/")

        if needs_pwd and not passcode:
            raise FetchError("该蓝奏分享需要提取码，请把 ?pwd=<提取码> 一起带上再解析")

        raw = {
            "share_url": share_url,
            "base_url": base_url,
            "html": html,
            "iframe": iframe_url,
            "file_id": file_id,
            "folder_params": folder_params,
            "is_folder": is_folder,
            "needs_pwd": needs_pwd,
        }

        files: list[ShareFile] = []
        if is_folder:
            if not folder_params:
                raise FetchError("蓝奏分享分页参数缺失，请联系分享者或稍后重试")
            files = self._list_folder(raw, passcode)
        else:
            m = _DISPLAY_SIZE_RE.search(html)
            size = _parse_display_size(f"{m.group(1)} {m.group(2)}") if m else 0
            files = [ShareFile(fid=share_id, name=title or share_id, size=size)]

        return ShareInfo(
            platform=self.platform,
            share_id=share_id,
            passcode=passcode,
            title=title or "蓝奏分享",
            files=files,
            raw=raw,
        )

    def _list_folder(self, raw: dict, passcode: str) -> list[ShareFile]:
        params = raw["folder_params"]
        files: list[ShareFile] = []
        seen: set[str] = set()
        page = 1
        retried = 0
        while page <= _MAX_PAGES:
            fields = [
                ("lx", params["lx"]),
                ("fid", params["fid"]),
                ("t", params["t"]),
                ("k", params["k"]),
                ("pwd", passcode or ""),
                ("pg", str(page)),
            ]
            data = self._form_json(f"{raw['base_url']}/filemoreajax.php", fields, raw["share_url"], raw["base_url"])
            zt = int(data.get("zt") or 0)
            if zt == 2:
                break
            if zt == 3:
                raise FetchError("蓝奏提取码错误，请检查后重新解析")
            if zt == 4:
                retried += 1
                if retried > 2:
                    raise FetchError("蓝奏请求过于频繁，请稍后再试")
                time.sleep(0.3)
                continue
            if zt != 1:
                raise FetchError("蓝奏解析失败，请确认分享链接和提取码后重试")
            items = data.get("text") or []
            if not isinstance(items, list) or not items:
                break
            added = 0
            for item in items:
                if not isinstance(item, dict):
                    continue
                fid = str(item.get("id") or "")
                if not fid or fid in seen:
                    continue
                seen.add(fid)
                files.append(
                    ShareFile(
                        fid=fid,
                        name=str(item.get("name_all") or item.get("name") or fid),
                        size=_parse_display_size(str(item.get("size") or "")),
                        extra={"time": item.get("time") or ""},
                    )
                )
                added += 1
            if added == 0:
                raise FetchError("蓝奏分页重复，请重新打开目录")
            page += 1
        return files

    # ---- 直链 ----

    def direct(self, share: ShareInfo, item: ShareFile) -> DirectLink:
        raw = share.raw or {}
        if item.is_dir:
            raise ValueError("目录项没有直链，请先列目录")
        if raw.get("is_folder") and (raw.get("file_id") or "") != item.fid:
            raise NotImplementedError(
                "蓝奏文件夹分享内的单文件直链未实现：上游只按分享页级 file=<id> 取链，"
                "无法定位列表里的某个子文件；请改走网页下载。"
            )

        origin = raw.get("base_url") or ""
        share_url = raw.get("share_url") or ""
        html = raw.get("html") or ""

        iframe_url = raw.get("iframe") or ""
        if iframe_url:
            iframe_host = urlparse(iframe_url).hostname or ""
            if iframe_host and iframe_host != urlparse(share_url).hostname:
                raise FetchError("蓝奏下载页面地址异常，请检查分享链接")
            html = self._fetch_page(iframe_url, referer=share_url)

        file_id = raw.get("file_id") or ""
        if not file_id:
            for pattern in (_AJAX_FILE_RE, _FILE_ANY_RE):
                m = pattern.search(html)
                if m:
                    file_id = m.group(1)
                    break
        if not file_id:
            raise FetchError("蓝奏解析失败，请确认分享链接和提取码后重试")

        with_pwd = bool(share.passcode)
        ajax_url = _resolve_ajax_url(html, origin, file_id, with_pwd)
        sign = _js_var(html, "wp_sign") or _js_var(html, "sign") or _input_value(html, "sign")
        if not sign:
            raise FetchError("蓝奏分享页缺少下载参数，请重新解析")

        fields: list[tuple[str, str]] = [("action", "downprocess"), ("sign", sign)]
        if with_pwd:
            fields += [("p", share.passcode), ("kd", "1")]
        else:
            key = _js_var(html, "ajaxdata") or _js_var(html, "websignkey") or _input_value(html, "websignkey") or ""
            fields += [
                ("signs", _js_var(html, "signs") or key),
                ("websignkey", key),
                ("websign", _js_var(html, "websign") or ""),
                ("kd", _js_var_raw(html, "kdns") or "1"),
                ("ves", "1"),
            ]

        data = self._form_json(ajax_url, fields, share_url, origin)
        _validate_ajax(data)

        dom = str(data.get("dom") or "")
        rel = str(data.get("url") or "")
        node = urlparse(dom)
        if not node.scheme or not node.netloc or not rel or rel.startswith("/") or "://" in rel:
            raise FetchError("蓝奏解析失败，请确认分享链接和提取码后重试")
        jump = f"{node.scheme}://{node.netloc}/file/{rel}"
        final_url, size = self._probe(jump, origin)
        return DirectLink(
            url=final_url,
            headers={"User-Agent": _UA, "Referer": f"{origin}/"},
            size=size or item.size,
        )

    def _probe(self, jump: str, share_origin: str) -> tuple[str, int]:
        """HEAD 探测直链：处理跳转、down_ip Cookie、acw_sc__v2 校验页与「验证并下载」确认页。"""
        url = jump
        confirmed: set[str] = set()
        challenged: set[str] = set()
        visited: set[str] = set()
        for _ in range(8):
            u = urlparse(url)
            host = u.hostname or ""
            if not host:
                raise FetchError("蓝奏下载地址暂时不可用，请稍后重试")
            if url in visited:
                raise FetchError("蓝奏下载地址循环跳转，请重新解析")
            visited.add(url)
            self._set_cookie(host, "down_ip", "1")

            headers = {"User-Agent": _UA, "Referer": f"{share_origin}/"}
            cookie = self._cookie_header(host)
            if cookie:
                headers["Cookie"] = cookie
            resp = request(url, method="HEAD", headers=headers, follow=False)

            if 300 <= resp.status < 400:
                location = resp.header("Location")
                if not location:
                    raise FetchError("蓝奏下载地址暂时不可用，请稍后重试")
                url = urljoin(url, location)
                continue

            if resp.status in (200, 206):
                size = _size_of(resp)
                ctype = (resp.header("Content-Type") or "").lower()
                if "text/html" not in ctype:
                    if size <= 0:
                        size = self._range_size(url, share_origin)
                    return url, size
                body = self._get_text(url, share_origin)
                challenge = challenge_cookie(body)
                if challenge is not None:
                    if host in challenged:
                        raise FetchError("蓝奏需要进一步验证，请在分享页完成验证后重试")
                    challenged.add(host)
                    self._set_cookie(host, "acw_sc__v2", challenge)
                    continue
                if "验证并下载" in body:
                    if host not in confirmed:
                        confirmed.add(host)
                        verified = self._submit_verify(url, body)
                        if verified:
                            url = verified
                            continue
                    raise FetchError("蓝奏需要进一步验证，请在分享页完成验证后重试")
                raise FetchError("蓝奏返回的是验证页面，未创建下载任务，请在分享页完成验证后重试")

            if resp.status in (403, 404, 410):
                raise FetchError("蓝奏下载地址已失效，请稍后重新解析")
            if resp.status == 429:
                raise FetchError("蓝奏下载请求过于频繁，请稍后再试")
            size = self._range_size(url, share_origin)
            if size > 0:
                return url, size
            raise FetchError("蓝奏下载地址暂时不可用，请稍后重试")
        raise FetchError("蓝奏下载地址暂时不可用，请稍后重试")

    def _range_size(self, url: str, share_origin: str) -> int:
        host = urlparse(url).hostname or ""
        headers = {"User-Agent": _UA, "Referer": f"{share_origin}/", "Range": "bytes=0-8191"}
        cookie = self._cookie_header(host)
        if cookie:
            headers["Cookie"] = cookie
        resp = request(url, headers=headers, follow=False)
        return _size_of(resp) if resp.status in (200, 206) else 0

    def _submit_verify(self, node_url: str, html: str) -> str | None:
        """提交「验证并下载」：file/el=2/sign → 新直链；节点页按钮 2 秒后才生效。"""
        data_blocks = re.findall(
            r"""data\s*:\s*\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}""", html, re.DOTALL
        )
        block = next((b for b in data_blocks if "'file'" in b or '"file"' in b), None)
        file_value = None
        if block:
            m = re.search(r"""['"]?file['"]?\s*:\s*['"]([^'"]+)['"]""", block)
            file_value = m.group(1) if m else None
        if not file_value:
            m = re.search(r"""name=["']file["'][^>]*value=["']([^"']+)["']""", html)
            file_value = m.group(1) if m else None
        if not file_value:
            return None
        sign = None
        if block:
            m = re.search(r"""['"]?sign['"]?\s*:\s*['"]([^'"]+)['"]""", block)
            sign = m.group(1) if m else None
        sign = sign or _js_var(html, "sign") or _input_value(html, "sign")
        if not sign:
            return None

        u = urlparse(node_url)
        origin = f"{u.scheme}://{u.netloc}"
        ajax_url = urljoin(node_url, "ajax.php")
        time.sleep(2)  # 与上游一致：节点页 2 秒后才显示按钮
        data = self._form_json(
            ajax_url,
            [("file", file_value), ("el", "2"), ("sign", sign)],
            node_url,
            origin,
        )
        if int(data.get("zt") or 0) != 1 or not data.get("url"):
            message = str(data.get("url") or "")
            raise FetchError(message or "蓝奏需要进一步验证，请在分享页完成验证后重试")
        target = str(data["url"])
        if target == "?SignError":
            raise FetchError("蓝奏下载验证已过期，请重新解析")
        return urljoin(node_url, target)


platform = Client.platform
patterns = Client.patterns
verified = False
client = Client()


if __name__ == "__main__":
    print(json.dumps(selftest(), ensure_ascii=False, indent=1))
