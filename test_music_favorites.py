"""Offline catalog bookmarks. All data, players, handlers and paths are test fixtures."""
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import lx_dispatch
import lx_host
from lx_store import Item
import music_collection
import music_favorites as favorites
import music_finder as finder
import music_folder
import music_library as lib
from music_online import Collection
from music_panel import Panel
from music_player import Snapshot
from music_providers import Rows


ROW = ("海风", "夜航", "录音", 129)
ITEM = Item("a"*32,"测试","","","","// private-script","https://example.invalid/app.js?key=private",
            ("kw","wy"),True)
LOCAL = lib.Track("示例 - 录音", "https://example.invalid/demo.wav?token=private", "wav")


class Bookmarks(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()))/"private"/"songs.json"
        self.load = self.enterContext(patch.object(music_collection,"load"))
        for obj, attr in ((lib,"_response"), (finder,"fetch"), (lx_host,"run")):
            guard = self.enterContext(patch.object(obj,attr,side_effect=AssertionError))
            self.addCleanup(guard.assert_not_called)

    def open(self, tracks=(), resolver=ITEM, folder=None, state=None):
        collection = Collection("模拟曲库",tracks)
        collection.resolver,collection.folder = resolver,folder
        self.load.return_value = collection
        self.player = Mock()
        self.player.snapshot.return_value = Snapshot()
        self.a = SimpleNamespace(volume=0, muted=True, music_open=True, song_adding=False,
                                 song_offset=0, _music_favorite_path=str(self.path),
                                 _state={} if state is None else state)
        with patch("music_panel.MusicPlayer",return_value=self.player):
            self.p = Panel(self.a,SimpleNamespace(ListModel=list,Image=object))
        self.p.action("catalog",2)
        self.b = self.p.browser
        self.addCleanup(self.b.book.flush)
        self.drain()

    def drain(self):
        end = time.monotonic()+2.
        while self.b.ticket:
            self.b.poll()
            if time.monotonic() > end:
                self.fail("browser did not finish")
            time.sleep(.002)

    def search(self, number=27, source="kw", row=ROW):
        self.p.action("scope",0)
        self.p.search(row[1],False)
        batch = Rows({row:number})
        batch.qualities = ((("320k", "private-size", "private-hash"),),)
        self.b.batches = {source:batch}
        self.b.visible = None
        self.b.rows(0)

    def tap(self, action="like", index=0):
        self.p.action(action,index)

    def liked(self):
        self.tap("scope",5)

    def test_search_like_restart_filter_and_single_tap_using_only_catalog_id(self):
        with patch.object(lx_dispatch.Choice, "confirm", autospec=True, return_value=LOCAL) as confirm:
            self.open()
            self.assertIn("已启用",self.a.song_online_note)
            self.search()
            self.tap()
            self.assertEqual(self.a.song_likes,[True])
            self.assertTrue(self.b.book.flush())
            self.player.play_results.assert_not_called()
            self.assertNotIn(ROW[1],repr(self.a._state))
            raw = self.path.read_text("utf8")
            for secret in ("private","example.invalid","//","token="):
                self.assertNotIn(secret,raw)
            if os.name=="posix":
                self.assertEqual(stat.S_IMODE(self.path.stat().st_mode),0o600)
                self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode),0o700)
            self.open()
            self.liked()
            self.assertEqual(self.a.song_names,[ROW[1]])
            self.assertEqual(self.a.song_refs,[-3])
            self.assertEqual(self.a.song_likes,[True])
            self.p.search("空集",False)
            self.assertEqual(self.a.song_hits,0)
            self.p.search("yh",False)
            self.assertEqual(self.a.song_hits,1)
            confirm.assert_not_called()
            self.tap("select-song")
            self.drain()
            confirm.assert_called_once()
            stored = confirm.call_args.args[0].record
            self.assertEqual(stored.song_id,"27")
            self.assertEqual(stored.qualities,(("320k",None,None),))
            self.player.play_results.assert_called_once_with((LOCAL,),0)

    def test_offline_items_can_still_be_read_and_removed(self):
        self.open()
        self.search()
        self.tap()
        self.assertTrue(self.b.book.flush())
        self.open(resolver=None)
        self.assertIn("自定义源",self.a.song_online_note)
        self.liked()
        self.assertEqual(self.a.song_refs,[-1])
        self.tap("select-song")
        self.player.play_results.assert_not_called()
        self.assertIn("暂不可播",self.a.song_online_note)
        self.tap()
        self.assertEqual(self.a.song_hits,0)
        self.assertTrue(self.b.book.flush())
        self.open()
        self.liked()
        self.assertEqual(self.a.song_hits,0)

    def test_metadata_only_keeps_display_without_inventing_a_play_button(self):
        self.open()
        self.search(None,"apple")
        self.tap()
        self.assertTrue(self.b.book.flush())
        self.open()
        self.liked()
        self.assertEqual(self.a.song_names,[ROW[1]])
        self.assertEqual(self.a.song_refs,[-1])
        self.assertEqual(self.a.song_likes,[True])

    def test_legacy_direct_track_mixed_with_new_search_favorites_plays_right_index(self):
        legacy = finder.prepare(Collection("测试",(LOCAL,))).likes[0]
        self.open((LOCAL,),state={"music_likes":[legacy]})
        self.assertEqual(self.a.song_likes,[True])
        self.search()
        self.tap()
        self.assertTrue(self.b.book.flush())
        self.open((LOCAL,))
        self.liked()
        self.assertEqual(self.a.song_refs,[-3,0])
        self.tap("select-song",1)
        self.drain()
        tracks,index = self.player.play_results.call_args.args
        self.assertEqual(index,1)
        self.assertIs(tracks[1],LOCAL)
        self.assertIsInstance(tracks[0],lx_dispatch.Choice)
        self.assertEqual(tracks[0].record.song_id,"27")
        self.tap("like",1)
        self.assertEqual(self.a.song_refs,[-3])
        self.assertEqual(self.a._state["music_likes"],[])

    def test_same_display_labels_with_distinct_ids_do_not_toggle_the_wrong_record(self):
        self.open()
        for number in (41,42):
            self.search(number)
            self.assertEqual(self.a.song_likes,[False])
            self.tap()
        self.assertTrue(self.b.book.flush())
        self.open()
        self.liked()
        self.assertEqual(self.a.song_hits,2)
        with patch.object(lx_dispatch.Choice,"confirm",return_value=LOCAL):
            self.tap("play")
            self.drain()
        self.player.snapshot.return_value = Snapshot(tracks=(LOCAL.title,),state="playing",
                                                      remote=True,index=0)
        self.player.linked_tracks.return_value = (LOCAL,)
        self.b.rows()
        self.assertEqual(self.a.song_active_row,0)
        self.tap("select-song")
        self.player.toggle.assert_called_once()
        self.tap("like",0)
        self.assertEqual(self.a.song_active_row,-1)
        self.assertEqual(self.a.song_hits,1)

    def test_saved_personal_folder_selection_uses_current_binding_only(self):
        item = Item("b"*32,"示例","","","","// test","http://192.168.1.8/files/test.js",
                    ("local",),True,folder=True)
        self.open(resolver=None,folder=item)
        self.search(9)
        self.tap()
        self.assertTrue(self.b.book.flush())
        self.assertNotIn("192.168",self.path.read_text("utf8"))
        self.open(resolver=None,folder=item)
        self.liked()
        self.assertEqual(self.a.song_refs,[-2])
        with patch.object(music_folder.Selection,"confirm",return_value=LOCAL):
            self.tap("play")
            self.drain()
        self.player.play_results.assert_called_once_with((LOCAL,),0)

    def test_unlike_while_resolving_discards_late_completion(self):
        self.open()
        self.search()
        self.tap()
        self.liked()
        with patch.object(lx_dispatch.Choice,"confirm",return_value=LOCAL):
            self.tap("play")
            end = time.monotonic()+2
            while self.b.answers.empty() and time.monotonic()<end:
                time.sleep(.002)
            self.assertFalse(self.b.answers.empty())
            self.tap()
            self.b.poll()
        self.assertFalse(self.b.ticket)
        self.assertEqual(self.a.song_hits,0)
        self.player.play_results.assert_not_called()

    def test_bad_or_private_fields_and_damaged_file_cannot_overwrite_storage(self):
        self.open()
        for unsafe in ("https://example.invalid/test", "token=private", "a?key=private"):
            self.search(8,row=("测试",unsafe,"",100))
            self.tap()
            self.assertEqual(self.a.song_likes,[False])
        self.assertFalse(self.path.exists())
        corrupt = json.dumps({"version":1,"songs":[["kw",True,list(ROW),[]]]})
        self.path.write_text(corrupt,encoding="utf8")
        self.open()
        self.search()
        self.tap()
        self.assertIn("读取失败",self.a.song_online_note)
        self.assertEqual(self.path.read_text("utf8"),corrupt)

    def test_burst_coalesces_writes_and_never_revives_removed_songs(self):
        self.open()
        started, release = threading.Event(), threading.Event()
        write = favorites._write
        def paused(*args):
            started.set()
            release.wait(2)
            write(*args)
        with patch.object(favorites,"_write",side_effect=paused) as writer:
            try:
                self.search()
                self.tap()
                self.assertTrue(started.wait(1))
                self.tap()
                for i in range(12):
                    self.search(i+1,row=("测试",f"测试{i}","",100))
                    self.tap()
            finally:
                release.set()
            self.assertTrue(self.b.book.flush(2))
            self.assertEqual(writer.call_count,2)
        self.open()
        self.liked()
        self.assertEqual(self.a.song_hits,12)
        self.assertEqual(self.a.song_names[0],"测试11")
        self.tap("page",1)
        self.assertEqual(self.a.song_names[-1],"测试0")


if __name__=="__main__":
    unittest.main()
