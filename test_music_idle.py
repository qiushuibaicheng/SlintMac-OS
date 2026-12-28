"""Count Python/UI boundary updates with synthetic playback snapshots only."""
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from music_art import Art
from music_discovery import Browser
from music_finder import prepare
from music_online import Collection
from music_panel import Panel
from music_player import Snapshot


class View(SimpleNamespace):
    def __setattr__(self, name, value):
        if name.startswith("song_"):
            self.writes[name] += 1
        super().__setattr__(name, value)


class IdleTests(unittest.TestCase):
    def setUp(self):
        self.a = View(writes=Counter(), volume=10, muted=True, music_open=True,
                      song_adding=False, song_offset=0, ip_text="", wg_ip_text="",
                      motion=True, _state={})
        self.models = Mock(side_effect=list)
        self.p = Mock()
        self.s = Snapshot(tracks=tuple(f"A - {i}" for i in range(10)), index=0,
                          state="playing", remote=True, position=1., duration=120., level=.3,
                          art=Art(lyrics=((0., "A"), (60., "B"))))
        self.p.snapshot.return_value = self.s
        with patch("music_panel.MusicPlayer", return_value=self.p):
            self.panel = Panel(self.a, SimpleNamespace(ListModel=self.models, Image=object))
        self.panel.action("scene", 0)
        self.panel.poll(0)
        self.a.writes.clear()
        self.models.reset_mock()

    def test_steady_playback_only_updates_progress_time_and_wave(self):
        # Simulate 50 seconds of playback at 20 samples per second.
        for i in range(1, 1001):
            self.p.snapshot.return_value = replace(self.s, position=1+i/20, level=(i%25)/25)
            self.panel.poll(i/20)
        self.assertEqual(set(self.a.writes), {"song_progress", "song_elapsed", "song_wave"})
        self.assertEqual(self.a.writes["song_elapsed"], 50)
        self.assertEqual(self.a.song_elapsed, "0:51")
        self.assertEqual(self.a.song_progress, 51/120)
        self.models.assert_not_called()
        self.p.snapshot.return_value = replace(self.s, position=60.)
        self.panel.poll(60)
        self.assertEqual((self.a.song_lyric, self.a.song_next, self.a.song_lines[2]), ("B", "", "B"))
        self.assertEqual(self.a.writes["song_lyric"], 1)
        self.models.assert_called_once()

    def test_hidden_paused_snapshot_releases_cover_and_queue_immediately(self):
        self.p.snapshot.return_value = replace(self.s, state="paused", art=None)
        self.panel.poll(1)
        self.p.set_meter.assert_called_with(False)
        self.assertFalse(self.a.song_wave)
        self.a.song_cover = cover = object()
        self.a.song_embedded = True
        self.panel._sleeve._ready = object()  # A late job completed just before hide.
        self.panel.action("hide", 0)
        self.assertIsNone(self.panel._sleeve.take())
        self.assertIsNone(self.panel._queue_snapshot)
        self.assertFalse(self.a.song_embedded)
        self.assertIsNot(self.a.song_cover, cover)
        self.a.writes.clear()
        for i in range(2, 122):
            self.panel.poll(i)
        self.assertFalse(self.a.writes)
        self.p.stop.assert_not_called()
        self.panel.action("show", 0)
        self.assertIsNotNone(self.panel._queue_snapshot)
        self.assertEqual(self.a.song_title, "0")

    def test_repeated_snapshot_does_not_shift_wave_and_resume_uses_new_sample(self):
        for i in range(1, 101):
            self.panel.poll(i)
        self.assertFalse(self.a.writes)
        self.p.snapshot.return_value = replace(self.s, state="paused")
        self.panel.poll(101)
        self.assertFalse(self.a.song_wave)
        self.p.snapshot.return_value = self.s
        self.panel.poll(102)
        self.assertTrue(self.a.song_wave)
        self.assertEqual([call.args[0] for call in self.p.set_meter.call_args_list],
                         [True, False, True])

    def test_restore_without_rescan_and_close_from_background(self):
        self.a.song_query = "test"
        for _ in range(50):
            self.panel.focus(False)
            self.assertFalse(self.a.music_open or self.panel._meter_requested)
            self.panel.focus(True)
            self.assertTrue(self.a.music_open and self.panel._meter_requested)
            self.assertEqual(self.a.song_query, "test")
        self.p.refresh.assert_not_called()
        self.p.stop.assert_not_called()
        self.panel.focus(False)
        self.panel.shutdown()
        self.p.close.assert_called_once_with()
        self.assertFalse(self.a.song_scene or self.a.song_playing or self.a.song_query)

    def test_covered_scene_stops_meter_and_resumes(self):
        for overlay in ("finder_open", "mission_open"):
            setattr(self.a,overlay,True)
            self.panel.poll(self.panel.next_poll)
            self.p.set_meter.assert_called_with(False)
            setattr(self.a,overlay,False)
            self.panel.poll(self.panel.next_poll)
            self.p.set_meter.assert_called_with(True)

    def test_fast_skips_drop_old_palette_and_only_paint_started_song(self):
        self.panel.slint.Color = str
        self.a.song_embedded = True
        with patch.object(self.panel._sleeve, "request") as request:
            for index in (1, 2):
                self.panel._sleeve._ready = object()
                self.p.snapshot.return_value = replace(self.s, index=index, state="loading", art=None)
                self.panel.poll(index)
                self.assertIsNone(self.panel._sleeve.take())
                self.assertFalse(self.a.song_embedded)
                self.assertFalse(self.a.song_has_lines)
            request.assert_not_called()
            self.p.snapshot.return_value = replace(self.s, index=2, art=None)
            self.panel.poll(3)
            request.assert_called_once_with("2", "A", b"", "")

    def test_unchanged_queue_pages_update_only_active_indices(self):
        self.p.snapshot.return_value = replace(self.s, index=1)
        self.panel.poll(1)
        self.assertEqual(self.a.song_queue_current, 1)
        self.assertEqual(self.a.writes["song_titles"], 0)
        self.assertEqual(self.a.writes["song_queue"], 0)
        self.p.snapshot.return_value = replace(self.s, index=9)
        self.panel.poll(2)
        self.assertEqual(self.a.song_titles, ["A - 8", "A - 9"])
        self.assertEqual(self.a.song_queue, ["6", "7", "8", "9"])
        self.assertEqual(self.a.song_queue_current, 3)

    def test_browser_reuses_columns_across_status_selection_and_like(self):
        b = self.panel.browser = Browser(self.panel)
        self.a.song_online = True
        tracks = tuple(SimpleNamespace(title=t) for t in self.s.tracks)
        self.p.linked_tracks.return_value = tracks
        b.library = prepare(Collection("Synthetic", tracks))
        b.rows(0)
        self.assertEqual(self.a.song_active_row, 0)
        self.models.reset_mock()
        for _ in range(100):
            b.rows()
        self.p.snapshot.return_value = replace(self.s, index=3)
        b.rows()
        self.assertEqual(self.a.song_active_row, 3)
        self.models.assert_not_called()
        b.act("like", 1)
        self.assertTrue(self.a.song_likes[1])
        self.models.assert_called_once()
        b.rows(8)
        self.assertEqual(self.a.song_names, ["8", "9"])
        self.assertEqual(self.a.song_refs, [8, 9])
        self.assertEqual(self.a.song_active_row, -1)
        self.assertEqual(self.a.song_likes, [False, False])
        b.rows(0)
        self.assertTrue(self.a.song_likes[1])


if __name__ == "__main__":
    unittest.main()
