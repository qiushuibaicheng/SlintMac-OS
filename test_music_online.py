"""Synthetic script, bounded local inputs and mock-player UI. No external media."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import json
import tempfile
import unittest
from unittest.mock import Mock, patch

import lx_host
import lx_personal
import lx_store
import music_finder as finder
import music_library as lib
import music_online as online
import music_panel
from music_providers import Rows
from music_player import Snapshot


SRC = """/*!
 * @name Personal demo
 * @library ./files/index.json
 */
const {on,send,EVENT_NAMES} = lx
on(EVENT_NAMES.request, async ({action,info}) => {
  if (action !== 'musicUrl') throw Error()
  return './sample-' + info.musicInfo.meta.songId + '.wav'
})
send(EVENT_NAMES.inited, {status:true,sources:{local:{
    name:"demo",type:"music",actions:["musicUrl"],qualitys:[]}}})
"""
ITEM = lx_store.Item("f"*32,"Example","1","","",SRC,
                     "https://files.example/demo/source.js?key=private",("local",),True)
BASE = "https://files.example/demo/files/index.json"
DATA = [{"title":"远海","artist":"松","url":"001.mp3"},
        {"title":"雪夜","artist":"林","id":"12","ext":"wav"}]


def read(data=DATA):
    return online._json_tracks(data,lib.web_url(BASE),"10.0.1.2",ITEM)


class Library(unittest.TestCase):
    def test_checked_urls(self):
        self.assertEqual(online.location(ITEM),BASE)
        for url in ("https://other.invalid/x.json","http://files.example/x.json",
                    "https://files.example:8042/x.json","//10.0.0.1/a.json","file:///x.m3u",
                    "https://files.example/media.flac"):
            self.assertEqual(online.declared(SRC.replace("./files/index.json",url),ITEM.url),"")
        for url in ("../jump.mp3","//other.invalid/song.wav","%2e%2e/x.mp3",
                    "https://files.example/secret.mp3","%252e%252e/x.mp3","file:///song.mp3","a.m3u"):
            with self.subTest(url=url),self.assertRaises(lib.LibraryError):
                read([dict(title="海",url=url)])

    def test_json_index_has_no_media_request(self):
        def send(base,pin,out,*args,**kwargs):
            self.assertEqual(base.geturl(),BASE)
            out.write(json.dumps(DATA).encode())
            return "10.0.1.2"
        with patch.object(lib,"_download",side_effect=send) as fetch,patch.object(lx_host,"run") as run:
            tracks=online.read(BASE,lambda:False,ITEM)
            self.assertEqual(fetch.call_count,1)
            self.assertEqual(tracks[0].url,"https://files.example/demo/files/001.mp3")
            self.assertEqual(tracks[0]._ip,"10.0.1.2")
            self.assertEqual(tracks[1].song_id,"12")
            self.assertNotIn("private",repr(tracks))
            run.assert_not_called()
        for bad in ([], {"tracks":["bad"]},[{"title":"a","source":"kw","id":1,"artist":"b"}],
                    [dict(title="a",id="b",ext="js")],[dict(title="x",url="f.wav")]*1001):
            with self.assertRaises(lib.LibraryError):
                read(bad)

    def test_script_cannot_use_other_origin_or_revoked_source(self):
        deferred = read()[1]
        with patch.object(lx_personal,"active",return_value=ITEM) as active, \
                patch.object(lx_host,"run",return_value="https://elsewhere.invalid/private.wav") as run:
            with self.assertRaises(lib.LibraryError): deferred.resolve(lambda:False)
            self.assertNotIn("private",repr(run.call_args.args[1]))
            run.return_value="./record.wav"
            self.assertEqual(deferred.resolve(lambda:False)._ip,"10.0.1.2")
            run.reset_mock()
            active.return_value=None
            with self.assertRaises(lib.LibraryError):deferred.resolve(lambda:False)
            run.assert_not_called()

    @unittest.skipUnless(lx_host.ENGINE.is_file(),"requires box runtime")
    def test_real_resolver_after_explicit_connection(self):
        self.assertIn("local",lx_host.run(SRC)["platforms"])
        with patch.object(lx_personal,"active",return_value=ITEM):
            track=read()[1].resolve(lambda:False)
            self.assertEqual(track.url,"https://files.example/demo/files/sample-12.wav")

    def test_persistent_data_only_source(self):
        with tempfile.TemporaryDirectory() as root:
            store=lx_store.Store(Path(root)/"test")
            url="https://files.example/my.m3u8?key=private"
            with patch.object(lib,"load",return_value=read()[:1]),patch.object(lx_host,"run") as run:
                code,info=online.inspect_link(url,lambda:False)
                self.assertNotIn("private",code)
                item=store.put(code,info,url)
                store.select(item.id)
                active=store.active()
                self.assertTrue(online.direct(active))
                self.assertEqual(online.location(active),url)
                with self.assertRaises(lx_host.ScriptError):
                    lx_personal.match(active,"","","",lambda:False)
                run.assert_not_called()

    def test_default_and_legacy_fallback_are_empty_without_reading_samples(self):
        with patch.object(online, "_PUBLIC") as samples, \
                patch.object(lib, "_response", side_effect=AssertionError("network")), \
                patch.object(lx_personal, "active", return_value=None) as active:
            for fallback in (False, True):
                collection = online.load(lambda:False, fallback)
                self.assertFalse(collection.public)
                self.assertEqual(collection.tracks, ())
                self.assertEqual(collection.index.search(""), ())
                self.assertEqual(collection.index.search("sydt"), ())
            active.assert_called_once_with()
            samples.read_text.assert_not_called()

    def test_selected_catalog_still_supplies_its_own_tracks(self):
        tracks = read()
        with patch.object(lx_personal, "active", return_value=ITEM), \
                patch.object(online, "read", return_value=tracks) as selected, \
                patch.object(online, "public", side_effect=AssertionError("sample catalog")):
            cancelled = Mock(return_value=False)
            library = online.load(cancelled)
            selected.assert_called_once_with(BASE, cancelled, ITEM)
            self.assertEqual(library.tracks, tracks)
            self.assertIs(library.resolver, ITEM)

    def test_script_and_folder_handle_search_without_sample_tracks(self):
        row = ("演示", "星河", "片段", 123)
        batches = {"kw": Rows({row: 42})}
        script = replace(ITEM, code="/* fixture */", platforms=("kw",))
        folder = replace(script, url="http://192.168.1.2/music/source.js", folder=True)
        with patch.object(online, "_PUBLIC") as samples, \
                patch.object(online, "read", side_effect=AssertionError("unexpected catalog")), \
                patch.object(lx_host, "run", side_effect=AssertionError("unexpected script")):
            for item in (script, folder):
                with self.subTest(folder=item.folder), patch.object(lx_personal, "active", return_value=item):
                    library = finder.prepare(online.load(lambda:False))
                    self.assertEqual(finder.combine(library, "", "all", {}), ())
                    hit, = finder.combine(library, "星河", "all", batches)
                    self.assertEqual(hit.row, row)
                    self.assertIs(hit.candidate.item, item)
            samples.read_text.assert_not_called()

    def test_explicit_public_fixture_is_offline(self):
        # No dependency on the legacy catalog or an actual media URL.
        sample = {"artist": "演示", "title": "深夜电台 Lo-Fi",
                  "url": "https://raw.githubusercontent.com/uncle-sheepsky/duru-ai-cc0-bgm/"
                         + "0" * 40 + "/mp3/fixture.mp3"}
        with patch.object(lib, "_response", side_effect=AssertionError), patch.object(online, "_PUBLIC") as catalog:
            catalog.read_text.return_value = json.dumps([sample])
            collection = online.Collection("公开", online.public(), True)
        self.assertEqual(collection.index.search("sydt"),(0,))
        self.assertIn(0,collection.index.search("lofi"))
        self.assertTrue(all(t.ext=="mp3" for t in collection.tracks))


class Browse(unittest.TestCase):
    def setUp(self):
        self.a = SimpleNamespace(volume=20, muted=False, music_open=True, song_adding=False,
                                 song_offset=0,ip_text="",wg_ip_text="")
        self.player=Mock()
        self.player.snapshot.return_value=Snapshot()
        with patch.object(music_panel,"MusicPlayer",return_value=self.player):
            self.ui=music_panel.Panel(self.a,SimpleNamespace(ListModel=list,Image=object))
        import music_discovery
        self.jobs=[]
        def thread(target,**kwargs):
            return SimpleNamespace(start=lambda:self.jobs.append(target))
        self.enterContext(patch.object(music_discovery.threading,"Thread",thread))
        self.enterContext(patch.object(online,"load",return_value=online.Collection("个人",read())))
        self.ui.action("catalog",2)

    def drain(self):
        for f in self.jobs:
            f()
        self.jobs.clear()
        self.ui.poll(self.ui.next_poll+1)

    def test_phone_input_is_offline_and_tap_freezes_a_queue(self):
        with patch("music_metadata.search") as search:
            self.ui.phone(dict(action="type",text="雪"))
            self.drain()
            self.assertEqual(self.a.song_titles,["林 - 雪夜"])
            self.player.play_results.assert_not_called()
            search.assert_not_called()
            self.ui.action("play",0)
            self.player.play_results.assert_called_once_with(read()[1:],0)
            self.ui.action("library",0)
            self.ui.search("松",True)
            self.assertEqual(self.a.song_titles,["松 - 远海"])
            self.player.play_results.assert_called_once()

    def test_metadata_never_becomes_a_playback_target(self):
        self.drain()
        with patch("music_metadata.search",return_value=(("乙","示例"),)):
            self.ui.search("示例",False)
            self.ui.action("info",0)
            self.drain()
            self.assertEqual(self.a.song_refs,[-1])
            self.ui.action("play",0)
            self.assertIn("资料",self.a.song_online_note)
            self.player.play_results.assert_not_called()
            self.ui.action("info",0)
            self.ui.search("松",False)
            self.drain()
            self.assertEqual(self.a.song_titles,["松 - 远海"])

    def test_artist_and_title_can_match_metadata_even_for_an_alias(self):
        self.drain()
        with patch("music_metadata.search",return_value=(("松","远海"),("另一位","远海"))):
            self.ui.search("alias",False)
            self.ui.action("info",0)
            self.drain()
            self.assertEqual(self.a.song_refs,[0,-1])
            self.ui.action("play",0)
            self.player.play_results.assert_called_once_with(read()[:1],0)

    def test_late_catalog_cannot_replace_a_new_tab(self):
        self.ui.action("catalog",0)
        self.drain()
        self.assertFalse(self.a.song_online)
        self.assertEqual(self.a.song_titles,[])
        self.assertFalse(self.ui.browser.ticket)


if __name__=="__main__":
    unittest.main()
