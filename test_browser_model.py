"""Pure offline checks for browser navigation, the local library and decoder counters."""
import os
from pathlib import Path
import stat
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

from browser_model import Library, allowed, normalize, parse_stats


class AddressTest(unittest.TestCase):
    def test_search_queries_preserve_chinese_and_do_not_inject_parameters(self):
        for text in ("天气预报", "  北京 明天 温度  ", "R&B + 歌词 #1", "今天好吗。", "what is example.org"):
            with self.subTest(text=text):
                result = normalize(text)
                self.assertTrue(allowed(result))
                parts = urlsplit(result)
                self.assertEqual((parts.scheme, parts.netloc, parts.path), ("https", "www.baidu.com", "/s"))
                self.assertEqual(parse_qs(parts.query), {"wd": [text.strip()]})
                self.assertFalse(parts.fragment)

    def test_http_https_lan_and_ipv6(self):
        examples = {
            "  Example.ORG  ": "https://example.org",
            "HTTP://Example.ORG:81/p?x=1#section": "http://example.org:81/p?x=1#section",
            "https://example.org/a b?q=1%2B2": "https://example.org/a%20b?q=1%2B2",
            "localhost": "http://localhost",
            "localhost:8892/": "http://localhost:8892/",
            "nas:8096/web": "http://nas:8096/web",
            "server.local/photos": "http://server.local/photos",
            "127.0.0.1:8000": "http://127.0.0.1:8000",
            "192.168.0.4:8096/web": "http://192.168.0.4:8096/web",
            "[::1]:8000": "http://[::1]:8000",
            "::1": "http://[::1]",
            "https://[fd00:0:0:0:0:0:0:2]:444": "https://[fd00::2]:444",
            "例子.中国/中文": "https://xn--fsqu00a.xn--fiqs8s/%E4%B8%AD%E6%96%87",
        }
        for raw, expected in examples.items():
            with self.subTest(raw=raw):
                self.assertEqual(normalize(raw), expected)
                self.assertTrue(allowed(expected))
                self.assertEqual(normalize(expected), expected)
        self.assertFalse(allowed("example.org"))
        self.assertFalse(allowed("搜索内容"))

    def test_malformed_or_unsafe_navigation_never_falls_through_to_search(self):
        for value in (None, b"hello", "", " ", "javascript:alert(1)", "JaVaScRiPt:1",
                      "vbscript:open()", "file:///etc/passwd", "blob:https://example.org/id",
                      "data:text/html,hi", "about:blank", "ftp://example.org/", "mailto:x@y.test",
                      "//example.org", "http:///no-host", "http:example.org", "https://",
                      "https://name:pass@example.org", "name:pass@example.org", "name@example.org",
                      "https://@example.org", "https://name%40example.org/", "https://bad host/",
                      "https://example.org:", "https://example.org:0", "localhost:99999",
                      "https://a:b", "https://[::1", "https://[::1]junk", "https://127.1",
                      "https://x.test\\@evil.test", "https://a.test/%0d%0A", "https://a.test/\t",
                      "\nhttps://example.org", "foo\x7f", "hello\x00", "a\u202eb", "\ud800",
                      "https://-bad.test/", "https://x..test", "https://a.test/" + "a"*17000):
            with self.subTest(value=value):
                self.assertEqual(normalize(value), "")
                self.assertFalse(allowed(value))


class LibraryTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "library" / "browser.sqlite3"
        self.lib = Library(self.path)
        self.addCleanup(self.lib.close)
        self.first, self.second = "https://example.org/video/1", "https://example.org/video/2"

    def test_history_deduplicates_and_retains_only_300_most_recent_pages(self):
        for i in range(302):
            self.lib.visit(f"第{i}页", f"https://example.org/video/{i}")
        self.lib.visit("第二页", self.second)
        before = self.lib._db.total_changes
        self.lib.visit("第二页", self.second)
        self.assertEqual(self.lib._db.total_changes, before)
        rows = self.lib.history()
        self.assertEqual(len(rows), 300)
        self.assertEqual(rows[0], ("第二页", self.second))
        self.assertEqual(rows[1][0], "第301页")
        self.assertEqual(rows[-1][0], "第3页")
        self.assertNotIn(self.first, [url for _, url in rows])

    def test_bookmarks_persist_independently_of_clearing_and_revisiting(self):
        title = "开源 '); DELETE FROM bookmarks; --"
        self.assertFalse(self.lib.starred(self.first))
        self.assertTrue(self.lib.toggle(title, self.first))
        self.assertTrue(self.lib.toggle("另一个", self.second))
        self.lib.visit("之前的标题", self.second)
        self.lib.visit("刷新后", self.second)
        self.lib.close()
        reopened = Library(self.path)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.history(), [("刷新后", self.second)])
        reopened.clear_history()
        self.assertEqual(reopened.history(), [])
        self.assertEqual(reopened.bookmarks(), [("另一个", self.second), (title, self.first)])
        self.assertTrue(reopened.starred(self.first))
        self.assertFalse(reopened.toggle("删除", self.first))
        self.assertEqual(reopened.bookmarks(), [("另一个", self.second)])
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_unsafe_links_and_account_secrets_are_not_persisted(self):
        for value in ("file:///tmp/private", "javascript:alert(1)", "https://name:private@example.org",
                      self.first + "?access_token=private", self.first + "#id_token=private",
                      self.first + "?%74oken=private", self.first + "?X-Amz-Signature=private",
                      self.first + "?redirect=%2Flogin%3Fcode%3Dprivate", self.first + ";jsessionid=private"):
            self.lib.visit("private", value)
            self.assertFalse(self.lib.toggle("private", value))
            self.assertFalse(self.lib.starred(value))
        self.assertEqual(self.lib.bookmarks(), [])
        self.assertEqual(self.lib.history(), [])
        self.lib.visit("https://example.org/?access_token=private", self.first)
        self.assertEqual(self.lib.history(), [("example.org", self.first)])
        self.assertNotIn(b"private", self.path.read_bytes())

    def test_titles_are_bounded_single_line_and_regular_queries_survive(self):
        search = normalize("code")
        self.lib.visit("Search code", search)
        self.lib.visit(" A  \n B\u202e \x00", self.first)
        self.lib.visit("好"*400, self.second)
        rows = self.lib.history()
        self.assertEqual(rows[1:], [("A B", self.first), ("Search code", search)])
        self.assertLessEqual(len(rows[0][0]), 180)


class DecoderStatsTest(unittest.TestCase):
    def test_av1_software_stats_cannot_claim_hardware_or_direct_frames(self):
        prefix = "1250000 73 1 1920 1080 "
        row = parse_stats(prefix + "0 96 0\n")
        self.assertEqual(row, (1.25, 73, 1, 1920, 1080, 0, 96, 0))
        for counts in ("1 0 0", "5 96 0", "5 96 1", "0 96 1", "0 0 0", "0 -1 0",
                       f"0 {2**64} 0"):
            with self.subTest(counts=counts):
                self.assertIsNone(parse_stats(prefix + counts))

    def test_mixed_and_software_records(self):
        row = parse_stats("10250000 347 264 2560 1440 100 8 72\n")
        self.assertEqual((row.timestamp, row.pid, row.codec), (10.25, 347, 264))
        self.assertEqual((row.width, row.height, row.hw, row.sw, row.direct), (2560, 1440, 100, 8, 72))
        self.assertEqual(parse_stats("91510555 1021 265 1080 1920 0 37 0").sw, 37)

    def test_malformed_and_inconsistent_statistics_are_not_displayed(self):
        good = "10250000 347 264 1920 1080 123 0 98"
        for line in (None, b"1", "", good + " extra", good + "\n" + good,
                     good.replace("264", "266"), good.replace("347", "0"), good.replace("347", "３４７"),
                     good.replace("1920", "1921"), good.replace("1080", "2400"),
                     good.replace("1080", "0"), good.replace("123", "-1"), good.replace("98", "124"),
                     good.replace("123", str(2**64)), "1"*10000):
            with self.subTest(line=line):
                self.assertIsNone(parse_stats(line))


if __name__ == "__main__":
    unittest.main()
