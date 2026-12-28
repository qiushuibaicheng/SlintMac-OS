"""Synthetic catalog and playback metadata only, no on-device files."""
import unittest
from unittest.mock import patch

import music_art
import music_catalog as catalog


ROWS = (catalog.Entry("晴云", "甲队"), catalog.Entry("晴云", "乙队"),
        catalog.Entry("山谷", "远海", "[00:01.50]示例", "fixture"),
        catalog.Entry("Echo", "North"))


class Catalog(unittest.TestCase):
    def test_order_ambiguous_titles_and_first_local_copy(self):
        names = ("晴云", "晴 云 - 乙队", "甲队－晴云", "无匹配", "山谷", "山谷")
        with patch.object(catalog, "saved", return_value=ROWS) as saved:
            directory = catalog.Directory(names)
        saved.assert_called_once_with()
        self.assertEqual(directory.matches, (-1, 1, 0, -1, 2, 2))
        self.assertEqual(directory.audio, (2, 1, 4, -1))
        self.assertEqual(directory.titles, tuple(e.label for e in ROWS))
        duplicate = catalog.Directory(("甲队 - 晴云",), ROWS + ROWS[:1])
        self.assertEqual(duplicate.matches, (-1,))
        self.assertEqual(duplicate.find("", "晴云", "甲队"), -1)

    def test_artist_aliases_keep_local_and_catalog_indexes_separate(self):
        directory = catalog.Directory(("山谷", "晴云", "夜色", "山谷"), ROWS)
        self.assertEqual(directory.local.search("远海"), (0, 3))
        self.assertEqual(directory.local.search("YH 山谷"), (0, 3))
        self.assertEqual(directory.lx.search("远海"), (2,))
        self.assertEqual(directory.local.search("甲队"), ())
        self.assertEqual(directory.lx.search("甲队"), (0,))
        self.assertEqual(directory.local.search("夜色"), (2,))

    def test_complete_tags_take_priority_conflicting_partial_tags_do_not_match(self):
        directory = catalog.Directory((), ROWS)
        self.assertEqual(directory.find("山谷", "ＥＣＨＯ", " north "), 3)
        self.assertEqual(directory.find("未知", "山谷"), 2)
        self.assertEqual(directory.find("山谷", "晴云"), -1)
        self.assertEqual(directory.find("山谷", artist="甲队"), -1)
        self.assertEqual(directory.find("山谷", "山谷", "甲队"), -1)

    def test_supplement_only_fills_missing_fields(self):
        directory = catalog.Directory((), ROWS)
        original = music_art.Art("山谷", "远海", b"embedded", ((3., "原始"),))
        with patch.object(catalog.Entry, "artwork", return_value=b"cached") as image:
            with patch.object(music_art, "parse_lrc", side_effect=AssertionError):
                self.assertEqual(directory.supplement(original, "山谷", lambda: False), original)
            image.assert_not_called()
            filled = directory.supplement(music_art.Art(), "山谷", lambda: False)
            self.assertEqual(filled, music_art.Art("山谷", "远海", b"cached", ((1.5, "示例"),)))
            image.assert_called_once()

    def test_cancellation_and_ambiguous_name_skip_lyrics_and_picture(self):
        directory = catalog.Directory((), ROWS)
        original = music_art.Art()
        with patch.object(catalog.Entry, "artwork", side_effect=AssertionError), \
                patch.object(music_art, "parse_lrc", side_effect=AssertionError):
            self.assertIs(directory.supplement(original, "山谷", lambda: True), original)
            self.assertIs(directory.supplement(original, "晴云", lambda: False), original)
        self.assertEqual(ROWS[2].artwork(lambda: True), b"")

    def test_cache_written_once_and_invalid_file_falls_back(self):
        import os
        import tempfile
        import stat
        from types import SimpleNamespace
        from pathlib import Path
        if not all(hasattr(os, name) for name in ("O_NOFOLLOW", "pread")):
            self.skipTest("Linux file flags")
        fixture = catalog.Entry("样本", "测试", cover="image")
        size = catalog.THUMB * 2
        frame = b"rgb" * (size * size)
        trusted = SimpleNamespace(st_mode=stat.S_IFREG|0o600, st_uid=0, st_nlink=1,
                                  st_size=len(frame)+catalog._THUMB_BYTES)
        with tempfile.TemporaryDirectory() as tmp, patch.object(music_art, "SIZE", size), \
                patch.object(catalog, "CATALOG", os.path.join(tmp, "lx.json")), \
                patch.object(catalog, "saved", return_value=(fixture,)), \
                patch.object(catalog.Entry, "_decode", return_value=frame) as decode:
            self.assertEqual(catalog.prepare_covers(), 1)
            with patch.object(os, "fstat", return_value=trusted):
                self.assertEqual(catalog.prepare_covers(), 0)
                self.assertEqual(fixture.artwork(lambda:False), frame)
                self.assertEqual(fixture._cached(True), b"rgb" * catalog.THUMB**2)
                self.assertEqual(decode.call_count, 1)
                trusted.st_mode |= 4
                self.assertFalse(fixture._cached(True))
                trusted.st_mode &= ~4
                Path(fixture._path).write_bytes(b"bad")
                self.assertFalse(fixture._cached(False))
                self.assertEqual(fixture.artwork(lambda:False), frame)
                self.assertEqual(decode.call_count, 2)

    def test_invalid_rows_oversized_fields_and_unavailable_catalog(self):
        rows = [None, {}, {"title": "https://invalid.example/", "artist": "甲"},
                {"title": " 测试 ", "artist": "甲", "lrc": "x"*131073, "cover": "x"*1398105}]
        self.assertEqual(catalog.entries(rows), (catalog.Entry("测试", "甲"),))
        self.assertEqual(catalog.entries({"bad": 1}), ())
        with patch.object(catalog, "os") as fake:
            fake.open.side_effect = PermissionError
            self.assertEqual(catalog.saved.__wrapped__(), ())
            fake.open.assert_called_once()
            self.assertEqual(catalog.Entry("甲", "乙", cover="%%%").artwork(lambda: False), b"")
            fake.memfd_create.assert_not_called()


if __name__ == "__main__":
    unittest.main()
