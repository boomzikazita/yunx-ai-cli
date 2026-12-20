"""离线单测：平台识别、状态库、账号库、CLI 冒烟（不联网）。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

# 必须在导入业务模块之前改数据目录，避免污染真实 ~/.cache/yunx-ai
_TMP = Path(tempfile.mkdtemp(prefix="yunx-cli-test-"))
os.environ["YUNX_AI_HOME"] = str(_TMP)

from click.testing import CliRunner  # noqa: E402

from cli_anything.yunx import cli as cli_mod  # noqa: E402
from cli_anything.yunx.core import accounts, state  # noqa: E402
from yunx_ai import media, netdisk  # noqa: E402


class TestDetect(unittest.TestCase):
    def test_video(self):
        cases = {
            "https://www.douyin.com/video/7720478050299316554": "douyin",
            "https://v.douyin.com/abc/": "douyin",
            "https://www.xiaohongshu.com/explore/6b1f9f42000000001600850a": "xhs",
            "https://www.bilibili.com/video/BV1GJ411x7h7": "bilibili",
            "https://v.kuaishou.com/2Cqr8et": "kuaishou",
            "https://weibo.com/tv/show/1034:5219576057888981": "weibo",
            "https://www.acfun.cn/v/ac123456": "acfun",
            "https://www.pixiv.net/artworks/153377584": "pixiv",
        }
        for url, expected in cases.items():
            self.assertEqual(media.detect(url), expected, url)

    def test_netdisk(self):
        cases = {
            "https://pan.quark.cn/s/abcdef": "quark",
            "https://drive.uc.cn/s/abc123": "uc",
            "https://pan.xunlei.com/s/VOabc?pwd=1234": "xunlei",
            "https://pan.baidu.com/s/1AbC?pwd=ab12": "baidu",
            "https://yun.139.com/shareweb/#/w/i/abc": "c139",
            "https://www.123pan.com/s/abcd-efgh": "pan123",
            "https://115.com/s/swabcdef": "pan115",
            "https://www.guangyapan.com/s/abc": "guangya",
            "https://wwx.lanzoux.com/iabc": "lanzou",
            "https://www.ilanzou.com/s/abc": "ilanzou",
        }
        for url, expected in cases.items():
            mod = netdisk.detect(url)
            self.assertIsNotNone(mod, url)
            self.assertEqual(mod.platform, expected, url)
            self.assertTrue(callable(mod.client.parse))


class TestState(unittest.TestCase):
    def setUp(self):
        state.DB_PATH = _TMP / "state-test.db"
        state.DB_PATH.unlink(missing_ok=True)

    def test_settings_defaults_and_set(self):
        self.assertEqual(state.setting_get("max_concurrent_downloads"), "3")
        state.setting_set("max_concurrent_downloads", "5")
        self.assertEqual(state.setting_get("max_concurrent_downloads"), "5")

    def test_task_lifecycle(self):
        tid = state.task_add(platform="douyin", source="u", title="t", kind="video",
                             filename="a.mp4", url="http://x", headers={"User-Agent": "ua"}, out_dir=str(_TMP))
        row = state.task_get(tid)
        self.assertEqual(row["status"], "queued")
        self.assertEqual(row["headers"]["User-Agent"], "ua")
        state.task_update(tid, status="done", size=10)
        self.assertEqual(state.task_get(tid)["status"], "done")
        self.assertEqual(state.task_count("done"), 1)
        self.assertEqual(state.task_clear_done(), 1)

    def test_history_dedupe(self):
        state.setting_set("dedupe_window_seconds", "3600")
        self.assertTrue(state.history_add("douyin", "http://a", "t1"))
        self.assertFalse(state.history_add("douyin", "http://a", "t1"))
        self.assertEqual(len(state.history_list()), 1)

    def test_favorites(self):
        state.favorite_add("http://a", "douyin", "t", "tag1,tag2")
        self.assertEqual(len(state.favorite_list(tag="tag1")), 1)
        self.assertTrue(state.favorite_remove("http://a"))
        self.assertEqual(state.favorite_list(), [])


class TestAccounts(unittest.TestCase):
    def setUp(self):
        accounts.CREDS = _TMP / "creds-test.json"
        accounts.CREDS.unlink(missing_ok=True)

    def test_multi_account(self):
        self.assertEqual(accounts.add("quark", "c1"), 1)
        self.assertTrue(accounts.primary("quark") == "c1")
        self.assertEqual(accounts.add("quark", "c2"), 2)
        self.assertEqual(accounts.primary("quark"), "c1")
        self.assertTrue(accounts.set_primary("quark", 1))
        self.assertEqual(accounts.primary("quark"), "c2")
        self.assertTrue(accounts.remove("quark", 1))
        self.assertEqual(accounts.primary("quark"), "c1")  # 删主自动补位
        self.assertEqual(accounts.platforms(), ["quark"])


class TestCLI(unittest.TestCase):
    def setUp(self):
        state.DB_PATH = _TMP / "state-cli.db"
        state.DB_PATH.unlink(missing_ok=True)

    def test_help_and_platforms(self):
        runner = CliRunner()
        res = runner.invoke(cli_mod.cli, ["--help"])
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertIn("netdisk", res.output)
        res = runner.invoke(cli_mod.cli, ["--json", "platforms"])
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertIn("bilibili", res.output)

    def test_settings_and_tasks(self):
        runner = CliRunner()
        res = runner.invoke(cli_mod.cli, ["settings", "list"])
        self.assertEqual(res.exit_code, 0, res.output)
        res = runner.invoke(cli_mod.cli, ["task", "list"])
        self.assertEqual(res.exit_code, 0, res.output)

    def test_doctor_offline_safe(self):
        # 可能因网络失败但不应崩；只看退出码 ∈ {0}
        runner = CliRunner()
        res = runner.invoke(cli_mod.cli, ["--json", "doctor"])
        self.assertEqual(res.exit_code, 0, res.output)


if __name__ == "__main__":
    unittest.main()

class TestMultiAccountAndMultiSource(unittest.TestCase):
    """C1（轮换取链）/ C2（多源分片）的离线验证：不联网，用桩客户端与桩分片函数。"""

    def setUp(self):
        state.DB_PATH = _TMP / "state-multi.db"
        state.DB_PATH.unlink(missing_ok=True)
        accounts.CREDS = _TMP / "creds-multi.json"
        accounts.CREDS.unlink(missing_ok=True)

    def _fake_mod(self, platform="quark"):
        from types import SimpleNamespace
        from yunx_ai.netdisk.base import cred

        class FakeClient:
            def __init__(self):
                self.used = []

            def direct(self, share, item):
                self.used.append(cred(platform))
                return SimpleNamespace(url=f"http://example/{item.name}", headers={"X": "1"})

        return SimpleNamespace(platform=platform, client=FakeClient())

    def test_rotation(self):
        from types import SimpleNamespace
        from cli_anything.yunx.core import engine
        from yunx_ai.netdisk.base import ShareFile

        accounts.add("quark", "c1")
        accounts.add("quark", "c2")
        mod = self._fake_mod()
        files = [ShareFile(fid=str(i), name=f"f{i}.bin", size=1) for i in range(3)]
        share = SimpleNamespace(share_id="s1", title="t")
        engine.enqueue_netdisk(mod, share, files, str(_TMP), rotate=True)
        self.assertEqual(mod.client.used, ["c1", "c2", "c1"])

    def test_multi_source_task(self):
        from types import SimpleNamespace
        from cli_anything.yunx.core import engine
        from yunx_ai.netdisk.base import ShareFile

        accounts.add("quark", "c1")
        accounts.add("quark", "c2")
        mod = self._fake_mod()
        files = [ShareFile(fid="1", name="a.bin", size=1)]
        share = SimpleNamespace(share_id="s2", title="t")
        ids = engine.enqueue_netdisk(mod, share, files, str(_TMP), multi_source=True)
        task = state.task_get(ids[0])
        self.assertEqual(len(task["extra"]["sources"]), 2)
        self.assertEqual(mod.client.used, ["c1", "c2"])

    def test_download_multi_stripes_chunks(self):
        import hashlib
        from yunx_ai.engine import download as dl

        seen = []

        def fake_fetch(url, headers, start, end, dest, limiter=None, should_stop=None, digest=None):
            seen.append(url)
            data = b"x" * (end - start + 1)
            with open(dest, "ab") as f:
                f.write(data)
            if digest is not None:
                digest["sha256"] = hashlib.sha256(dest.read_bytes()).hexdigest()

        orig_fetch, orig_size = dl._fetch_range, dl._size
        dl._fetch_range, dl._size = fake_fetch, lambda url, headers: 10 * 1024 * 1024
        try:
            dest = _TMP / "multi.bin"
            dest.unlink(missing_ok=True)
            out = dl.download_multi(
                [{"url": "http://a", "headers": {}}, {"url": "http://b", "headers": {}}],
                dest, workers=4, verify=False)
            self.assertEqual(out.stat().st_size, 10 * 1024 * 1024)
            self.assertIn("http://a", seen)
            self.assertIn("http://b", seen)
        finally:
            dl._fetch_range, dl._size = orig_fetch, orig_size
