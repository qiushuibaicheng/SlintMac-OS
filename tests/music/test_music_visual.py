"""Regressions for the visible player. No actual library, account or decoder."""
import threading
import time
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import music_panel
from music_art import Art
from music_discovery import Browser
from music_finder import prepare
from music_online import Collection
from music_player import Snapshot
from music_visual import Sleeves, MODES


class Visuals(unittest.TestCase):
    def setUp(self):
        self.a = SimpleNamespace(volume=20, muted=True, music_open=True, song_adding=False,
                                 song_offset=0, ip_text="", wg_ip_text="", _state={})
        self.p = Mock()
        self.s = Snapshot(tracks=tuple(f"艺人 - 曲目{i}" for i in range(13)),
                          index=7, state="playing", position=2., duration=70.,
                          art=Art("曲目7", "艺人", lyrics=((1., "甲"), (9., "乙"))))
        self.p.snapshot.return_value = self.s
        with patch.object(music_panel,"MusicPlayer",return_value=self.p):
            self.panel = music_panel.Panel(self.a,SimpleNamespace(ListModel=list,Image=object))
        self.panel.action("scene",0)
        self.panel.poll(1)

    def test_modes_persist_without_restarting_decoder(self):
        for mode in ("repeat","one","shuffle","order"):
            self.panel.action("mode",0)
            self.assertEqual(self.a._state["music_mode"],mode)
            self.assertEqual(self.a.song_mode,MODES[mode])
            self.p.set_mode.assert_called_with(mode)
        self.p.play.assert_not_called()
        self.a._state["music_mode"] = "one"
        with patch.object(music_panel,"MusicPlayer",return_value=self.p):
            music_panel.Panel(self.a,self.panel.slint)
        self.p.set_mode.assert_called_with("one")

    def test_scene_preserves_queue_page_and_user_choice_until_new_track(self):
        self.assertTrue(self.a.song_show_lines)
        self.assertEqual(self.a.song_lines[2],"甲")
        self.panel.action("lyric-seek",3)
        self.p.seek.assert_called_once_with(9.)
        self.panel.action("switch-pane",0)
        self.assertEqual(self.a.song_queue_offset,6)
        self.assertEqual(self.a.song_queue_artists[1],"艺人")
        self.panel.action("queue-page",1)
        self.panel.action("library",0)
        self.panel.poll(2)
        self.panel.action("scene",0)
        self.panel.poll(3)
        self.assertFalse(self.a.song_show_lines)
        self.assertEqual(self.a.song_queue,["曲目12"])
        self.panel.action("queue-pick",0)
        self.p.play.assert_called_once_with(12)
        self.p.snapshot.return_value = replace(self.s,index=12,art=None,order=(12,3))
        self.panel.action("queue-pick",0)
        self.p.play.assert_called_once_with(12)
        self.panel.poll(4)
        self.assertFalse(self.a.song_has_lines)
        self.assertEqual(self.a.song_queue,["曲目12","曲目3"])
        self.assertFalse(self.a.song_embedded)

    def test_browse_other_song_and_reopen_complete_queue(self):
        self.panel.browser = b = Browser(self.panel)
        self.a.song_online = True
        self.p.snapshot.return_value=replace(self.s, remote=True)
        self.panel.search("别的歌",False)
        self.panel.action("catalog",0)
        self.panel.poll(3)
        self.assertEqual(self.a.song_query,"")
        self.assertEqual(self.a.song_hits,len(self.s.tracks))
        self.assertIsNone(b.ticket)

    def test_same_artist_and_title_do_not_highlight_multiple_versions(self):
        self.panel.browser = b = Browser(self.panel)
        self.a.song_online = True
        tracks=tuple(SimpleNamespace(title="艺人 - 曲目",details=("艺人","曲目",album,170))
                     for album in ("专辑一","专辑二"))
        b.library=prepare(Collection("曲库",tracks))
        self.p.snapshot.return_value=replace(self.s, remote=True,index=0)
        self.p.linked_tracks.return_value=(tracks[1],)
        b.rows(0)
        self.assertEqual(self.a.song_active_row,1)

    def test_rapid_changes_only_publish_newest_cover(self):
        sleeves=Sleeves()
        started=threading.Event()
        unblock=threading.Event()
        processed=[]
        def paint(title,*args):
            processed.append(title)
            started.set()
            unblock.wait(2.)
            return title
        with patch("music_theme.theme",paint):
            sleeves.request("first","","","")
            try:
                self.assertTrue(started.wait(2.))
                for i in range(80):
                    sleeves.request(str(i),"","","")
                sleeves.clear()
                sleeves.request("last","","","")
            finally:
                unblock.set()
            until=time.monotonic()+3
            while sleeves._running and time.monotonic()<until:
                time.sleep(.005)
        self.assertEqual(processed,["first","last"])
        self.assertEqual(sleeves.take(),"last")
        self.assertIsNone(sleeves.take())
