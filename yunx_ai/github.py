"""GitHub 链接解析与下载：仓库信息 / 文件直链 / Release 资产 / 分支归档。

不依赖 gh CLI；GITHUB_TOKEN 存在时带上（提高限额）。镜像逻辑不做（保持简单）。
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .core import FetchError, fetch_text, request

API = "https://api.github.com"
_REPO = re.compile(r"github\.com/([^/\s]+)/([^/\s#?]+)")
_BLOB = re.compile(r"github\.com/([^/]+)/([^/]+)/(?:blob|raw)/([^/]+)/(.+)")
_RELEASE = re.compile(r"github\.com/([^/]+)/([^/]+)/releases/download/([^/]+)/(.+)")


def _headers() -> dict:
    h = {"Accept": "application/vnd.github+json", "User-Agent": "yunx-ai"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def _api(path: str) -> dict:
    resp = fetch_text(f"{API}{path}", headers=_headers())
    return json.loads(resp.text)


def resolve(url: str) -> dict:
    """把 GitHub 链接归一成可下载的直链清单。"""
    text = (url or "").strip()

    m = _RELEASE.search(text)
    if m:
        owner, repo, tag, asset = m.groups()
        return {
            "platform": "github", "kind": "release-asset", "id": f"{owner}/{repo}@{tag}",
            "title": asset, "url": text,
            "media": [{"kind": "file", "url": text, "quality": tag, "size": 0,
                       "filename": asset, "headers": {"User-Agent": "yunx-ai"}}],
            "source": "github-direct",
        }

    m = _BLOB.search(text)
    if m:
        owner, repo, branch, path = m.groups()
        raw = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{path}"
        return {
            "platform": "github", "kind": "raw-file", "id": f"{owner}/{repo}/{path}",
            "title": path.rsplit("/", 1)[-1], "url": raw,
            "media": [{"kind": "file", "url": raw, "quality": branch, "size": 0,
                       "filename": path.rsplit("/", 1)[-1], "headers": {"User-Agent": "yunx-ai"}}],
            "source": "github-raw",
        }

    m = _REPO.search(text)
    if not m:
        raise FetchError(f"识别不出 GitHub 链接：{url}")
    owner, repo = m.group(1), m.group(2).removesuffix(".git")
    info = _api(f"/repos/{owner}/{repo}")
    branch = info.get("default_branch") or "main"
    archive = f"https://github.com/{owner}/{repo}/archive/refs/heads/{branch}.zip"
    return {
        "platform": "github", "kind": "repo", "id": f"{owner}/{repo}",
        "title": info.get("full_name") or f"{owner}/{repo}",
        "desc": info.get("description") or "",
        "author": owner,
        "media": [{"kind": "file", "url": archive, "quality": branch, "size": 0,
                   "filename": f"{repo}-{branch}.zip", "headers": {"User-Agent": "yunx-ai"}}],
        "source": "github-api",
        "stars": info.get("stargazers_count"),
    }