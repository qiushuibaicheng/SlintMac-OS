"""Offline tests for mixed search snapshots. No user folders or network."""
import unittest
from unittest.mock import patch

import music_collection
import music_finder
import music_library as lib
import music_online as online
import music_player


def running():
    return False


class CollectionTests(unittest.TestCase):
    def setUp(self):
        self.file = music_player._Track("海风 - 落日.wav", (1, 2, 3, 4))
        self.link = lib.Track("海风 - 落日", "https://example.invalid/live.wav", "wav")
        self.record = online.Listed("海风 - 落日", "https://example.invalid/studio.wav",
                                    "wav", details=("海风", "落日", "海边", 155))
        self.catalog = online.Collection("家庭曲库", (self.record,))
        self.scan = self.enterContext(patch.object(music_player, "_scan", return_value=(self.file,)))
        self.load = self.enterContext(patch.object(online, "load", return_value=self.catalog))

    def test_versions_are_searchable_and_distinct(self):
        duplicate = lib.Track("另一个名字", self.record.url, "wav")
        result = music_collection.load(running, extras=(self.link, duplicate, self.link))
        self.load.assert_called_once_with(running, False)
        self.assertEqual(result.tracks, (self.file, self.record, self.link))
        self.assertIs(result.tracks[0], self.file)
        self.assertEqual(result.index.search("hflr"), (0, 1, 2))
        self.assertEqual(result.index.search("海边"), (1,))
        self.assertFalse(result.warning)
        hits = music_finder.combine(music_finder.prepare(result), "落日", "kw",
                                    {"kw": (("海风", "落日", "", 0),)})
        self.assertEqual(hits[0].index, -1)  # No arbitrary edition for an ambiguous match.

    def test_session_cannot_resurrect_a_disabled_source_or_old_local_file(self):
        old = online.Deferred("旧版本", "wav", "https://example.invalid/dir.m3u", "",
                              object(), "local", "2", None)
        stale = music_player._Track(self.file.name, (9, 8, 7, 6))
        self.scan.return_value = ()
        extras = (old, stale, self.record, online.PublicTrack("旧", self.link.url, "wav"))
        self.assertIs(music_collection.load(running, extras=extras), self.catalog)

    def test_empty_default_keeps_inbox_and_session_without_reviving_samples(self):
        self.load.return_value = empty = online.Collection("我的音乐", ())
        self.assertIs(music_collection.load(running, True, (self.link,)), empty)
        self.load.assert_called_once_with(running, True)
        self.scan.assert_not_called()
        old = online.PublicTrack("旧样本", "https://example.invalid/demo.mp3", "mp3")
        mixed = music_collection.load(running, extras=(self.link, old))
        self.assertFalse(mixed.public)
        self.assertEqual(mixed.tracks, (self.file, self.link))
        self.assertEqual(mixed.index.search("落日"), (0, 1))

    def test_network_failure_keeps_remaining_sources_and_redacts_errors(self):
        self.load.side_effect = OSError("secret")
        result = music_collection.load(running, extras=(self.link,))
        self.assertEqual(result.tracks, (self.file, self.link))
        self.assertIn("在线曲库", result.warning)
        self.assertNotIn("secret", result.warning)
        self.scan.return_value = ()
        self.assertEqual(music_collection.load(running, extras=(self.link,)).tracks, (self.link,))
        self.load.side_effect = lib.LibraryError("连接超时")
        with self.assertRaisesRegex(lib.LibraryError, "连接超时"):
            music_collection.load(running)

    def test_no_box_account_and_unreadable_inbox(self):
        for error in (ModuleNotFoundError(), KeyError()):
            self.scan.side_effect = error
            self.assertIs(music_collection.load(running), self.catalog)
        self.scan.side_effect = PermissionError()
        self.assertIn("本机", music_collection.load(running).warning)

    def test_cancel_does_not_load_catalog_or_publish_partial_results(self):
        with self.assertRaisesRegex(lib.LibraryError, "已取消"):
            music_collection.load(iter((False, True)).__next__)
        self.load.assert_not_called()
        self.load.side_effect = lib.LibraryError("已取消")
        with self.assertRaisesRegex(lib.LibraryError, "已取消"):
            music_collection.load(iter((False, False, True)).__next__)

    def test_combined_index_is_not_truncated_to_play_queue_limit(self):
        self.scan.return_value = tuple(music_player._Track(f"文件{i}.wav", (i,))
                                       for i in range(music_player.LIMIT))
        result = music_collection.load(running, extras=(self.link,))
        self.assertEqual(result.index.search("落日"), (music_player.LIMIT, music_player.LIMIT + 1))


if __name__ == "__main__":
    unittest.main()
