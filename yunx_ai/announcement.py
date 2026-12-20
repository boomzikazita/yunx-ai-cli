"""应用内公告（只读）。

接口来自上游 AnnouncementApi：公开列表 `/api/v1/announcements?page=&pageSize=`（不含正文），
详情 `/api/v1/announcements/{id}`（会让 viewCount +1，属预期）。
请求头带 `X-Client-Platform: desktop`，否则服务端只返回手机端公告。
"""

from __future__ import annotations

import json

from .core import UA_CHROME, FetchError, fetch_text

BASE_URL = "http://yunx.cyqawa.os.kg"
HEADERS = {"User-Agent": UA_CHROME, "X-Client-Platform": "desktop", "Accept": "application/json"}


def _get(path: str) -> dict:
    resp = fetch_text(BASE_URL + path, headers=HEADERS)
    try:
        return json.loads(resp.text)
    except json.JSONDecodeError as e:
        raise FetchError(f"公告接口返回不是 JSON：{e}") from e


def list_items(page: int = 1, page_size: int = 20) -> list[dict]:
    data = _get(f"/api/v1/announcements?page={page}&pageSize={page_size}")
    if data.get("success") is False:
        raise FetchError(f"公告接口报错：{data.get('message')}")
    payload = data.get("data") or data
    items = payload.get("list") or payload.get("items") or payload.get("records") or []
    out = []
    for it in items:
        out.append({
            "id": it.get("id"),
            "title": it.get("title") or "",
            "created_at": it.get("createdAt") or it.get("created_at") or "",
            "platform": it.get("platform") or "",
        })
    return out


def detail(item_id) -> dict:
    data = _get(f"/api/v1/announcements/{item_id}")
    payload = data.get("data") or data
    return {
        "id": payload.get("id", item_id),
        "title": payload.get("title") or "",
        "content": payload.get("content") or "",
        "created_at": payload.get("createdAt") or "",
    }