"""本地状态库：任务 / 历史 / 收藏 / 设置（sqlite）。

设计口径（对齐 YunX 的行为，去掉 GUI 专属部分）：
- 任务：持久化下载任务，状态机 queued/running/done/failed/paused；
- 历史：解析记录，1 小时内同 URL 去重（上游 ResolveViewModel 的口径），默认保留 200 条；
- 收藏：URL + 平台 + 标题 + 标签（逗号分隔），唯一键是 URL；
- 设置：key/value，键名沿用上游 SettingsRepository 的语义（max_concurrent_downloads、threads.<platform> 等）。
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

from yunx_ai.core import HOME

DB_PATH = Path(os.environ.get("YUNX_AI_DB") or (HOME / "state.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT NOT NULL,
  source TEXT NOT NULL,          -- 原始链接
  title TEXT DEFAULT '',
  kind TEXT NOT NULL,            -- video/image/audio/file
  filename TEXT NOT NULL,
  url TEXT NOT NULL,             -- 直链
  headers TEXT DEFAULT '{}',
  out_dir TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued',
  size INTEGER DEFAULT 0,
  downloaded INTEGER DEFAULT 0,
  error TEXT DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  extra TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT NOT NULL,
  url TEXT NOT NULL,
  title TEXT DEFAULT '',
  author TEXT DEFAULT '',
  media_count INTEGER DEFAULT 0,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_history_url ON history(url);
CREATE TABLE IF NOT EXISTS favorites (
  url TEXT PRIMARY KEY,
  platform TEXT NOT NULL,
  title TEXT DEFAULT '',
  tags TEXT DEFAULT '',
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""

DEFAULTS = {
    # 与上游 SettingsRepository 对齐的默认值
    "max_concurrent_downloads": "3",
    "download_threads": "32",
    "history_limit": "200",
    "dedupe_window_seconds": "3600",
    "quality": "auto",
    "out_dir": str(Path.home() / "下载" / "yunx-ai"),
}


KNOWN_KEYS = frozenset({
    "accept_prerelease_update",
    "app_icon_variant",
    "baidu_limit_hint_dismissed",
    "browser_hook_last_save_dir",
    "bt_dht_enabled",
    "bt_trackers",
    "clipboard_link_detection",
    "close_behavior",
    "dark_mode",
    "db_encryption_level",
    "diagnostic_mode",
    "direct_write_multi_thread",
    "direct_write_single_thread",
    "download_buffer_size",
    "download_debug",
    "download_dir_uri",
    "download_engine",
    "download_full_sha256",
    "download_retry_count",
    "download_speed_limit",
    "download_threads",
    "ffmpeg_engine_asked",
    "github_mirror_fastest",
    "github_mirror_prefix",
    "github_mirror_probed_at",
    "home_shortcut_enabled",
    "http2_enabled",
    "ignore_ssl_cert",
    "keep_awake_downloading",
    "max_concurrent_downloads",
    "multi_account_download",
    "multi_source_download",
    "nickname",
    "notification_show_speed",
    "preview_engine",
    "proxy_enabled",
    "proxy_host",
    "proxy_mode",
    "proxy_port",
    "quark_no_save_download",
    "reduce_motion",
    "shutdown_when_downloads_complete",
    "slow_preempt_enabled",
    "slow_preempt_min_age_ms",
    "slow_preempt_min_bps",
    "storage_cache_dir",
    "storage_db_dir",
    "theme_color_mode",
    "theme_seed_color",
    "window_custom_position",
    "window_last_position",
    "window_startup_position",
    "history_limit",
    "dedupe_window_seconds",
    "quality",
    "out_dir",
})


def _conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    try:
        DB_PATH.chmod(0o600)
    except OSError:
        pass
    return conn


# ---------------------------------------------------------------- settings


def setting_get(key: str) -> str:
    with _conn() as c:
        row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else DEFAULTS.get(key, "")


def setting_set(key: str, value: str) -> None:
    with _conn() as c:
        c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, str(value)))


def settings_all() -> dict:
    with _conn() as c:
        rows = c.execute("SELECT key,value FROM settings").fetchall()
    data = dict(DEFAULTS)
    data.update({r["key"]: r["value"] for r in rows})
    return data


# ---------------------------------------------------------------- history


def history_add(platform: str, url: str, title: str = "", author: str = "", media_count: int = 0) -> bool:
    """返回 False 表示命中 1 小时去重（不写新记录）。"""
    window = float(setting_get("dedupe_window_seconds") or 3600)
    now = time.time()
    with _conn() as c:
        row = c.execute("SELECT created_at FROM history WHERE url=? ORDER BY created_at DESC LIMIT 1",
                        (url,)).fetchone()
        if row and now - row["created_at"] < window:
            return False
        c.execute("INSERT INTO history(platform,url,title,author,media_count,created_at) VALUES(?,?,?,?,?,?)",
                  (platform, url, title, author, media_count, now))
        limit = int(setting_get("history_limit") or 200)
        c.execute("DELETE FROM history WHERE id NOT IN (SELECT id FROM history ORDER BY created_at DESC LIMIT ?)",
                  (limit,))
    return True


def history_list(limit: int = 20, keyword: str = "") -> list[dict]:
    sql = "SELECT * FROM history"
    args: list = []
    if keyword:
        sql += " WHERE title LIKE ? OR url LIKE ?"
        args += [f"%{keyword}%", f"%{keyword}%"]
    sql += " ORDER BY created_at DESC LIMIT ?"
    args.append(limit)
    with _conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def history_clear() -> int:
    with _conn() as c:
        cur = c.execute("DELETE FROM history")
    return cur.rowcount


# ---------------------------------------------------------------- favorites


def favorite_add(url: str, platform: str, title: str = "", tags: str = "") -> None:
    with _conn() as c:
        c.execute(
            "INSERT INTO favorites(url,platform,title,tags,created_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(url) DO UPDATE SET title=excluded.title, tags=excluded.tags, platform=excluded.platform",
            (url, platform, title, tags, time.time()),
        )


def favorite_remove(url: str) -> bool:
    with _conn() as c:
        cur = c.execute("DELETE FROM favorites WHERE url=?", (url,))
    return cur.rowcount > 0


def favorite_list(tag: str = "") -> list[dict]:
    sql = "SELECT * FROM favorites"
    args: list = []
    if tag:
        sql += " WHERE tags LIKE ?"
        args.append(f"%{tag}%")
    sql += " ORDER BY created_at DESC"
    with _conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


# ---------------------------------------------------------------- tasks


def task_add(*, platform: str, source: str, title: str, kind: str, filename: str, url: str,
             headers: dict, out_dir: str, size: int = 0, extra: dict | None = None) -> int:
    now = time.time()
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO tasks(platform,source,title,kind,filename,url,headers,out_dir,status,size,"
            "created_at,updated_at,extra) VALUES(?,?,?,?,?,?,?,?,'queued',?,?,?,?)",
            (platform, source, title, kind, filename, url, json.dumps(headers, ensure_ascii=False),
             out_dir, size, now, now, json.dumps(extra or {}, ensure_ascii=False)),
        )
        return int(cur.lastrowid)


def task_update(task_id: int, **fields) -> None:
    if not fields:
        return
    fields["updated_at"] = time.time()
    keys = ", ".join(f"{k}=?" for k in fields)
    with _conn() as c:
        c.execute(f"UPDATE tasks SET {keys} WHERE id=?", (*fields.values(), task_id))


def task_list(status: str = "", limit: int = 50) -> list[dict]:
    sql = "SELECT * FROM tasks"
    args: list = []
    if status:
        sql += " WHERE status=?"
        args.append(status)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    with _conn() as c:
        rows = [dict(r) for r in c.execute(sql, args).fetchall()]
    for r in rows:
        r["headers"] = json.loads(r["headers"] or "{}")
        r["extra"] = json.loads(r["extra"] or "{}")
    return rows


def task_get(task_id: int) -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    data["headers"] = json.loads(data["headers"] or "{}")
    data["extra"] = json.loads(data["extra"] or "{}")
    return data


def task_count(status: str | None = None) -> int:
    with _conn() as c:
        if status:
            row = c.execute("SELECT COUNT(*) n FROM tasks WHERE status=?", (status,)).fetchone()
        else:
            row = c.execute("SELECT COUNT(*) n FROM tasks").fetchone()
    return int(row["n"])


def task_clear_done() -> int:
    with _conn() as c:
        cur = c.execute("DELETE FROM tasks WHERE status IN ('done','failed')")
    return cur.rowcount