"""端到端探针：抖音固定样例 + 小红书 feed 首条。"""

from __future__ import annotations

import json

from . import media
from .core import FetchError


def run(args) -> int:
    report = {"douyin": None, "xhs": None, "ok": True}
    try:
        target = getattr(args, "douyin_id", None) or "7720478050299316554"
        r = media.resolve(target)
        report["douyin"] = {"ok": True, "id": r["id"], "title": r["title"][:30],
                            "media": [(m["kind"], m.get("size", 0)) for m in r["media"]]}
    except Exception as e:
        report["douyin"] = {"ok": False, "error": str(e)[:160]}
        report["ok"] = False

    try:
        from . import xhs

        link = xhs.first_feed_url()
        r = media.resolve(link)
        report["xhs"] = {"ok": True, "id": r["id"], "title": r["title"][:30],
                         "media": [(m["kind"], m.get("quality", "")) for m in r["media"][:3]]}
    except Exception as e:
        report["xhs"] = {"ok": False, "error": str(e)[:160]}
        report["ok"] = False
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] or getattr(args, "allow_partial", False) else 3