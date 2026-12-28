"""Local-only source and touch regressions. No real songs, devices or requests."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

import lx_host
import lx_personal
import lx_store
import music_discovery
import music_finder
import music_folder as folder
import music_library as lib
import music_online
import music_panel
import music_providers as provider
from music_player import Snapshot


SRC = "/**\n * @name Fixture\n */"
ROW = ("海风","星河","海湾",108)
URL = "http://192.168.19.26:8200/music/source.js"
ITEM = lx_store.Item("a"*32,"Fixture","","","",SRC,URL,("kw","wy"),True,folder=True)


class Source(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(lib,"_response",side_effect=AssertionError))

    def test_permission_needs_user_selection_and_expires_on_update(self):
        tmp=self.enterContext(tempfile.TemporaryDirectory())
        store=lx_store.Store(Path(tmp)/"items")
        info=dict(name="Demo",folder=True,platforms=["kw"])
        t=store.put(SRC,info,URL)
        self.assertFalse(t.folder)
        store.select(t.id)
        self.assertFalse(store.active().folder)
        store.select(t.id,folder=store.active())
        approved=store.active()
        self.assertTrue(approved.folder)
        store.put(SRC+" ",info,URL,t.id)
        self.assertFalse(store.active().folder)
        with self.assertRaises(lx_store.StoreError):
            store.select(t.id,folder=approved)
        store.select(t.id,folder=store.active())
        store.select("")
        self.assertFalse(store.list()[0].folder)

    def test_only_explicit_private_directory_is_eligible(self):
        for url in ("","https://example.org/music/file.js","http://localhost/music/s.js",
                    "http://192.168.1.3/s.js",URL+"?key=private",URL.replace("music",".."),
                    URL.replace("music","%2e%2e"),URL.replace("music","dir%2fdata")):
            self.assertIsNone(folder.base(replace(ITEM,url=url)))
        self.assertIsNone(folder.base(replace(ITEM,binding="http://192.168.1.3/a.json")))
        self.assertIsNone(folder.request(replace(ITEM,folder=False),"kw",ROW,21))
        self.assertIsNone(folder.request(ITEM,"kw",ROW,None))
        self.assertIsNone(folder.request(ITEM,"apple",ROW,21))

    def test_no_cross_host_or_path_or_query(self):
        t=folder.request(ITEM,"kw",ROW,321)
        with patch.object(lx_personal,"active",return_value=ITEM) as active, \
                patch.object(lx_host,"run",return_value="./a.flac") as run:
            ready=t.confirm(lambda:False)
            self.assertIsNone(run.call_args.args[2])
            self.assertEqual(run.call_args.args[1]["info"]["musicInfo"]["meta"]["songId"],321)
            self.assertEqual(ready.resolve(lambda:False).ext,"flac")
            run.assert_called_once()
            for bad in (None,"http://192.168.19.26:8201/music/a.mp3","../a.mp3",
                        "https://elsewhere.invalid/a.mp3","/music2/file.mp3","song.js",
                        "./%252e%252e/a.mp3","./%2e%2e/a.mp3","./x.mp3?q=any","//other/x.wav"):
                run.return_value=bad
                with self.assertRaises(lib.LibraryError):
                    t.confirm(lambda:False)
            active.return_value=None
            with self.assertRaises(lib.LibraryError):
                ready.resolve(lambda:False)

    def test_metadata_is_bounded_and_never_a_media_address(self):
        row=dict(SONGNAME="星河",ARTIST="海风",ALBUM="海湾",DURATION="108",MUSICRID="MUSIC_123")
        rows=provider._rows("kw",json.dumps(dict(abslist=[row])).encode())
        self.assertEqual(rows,(ROW,))
        self.assertNotIn("123",repr(rows))
        self.assertEqual(rows.numbers,(123,))
        rows=provider._rows("kw",json.dumps(dict(abslist=[row,dict(row,MUSICRID="MUSIC_222")])).encode())
        self.assertEqual(rows.numbers,(None,))
        self.assertIsNone(provider._number("wy",dict(id="https://example.invalid/track.mp3")))
        self.assertEqual(provider._number("wy",dict(id=234)),234)


class Touch(unittest.TestCase):
    def setUp(self):
        self.a=a=SimpleNamespace(volume=10,muted=True,music_open=True,_state={},
                                  song_adding=False,song_offset=0,ip_text="",wg_ip_text="")
        p=self.p=Mock()
        p.snapshot.return_value=Snapshot()
        with patch.object(music_panel,"MusicPlayer",return_value=p):
            self.panel=music_panel.Panel(a,SimpleNamespace(ListModel=list,Image=object))
        self.panel.browser=self.b=music_discovery.Browser(self.panel)
        a.song_online=True
        tracks = tuple(lib.Track(f"演示 - 片段{i}", f"https://example.invalid/{i}.wav", "wav")
                       for i in range(3))
        self.c = music_finder.prepare(music_online.Collection("示例", tracks, True))
        self.b.library=self.c
        self.b.rows()

    def test_like_persists_only_a_digest_and_next_does_not_interrupt(self):
        self.panel.action("like",2)
        self.assertTrue(self.a.song_likes[2])
        self.assertEqual(len(self.a._state["music_likes"][0]),32)
        self.assertNotIn("http",str(self.a._state))
        self.panel.action("scope",5)
        self.assertEqual(self.a.song_refs,[2])
        self.panel.action("play-next",0)
        self.p.play_next.assert_called_once_with(self.c.tracks[2])
        self.p.play_results.assert_not_called()
        self.panel.action("play",0)
        self.p.play_results.assert_called_once_with((self.c.tracks[2],),0)
        self.assertFalse(self.a.song_scene)
        self.panel.action("like",0)
        self.assertEqual(self.a.song_hits,0)

    def test_direct_request_only_on_tap_stale_reply_never_starts(self):
        self.c.folder=ITEM
        self.panel.search("星河",False)
        self.b.batches["kw"]=provider.Rows({ROW:123})
        self.b.rows()
        self.assertEqual(self.a.song_refs,[-2])
        self.p.play_results.assert_not_called()
        job=[]
        def task(target,**kwargs):
            return SimpleNamespace(start=lambda:job.append(target))
        with patch.object(music_discovery.threading,"Thread",task), \
                patch.object(lx_personal,"active",return_value=ITEM), \
                patch.object(lx_host,"run",return_value="no-file") as js:
            self.panel.action("play",0)
            job.pop()()
            self.b.poll()
            self.assertIn("没有返回",self.a.song_online_note)
            self.p.play_results.assert_not_called()
            js.return_value="./file.ogg"
            self.panel.action("play",0)
            job.pop()()
            self.panel.search("另一首",False)
            self.b.poll()
            self.p.play_results.assert_not_called()
            self.p.stop.assert_not_called()

    def test_more_than_one_queue_does_not_drop_the_selection(self):
        tracks=tuple(lib.Track(str(i),f"https://example.invalid/f{i}.wav","wav")
                     for i in range(1010))
        self.b.library=music_finder.prepare(music_online.Collection("曲库",tracks))
        self.b.rows(1008)
        self.panel.action("play",1009)
        batch,index=self.p.play_results.call_args.args
        self.assertEqual(len(batch),1000)
        self.assertIs(batch[index],tracks[1009])
