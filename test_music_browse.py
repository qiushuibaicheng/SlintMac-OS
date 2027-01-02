"""Exercise the music panel with synthetic, in-memory catalogs only."""
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import music_panel
from music_catalog import Directory, Entry
from music_player import Snapshot


class MusicBrowseTests(unittest.TestCase):
    def setUp(self):
        self.a = SimpleNamespace(volume=40, muted=False, music_open=True, song_adding=False,
                                 song_offset=0, ip_text="", wg_ip_text="")
        self.image = Mock()
        self.p = Mock()
        with patch.object(music_panel, "MusicPlayer", return_value=self.p):
            self.ui = music_panel.Panel(self.a, SimpleNamespace(ListModel=list, Image=self.image))

    def load(self, tracks=(), entries=(), **state):
        s = Snapshot(tracks=tracks, directory=Directory(tracks, entries), **state)
        self.p.snapshot.return_value = s
        self.ui.poll(0)
        return s

    def assert_only_browsed(self):
        self.assertEqual([name for name, _, _ in self.p.mock_calls if name != "snapshot"], [])

    def test_empty_start_refresh_and_search_do_not_load_samples(self):
        import music_discovery

        def inline(target, args=(), **kwargs):
            return SimpleNamespace(start=lambda:target(*args))

        self.load()
        with patch("music_online._PUBLIC") as samples, patch("lx_personal.active", return_value=None), \
                patch("music_player._scan", return_value=()), \
                patch.object(music_discovery.threading, "Thread", inline), \
                patch("music_finder.fetch", return_value=(("示例组", "示例曲", "", 180),)) as fetch:
            self.ui.action("catalog", 2)
            self.ui.poll(1)
            self.assertEqual(self.a.song_titles, [])
            for action in ("refresh", "available", "public"):
                self.ui.action(action, 0)
                self.ui.poll(self.ui.next_poll + 1)
                self.assertEqual(self.a.song_hits, 0)
            self.ui.action("scope", 2)
            self.ui.search("示例曲", False)
            fetch.assert_not_called()
            self.ui.action("find", 0)
            self.ui.poll(self.ui.next_poll + 1)
            fetch.assert_called_once()
            self.assertEqual(fetch.call_args.args[:2], ("kw", "示例曲"))
            self.assertEqual(self.a.song_titles, ["示例组 - 示例曲"])
            samples.read_text.assert_not_called()
            self.p.play_results.assert_not_called()

    def test_phone_and_touch_search_never_start_or_connect(self):
        self.load(("样本甲", "样本乙"), (Entry("样本乙", "云舟"),))
        self.ui.phone(dict(action="type", text="云舟\n", enter=True))
        self.ui.phone(dict(key="Return"))
        self.ui.phone(dict(action="type", text="https://invalid.example/list?key=test"))
        self.assertEqual((self.a.song_query, self.a.song_titles), ("云舟", ["样本乙"]))
        self.assertEqual(self.ui.draft, "")
        self.ui.phone(dict(key="BackSpace"))
        self.assertEqual(self.a.song_query, "云")
        self.ui.phone(dict(key="clear"))
        for k in "YZX":
            self.ui.action("key", ord(k))
        self.assertTrue(self.a.song_typing)
        self.assertEqual(self.a.song_hits, 0)
        self.ui.action("play", 0)
        self.ui.action("key", -1)
        self.ui.action("key", -3)
        self.assertFalse(self.a.song_typing)
        self.assertEqual((self.a.song_query, self.a.song_refs), ("yz", [1]))
        self.ui.action("key", -2)
        self.assertEqual(self.a.song_refs, [0, 1])
        self.assert_only_browsed()

    def test_filtered_pages_clamp_and_map_to_original_queue(self):
        tracks = tuple(("样本" if i % 2 else "其他") + str(i) for i in range(35))
        self.load(tracks)
        self.ui.search("样本", False)
        self.assertEqual((self.a.song_count, self.a.song_hits), (35, 17))
        for step, offset in ((-1, 0), (1, 8), (1, 16), (1, 16)):
            self.ui.action("page", step)
            self.assertEqual(self.a.song_offset, offset)
        self.assertEqual((self.a.song_titles, self.a.song_refs), (["样本33"], [33]))
        for stale in (-1, 0, 15, 17, 33):
            self.ui.action("play", stale)
        self.assert_only_browsed()
        self.ui.action("play", 16)
        self.p.set_order.assert_called_once_with(tuple(range(1, 35, 2)))
        self.p.play.assert_called_once_with(33)
        self.assertTrue(self.a.song_scene)
        self.ui.action("library", 0)
        self.ui.search("样本33", True)
        self.assertEqual(self.a.song_offset, 0)
        self.assertEqual(self.a.song_refs, [33])

    def test_catalog_switch_keeps_filter_and_skips_unavailable_tracks(self):
        rows = (Entry("甲", "别组"), Entry("丙", "测试组"), Entry("缺音频", "测试组"),
                Entry("乙", "测试组"))
        self.load(("乙", "丙", "甲"), rows)
        self.ui.search("测试组", True)
        self.assertEqual(self.a.song_refs, [0, 1])
        self.ui.action("catalog", 1)
        self.assertEqual((self.a.song_lx_count, self.a.song_hits), (4, 3))
        self.assertEqual(self.a.song_titles, [e.label for e in rows[1:]])
        self.assertEqual(self.a.song_refs, [1, -1, 0])
        self.ui.action("play", 1)
        self.assertEqual(self.a.song_card_title, "缺音频")
        self.ui.action("dismiss-card", 0)
        self.assertFalse(self.a.song_card)
        self.assert_only_browsed()
        self.ui.action("play", 0)
        self.p.set_order.assert_called_once_with((1, 0))
        self.p.play.assert_called_once_with(1)
        self.ui.action("library", 0)
        self.ui.action("catalog", 0)
        self.assertEqual((self.a.song_query, self.a.song_titles), ("测试组", ["乙", "丙"]))
        self.p.stop.assert_not_called()

    def test_empty_library_hides_imported_index_but_retains_metadata_lookup(self):
        self.load(entries=(Entry("卡片甲", "测试组"),))
        self.assertFalse(self.a.song_lx)
        self.assertEqual(self.a.song_hits,0)
        self.ui.action("catalog",1)
        self.assertTrue(self.a.song_lx)
        self.assertEqual(self.a.song_refs, [-1])
        with patch.object(music_panel, "threading") as threads:
            self.ui.action("play", 0)
            threads.Thread.assert_not_called()
        self.assertTrue(self.a.song_card)
        self.assertFalse(self.a.song_has_photo)
        self.assertEqual((self.a.song_card_title, self.a.song_card_artist), ("卡片甲", "测试组"))
        self.assertNotIn("已匹配", self.a.song_card_note)
        self.ui.phone(dict(action="type", text="忽略"))
        self.ui.action("back", 0)
        self.assertTrue(self.a.music_open)
        self.assertFalse(self.a.song_card)
        self.assertEqual((self.a.song_card_title, self.a.song_query), ("", ""))
        self.assert_only_browsed()

    def test_late_cover_cannot_replace_new_card_or_reappear_after_return(self):
        self.load(entries=(Entry("卡片甲", "测试组", cover="a"),
                           Entry("卡片乙", "测试组", lrc="[00:01]示例", cover="b")))
        self.ui.action("catalog",1)
        # Deliver each decode explicitly, both before and after dismissal.
        with patch.object(music_panel, "threading") as threads, patch("music_art.SIZE", 2), \
                patch.object(Entry, "artwork", side_effect=lambda cancelled: bytes(12)):
            self.ui.action("play", 0)
            first = threads.Thread.call_args.kwargs["target"]
            first()
            self.ui.action("dismiss-card", 0)
            self.ui.action("play", 1)
            second = threads.Thread.call_args.kwargs["target"]
            self.ui.poll(1)
            self.assertEqual(self.a.song_card_title, "卡片乙")
            self.assertIn("歌词", self.a.song_card_note)
            self.assertFalse(self.a.song_has_photo)
            self.image.load_from_array.assert_not_called()
            second()
            self.ui.poll(2)
            self.assertTrue(self.a.song_has_photo)
            self.assertIs(self.a.song_photo, self.image.load_from_array.return_value)
            self.ui.action("back", 0)
            first()
            self.ui.poll(3)
            self.assertFalse(self.a.song_has_photo)
            self.image.load_from_array.assert_called_once()
        self.assert_only_browsed()

    def test_active_track_does_not_interrupt_typing_or_restart_when_selected(self):
        s = self.load(tuple(f"样本{i}" for i in range(12)), index=9, state="playing")
        self.assertEqual(self.a.song_offset, 8)
        self.ui.search("样本", True)
        self.p.snapshot.return_value = replace(s, index=10, state="paused")
        self.ui.poll(1)
        self.assertEqual(self.a.song_offset, 0)
        self.ui.action("page", 1)
        self.ui.action("play", 10)
        self.assertTrue(self.a.song_scene)
        self.assertFalse(self.a.song_typing)
        self.p.play.assert_not_called()
        self.p.toggle.assert_not_called()
        self.ui.action("library", 0)
        self.assertFalse(self.a.song_scene)
        self.p.stop.assert_not_called()

    def test_rescan_and_equal_named_replacement_invalidate_old_row(self):
        s = self.load(("样本甲", "样本乙"))
        self.ui.search("乙", False)
        self.p.snapshot.return_value = replace(s, scanning=True)
        self.ui.action("play", 0)
        names = tuple(list(s.tracks))
        self.p.snapshot.return_value = Snapshot(tracks=names, directory=Directory(names, ()))
        self.ui.action("play", 0)
        self.assert_only_browsed()
        self.ui.poll(1)
        self.ui.action("play", 0)
        self.p.set_order.assert_called_once_with((1,))
        self.p.play.assert_called_once_with(1)

    def test_catalog_replacement_invalidates_card_even_with_same_empty_tracks(self):
        s = self.load(entries=(Entry("旧卡片", "测试组"),))
        self.ui.action("catalog",1)
        new = Directory(s.tracks, (Entry("新卡片", "测试组"),))
        self.p.snapshot.return_value = replace(s, directory=new)
        self.ui.action("play", 0)
        self.assertFalse(self.a.song_card)
        self.ui.poll(1)
        self.ui.action("play", 0)
        self.assertTrue(self.a.song_card)
        self.assertEqual(self.a.song_card_title, "新卡片")
        self.assert_only_browsed()

    def test_next_label_follows_playback_order_independently_of_current_search(self):
        s = self.load(("甲", "乙", "丙"), state="playing", index=2, order=(2, 0))
        self.assertEqual((self.a.song_lyric, self.a.song_next), ("下一首", "甲"))
        self.ui.search("乙", True)
        self.p.snapshot.return_value = replace(s, position=1.)
        self.ui.poll(1)
        self.assertEqual(self.a.song_next, "甲")
        self.p.snapshot.return_value = replace(s, position=1., order=(2, 1))
        self.ui.poll(2)
        self.assertEqual(self.a.song_next, "乙")
        self.p.snapshot.return_value = replace(s, index=0)
        self.ui.poll(3)
        self.assertEqual((self.a.song_lyric, self.a.song_next), ("", ""))
        self.p.snapshot.return_value = replace(s, index=0, order=None)
        self.ui.poll(4)
        self.assertEqual(self.a.song_next, "乙")
        self.assert_only_browsed()


if __name__ == "__main__":
    unittest.main()
