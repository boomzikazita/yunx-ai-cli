"""从已登录的浏览器 profile 导出小红书 cookie 到 YUNX_AI_HOME/xhs_cookie.txt。

必须用带 playwright 的解释器跑（本机：/home/boom/.dsh/tools/browser-venv/bin/python）：
    python cookie_export.py --profile ~/.dsh/im/xhs_profile
"""

from __future__ import annotations

import argparse
import os
import shutil
import tempfile
from pathlib import Path

from yunx_ai.core import HOME


def _ensure_browsers() -> None:
    """没设 PLAYWRIGHT_BROWSERS_PATH 时，自动找本机已有的 Chromium 目录。"""
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return
    for cand in (
        Path.home() / ".dsh" / "tools" / "ms-playwright",
        Path(__file__).resolve().parents[2] / ".research" / "pw-browsers",
    ):
        if cand.is_dir():
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(cand)
            return


def export(profile: Path) -> str:
    _ensure_browsers()
    from playwright.sync_api import sync_playwright  # 延迟导入：只有本模块需要

    work = Path(tempfile.mkdtemp(prefix="xhs-prof-"))
    dst = work / "profile"
    shutil.copytree(profile, dst)
    for junk in dst.glob("Singleton*"):
        junk.unlink(missing_ok=True)
    try:
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                str(dst), headless=True, args=["--no-sandbox"],
                user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
                locale="zh-CN",
            )
            cookies = [c for c in ctx.cookies() if "xiaohongshu" in c.get("domain", "")]
            ctx.close()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not cookies:
        raise SystemExit("profile 里没有小红书 cookie（先在浏览器里登录小红书）")
    header = "; ".join(f'{c["name"]}={c["value"]}' for c in cookies)
    target = HOME / "xhs_cookie.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(header, encoding="utf-8")
    target.chmod(0o600)
    return f"已写入 {target}（{len(cookies)} 条 cookie）"


def main() -> None:
    ap = argparse.ArgumentParser(description="从浏览器 profile 导出小红书 cookie")
    ap.add_argument("--profile", default=os.path.expanduser("~/.dsh/im/xhs_profile"))
    args = ap.parse_args()
    print(export(Path(args.profile).expanduser()))


if __name__ == "__main__":
    main()