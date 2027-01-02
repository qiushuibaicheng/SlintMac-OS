"""Offline reading and timing checks. Only synthetic text and mocked audio."""
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from music_art import Art
from music_panel import Panel
from music_player import Snapshot
import music_stage


PLAIN = tuple(f"排版测试 {i}" for i in range(1, 15))


class Reading(unittest.TestCase):
    def setUp(self):
        self.a = SimpleNamespace(volume=10, muted=True, music_open=True, song_adding=False,
                                 song_offset=0, ip_text="", wg_ip_text="", motion=True,
                                 song_disc=False, song_masks=False, _state={})
        self.p = Mock()
        self.s = Snapshot(tracks=("甲 - 合成页", "乙 - 第二页"), index=0, state="playing",
                          position=3., duration=80., art=Art(plain=PLAIN))
        self.p.snapshot.return_value = self.s
        self.models = Mock(side_effect=list)
        with patch("music_panel.MusicPlayer", return_value=self.p):
            self.panel = Panel(self.a, SimpleNamespace(ListModel=self.models, Image=object))
        self.panel.action("scene", 0)
        self.panel.poll(0)
        self.models.reset_mock()

    def show(self, **fields):
        self.p.snapshot.return_value = self.s = replace(self.s, **fields)
        self.panel.poll(self.panel.next_poll)

    def turn(self, direction):
        self.panel.action("plain-page", direction)

    def test_bounded_pages_and_no_seek_or_active_line(self):
        a = self.a
        self.assertTrue(a.song_has_lines and a.song_show_lines)
        self.assertEqual((a.song_plain_page, a.song_plain_pages), (1, 3))
        self.assertEqual(a.song_plain_text, "\n\n".join(PLAIN[:6]))
        self.assertFalse(a.song_lines)
        self.assertIsNone(self.panel._lyric_key)
        self.turn(-1)
        self.turn(3)
        self.assertEqual(a.song_plain_page, 1)
        self.turn(1)
        self.assertEqual(a.song_plain_text, "\n\n".join(PLAIN[6:12]))
        self.turn(1)
        self.turn(1)
        self.assertEqual(a.song_plain_text, "\n\n".join(PLAIN[12:]))
        self.turn(-1)
        self.assertEqual(a.song_plain_page, 2)
        self.panel.action("lyric-seek", 2)
        self.p.seek.assert_not_called()
        self.models.assert_not_called()

    def test_position_changes_do_not_repaginate_or_prepare_native_masks(self):
        self.turn(1)
        page = self.a.song_plain_text
        with patch.object(self.panel._record, "update") as stage:
            for n in range(1, 501):
                self.show(position=n/10)
            self.assertEqual(stage.call_count, 500)
            self.assertTrue(all(c.args[3:5] == (None, ()) for c in stage.call_args_list))
        self.assertIs(self.a.song_plain_text, page)
        self.models.assert_not_called()
        self.show(art=replace(self.s.art, cover=b"test-cover"))
        self.assertIs(self.a.song_plain_text, page)
        self.assertEqual(self.a.song_plain_page, 2)
        self.models.assert_not_called()

    def test_queue_hides_words_and_resets_on_track_change_or_close(self):
        self.turn(1)
        self.panel.action("switch-pane", 0)
        self.assertFalse(self.a.song_show_lines)
        self.assertEqual(self.a.song_plain_text, "")
        self.turn(1)
        self.panel.action("switch-pane", 0)
        self.assertEqual(self.a.song_plain_text, "\n\n".join(PLAIN[6:12]))
        self.p.snapshot.return_value = replace(self.s, index=1)
        self.turn(1)
        self.assertEqual(self.a.song_plain_page, 2)
        self.show(index=1, art=Art(plain=("新文本",)))
        self.assertEqual((self.a.song_plain_page, self.a.song_plain_pages), (1, 1))
        self.assertEqual(self.a.song_plain_text, "新文本")
        self.panel.focus(False)
        self.assertFalse(self.panel._plain or self.a.song_plain_text or self.a.song_has_lines)
        self.panel.focus(True)
        self.assertEqual(self.a.song_plain_text, "新文本")
        self.show(art=None)
        self.assertFalse(self.a.song_plain_text or self.a.song_has_lines or self.a.song_show_lines)
        self.assertEqual((self.a.song_plain_page, self.a.song_plain_pages), (0, 0))

    def test_late_timed_lines_take_priority_and_queue_choice_survives_refresh(self):
        self.turn(1)
        self.panel.action("switch-pane", 0)
        self.show(art=Art(plain=PLAIN, lyrics=((1., "同步甲"), (6., "同步乙"))))
        self.assertFalse(self.a.song_show_lines)
        self.assertEqual(self.a.song_plain_text, "")
        self.assertEqual(self.a.song_plain_pages, 0)
        self.panel.action("switch-pane", 0)
        self.assertEqual(self.a.song_lines[2], "同步甲")
        self.panel.action("lyric-seek", 3)
        self.p.seek.assert_called_once_with(6.)
        self.turn(1)
        self.assertFalse(self.a.song_plain_text)
        self.show(art=Art(plain=PLAIN))
        self.assertIsNone(self.panel._lyric_key)
        self.assertFalse(self.a.song_lines)
        self.assertEqual(self.a.song_plain_page, 1)
        self.assertEqual(self.a.song_plain_text, "\n\n".join(PLAIN[:6]))

    def test_native_disc_keeps_running_and_stale_masks_are_cleared_once(self):
        stage = self.panel._record
        self.a._desk = SimpleNamespace(overlay=SimpleNamespace(channel=object(), record_ready=True))
        self.a.record_allowed = True
        self.panel._texture = object()
        with patch.object(stage, "_send", return_value=True) as send, \
                patch.object(stage.masks, "request") as request:
            self.show(position=6.)
            self.assertTrue(self.a.song_disc)
            stage.visible = self.a.song_masks = True
            stage.line = stage.masks.key = (1, 2)
            self.turn(1)
            self.show(position=7.)
            self.show(position=8.)
            self.assertTrue(self.a.song_disc)
            self.assertFalse(self.a.song_masks)
            self.assertIsNone(stage.line)
            self.assertIsNone(stage.masks.key)
            self.assertEqual([c.args[0] for c in send.call_args_list], [music_stage.RECORD, music_stage.CLEAR])
            request.assert_not_called()

    def test_long_page_keeps_every_character_without_publishing_the_whole_text(self):
        lines = tuple(f"{i} " + "测" * 235 for i in range(800))
        self.show(art=Art(plain=lines))
        self.assertEqual(self.a.song_plain_pages, 134)
        self.assertEqual(self.a.song_plain_text.split("\n\n"), list(lines[:6]))
        self.turn(1)
        self.assertEqual(self.a.song_plain_text.split("\n\n"), list(lines[6:12]))


if __name__ == "__main__":
    unittest.main()
