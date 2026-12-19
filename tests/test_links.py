"""离线单测：链接识别与纯逻辑（不联网）。用 `python3 -m unittest -v` 跑。"""

from __future__ import annotations

import unittest

from yunx_ai import media, magnet
from yunx_ai.core import safe_name, sanitize_js
from yunx_ai.douyin import detect_target as douyin_target
from yunx_ai.xhs import detect_target as xhs_target, dewatermark


class TestDetect(unittest.TestCase):
    def test_video_platforms(self):
        cases = {
            "https://www.douyin.com/video/7720478050299316554": "douyin",
            "https://v.douyin.com/abcDEF/": "douyin",
            "https://www.xiaohongshu.com/explore/6b1f9f42000000001600850a": "xhs",
            "https://xhslink.com/a/xyz": "xhs",
            "https://www.bilibili.com/video/BV1GJ411x7h7": "bilibili",
            "https://b23.tv/abcdEF": "bilibili",
            "https://v.kuaishou.com/abcd": "kuaishou",
            "https://weibo.com/tv/show/1034:4900000000000000": "weibo",
            "https://www.acfun.cn/v/ac123456": "acfun",
            "https://www.pixiv.net/artworks/153377584": "pixiv",
        }
        for url, platform in cases.items():
            self.assertEqual(media.detect(url), platform, url)

    def test_unknown(self):
        with self.assertRaises(ValueError):
            media.detect("https://example.com/x")

    def test_douyin_target(self):
        kind, aweme_id = douyin_target("https://www.douyin.com/video/7720478050299316554")
        self.assertEqual((kind, aweme_id), ("video", "7720478050299316554"))
        _, aweme2 = douyin_target("7720478050299316554")
        self.assertEqual(aweme2, "7720478050299316554")

    def test_xhs_target(self):
        note_id, query = xhs_target(
            "https://www.xiaohongshu.com/explore/6b1f9f42000000001600850a?xsec_token=ABC&xsec_source=pc_feed"
        )
        self.assertEqual(note_id, "6b1f9f42000000001600850a")
        self.assertIn("xsec_token=ABC", query)


class TestHelpers(unittest.TestCase):
    def test_dewatermark(self):
        raw = "http://sns-webpic-qc.xhscdn.com/20261219/abc/notes_pre_post/1040g3k8!nd_dft_wlteh_webp_3"
        self.assertEqual(
            dewatermark(raw),
            "https://sns-img-bd.xhscdn.com/notes_pre_post/1040g3k8",
        )

    def test_sanitize_js(self):
        text = '{"a":undefined,"b":new Map([]),"c":new Set([]),"d":NaN}'
        self.assertIn("null", sanitize_js(text))
        self.assertIn('"b":{}', sanitize_js(text))

    def test_safe_name(self):
        self.assertEqual(safe_name('a/b:c*?"<>|'), "a b c")
        self.assertEqual(safe_name("", 10), "untitled")


class TestMagnet(unittest.TestCase):
    def test_detect(self):
        self.assertEqual(magnet.detect("magnet:?xt=urn:btih:abc"), "magnet")
        self.assertEqual(magnet.detect("ed2k://|file|x|1|hash|/"), "ed2k")
        self.assertIsNone(magnet.detect("https://example.com/a.mp4"))


if __name__ == "__main__":
    unittest.main()

class TestNetdiskRouting(unittest.TestCase):
    """十个网盘的分享链接分派（离线，不联网）。"""

    SAMPLES = {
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

    def test_routing(self):
        from yunx_ai import netdisk

        for url, expect in self.SAMPLES.items():
            mod = netdisk.detect(url)
            self.assertIsNotNone(mod, url)
            self.assertEqual(mod.platform, expect, url)
            self.assertTrue(callable(getattr(mod.client, "parse", None)), expect)
            self.assertTrue(callable(getattr(mod.client, "direct", None)), expect)
