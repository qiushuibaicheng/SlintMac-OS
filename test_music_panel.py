import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import music_panel
from music_player import Snapshot


class MusicPanelTests(unittest.TestCase):
    def setUp(self):
        self.a = SimpleNamespace(volume=40, muted=False, music_open=True, song_adding=True,
                                 song_offset=0, ip_text="192.168.1.2", wg_ip_text="")
        self.ui = music_panel.Panel(self.a, SimpleNamespace(ListModel=list, Image=object))
        self.ui.player = self.p = Mock()
        self.p.snapshot.return_value = Snapshot()

    def test_scanned_music_form_requires_same_dialog(self):
        ack=self.ui.phone(dict(field="bind",action="type",text="https://example.invalid/list.json"))
        self.assertFalse(ack["ok"])
        self.assertTrue(ack["private"])
        self.assertFalse(self.ui.draft)
        self.a.song_adding=False
        ack=self.ui.phone(dict(field="song",action="type",text="https://example.invalid/clip.wav"))
        self.assertFalse(ack["ok"])
        self.assertEqual(self.a.song_query,"")
        self.a.song_adding=True
        ack=self.ui.phone(dict(field="song",action="type",text="https://example.invalid/clip.wav"))
        self.assertTrue(ack["ok"] and ack["private"])
        self.p.connect.assert_not_called()

    def test_phone_paste_never_connects_or_exposes_path(self):
        link = "https://host.example/private/list.m3u8?token=test"
        self.ui.phone(dict(action="type", text=link, enter=True))
        self.ui.phone(dict(key="Return"))
        self.assertFalse(self.p.mock_calls)
        self.assertEqual(self.a.song_origin,"已收到  ·  host.example")
        self.ui.action("connect",0)
        self.p.connect.assert_called_once_with(link)
        self.p.snapshot.return_value = Snapshot(tracks=("Example",), remote=True)
        self.ui.poll(0)
        self.assertEqual(self.a.song_titles,["Example"])
        self.assertEqual(self.ui.draft,"")
        self.assertFalse(self.a.song_adding)
        self.p.play.assert_not_called()

    def test_close_cancels_request_and_clears_draft(self):
        self.ui.phone(dict(action="type",text="http://192.168.1.2/list.m3u"))
        self.ui.action("connect",0)
        self.ui.action("hide",0)
        self.p.stop.assert_called_once()
        self.assertFalse(self.a.music_open)
        self.assertEqual(self.ui.draft,"")

    def test_unusable_link_never_passed_to_player(self):
        for url in ("file:///etc/passwd","https://user:pass@example.org/a.m3u","test", "https://host/"+"a"*4100):
            self.ui.phone(dict(action="type",text=url))
            self.ui.action("connect",0)
        self.p.connect.assert_not_called()

    def test_paging_ignores_stale_selection(self):
        self.a.song_adding=False
        self.p.snapshot.return_value = Snapshot(tracks=tuple(map(str,range(19))), remote=True)
        self.ui.poll(0)
        self.ui.action("page",1)
        self.ui.action("page",1)
        self.assertEqual(self.a.song_titles,["16","17","18"])
        self.ui.action("play",17)
        self.p.play.assert_called_once_with(17)
        self.p.snapshot.return_value = Snapshot(tracks=("Replacement",))
        self.ui.action("play",0)
        self.p.play.assert_called_once_with(17)
        self.ui.action("hide",0)
        self.p.stop.assert_not_called()

    def test_reopen_preserves_remote_session(self):
        self.a.song_adding=False
        self.p.snapshot.return_value = Snapshot(tracks=("Example",),index=0,state="playing",
                                                remote=True,position=3,duration=12)
        self.ui.action("show",0)
        self.assertEqual(self.a.song_progress,.25)
        self.p.refresh.assert_not_called()
        self.ui.action("stop",0)
        self.p.stop.assert_called_once()


    def test_scene_levels_and_timed_words(self):
        from music_art import Art
        art=Art("Title","Artist",lyrics=((0.0,"First"),(5.0,"Second")))
        def state(t):
            return Snapshot(tracks=("Track",),index=0,state="playing",remote=True,
                            position=t,duration=8,art=art,level=.43)
        self.a.motion=True
        self.a.song_adding=False
        self.p.snapshot.return_value=state(1.)
        self.ui.action("show",0)
        self.assertEqual((self.a.song_title,self.a.song_lyric,self.a.song_next),("Title","First","Second"))
        self.assertTrue(self.a.song_scene)
        self.assertTrue(self.a.song_wave)
        self.p.snapshot.return_value=state(5.1)
        self.ui.poll(6)
        self.assertEqual((self.a.song_lyric,self.a.song_next),("Second",""))
        self.ui.action("library",0)
        self.ui.poll(7)
        self.assertFalse(self.a.song_scene)
        self.assertFalse(self.a.song_wave)
        self.p.stop.assert_not_called()

    def test_mv_choice_is_distinct_from_queue_and_hides_old_seek_targets(self):
        from music_art import Art
        self.a.song_adding = False
        self.p.snapshot.return_value = Snapshot(tracks=("示例",), index=0, state="playing",
            art=Art(lyrics=((0., "一"),(4., "二"))), position=2., duration=12.)
        self.ui.action("scene", 0)
        self.ui.poll(1)
        self.assertTrue(self.a.song_mv and self.a.song_show_lines)
        self.a.song_disc = self.a.song_mv_active = True
        self.ui.action("lyric-seek", 3)
        self.p.seek.assert_not_called()
        self.ui.action("choose-pane", 1)
        self.assertFalse(self.a.song_mv)
        self.assertTrue(self.a.song_show_lines)
        self.a.song_mv_active = False
        self.ui.action("lyric-seek", 3)
        self.p.seek.assert_called_once_with(4.)
        self.ui.action("choose-pane", 0)
        self.assertFalse(self.a.song_show_lines)
        self.ui.action("choose-pane", 2)
        self.assertTrue(self.a.song_mv and self.a.song_show_lines)
        self.ui.action("choose-pane", 1)
        self.a.song_disc = False
        self.ui.action("choose-pane", 2)
        self.assertFalse(self.a.song_mv)
        self.a.song_disc = True
        self.p.snapshot.return_value = Snapshot(tracks=("其他",), index=0, state="playing",
            art=Art(plain=("没有时间码",)), position=2., duration=12.)
        self.ui.poll(2)
        self.ui.action("choose-pane", 2)
        self.assertFalse(self.a.song_mv)
        self.assertEqual(self.a.song_plain_text, "没有时间码")

    def test_only_visible_animated_scene_requests_peaks(self):
        self.p.snapshot.return_value = Snapshot(state="playing", tracks=("Track",), index=0)
        self.ui.action("scene", 0)
        self.ui.poll(1)
        self.ui.poll(2)
        self.p.set_meter.assert_called_once_with(True)
        self.a.motion = False
        self.ui.poll(3)
        self.p.set_meter.assert_called_with(False)
        self.a.motion = True
        self.ui.poll(4)
        self.ui.action("library", 0)
        self.ui.poll(5)
        self.ui.action("scene", 0)
        self.ui.poll(6)
        self.ui.action("hide", 0)
        self.ui.poll(7)
        self.assertEqual([c.args[0] for c in self.p.set_meter.call_args_list],
                         [True, False, True, False, True, False])

    def test_stable_envelope_does_not_rebuild_wave_and_new_track_resets(self):
        self.a.song_scene = True
        loud = Snapshot(state="playing", level=.5)
        quiet = Snapshot(state="playing", level=0)
        self.ui._levels(loud, True)
        for _ in range(93):
            self.ui._levels(quiet, False)
        wave = self.a.song_wave
        for _ in range(100):
            self.ui._levels(quiet, False)
        self.assertIs(self.a.song_wave, wave)
        self.ui._levels(loud, False)
        self.assertNotEqual(self.a.song_wave, wave)
        self.ui._levels(quiet, True)
        self.assertEqual(self.a.song_wave, "")

    def test_discard_late_qr_after_cancel_in_same_network(self):
        old = self.ui.images
        self.ui.action("back", 0)
        with patch.object(music_panel, "threading"):
            self.ui.action("add", 0)
        old.put((self.a.song_phone, object()))
        self.ui.poll(1)
        self.assertFalse(self.a.song_has_qr)
        self.assertTrue(self.ui.images.empty())

    def test_reduced_motion(self):
        self.a.motion=False
        self.p.snapshot.return_value=Snapshot(tracks=("T",),index=0,state="playing",level=.7)
        self.ui.action("show",0)
        self.assertFalse(self.ui.waving)
        self.assertFalse(self.ui._meter_requested)
