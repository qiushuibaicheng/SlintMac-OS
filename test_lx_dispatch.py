"""No third-party credentials or audio. Fixture-only LX interaction tests."""
from dataclasses import replace
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

import lx_dispatch as bridge
import lx_host
import lx_personal
import lx_store
import music_discovery
import music_finder
import music_library as lib
import music_online
import music_panel
import music_providers
from music_player import Snapshot


SCRIPT = """/*!
 * @name Offline test
 */
const {on,send,EVENT_NAMES:E,request}=lx
on(E.request,async ({source,action,info})=>{
    console.group('test')
    console.log('fixture')
    console.groupEnd()
    if (source!=='kw'||action!=='musicUrl'||info.musicInfo.songmid!=='77'||
        info.type!=='320k'||info.musicInfo.interval!=='03:45') throw Error()
    return await new Promise((resolve,reject) => {
        request('https://library.invalid/test/info.json',{timeout:500,method:'GET'},
           (err,resp,body) => err ? reject(err) : resolve(body.url))
    })
}).then(()=>send(E.inited,{sources:{
    kw:{type:'music',actions:['musicUrl'],qualitys:['128k','320k']}}}))
"""
ITEM = lx_store.Item("a"*32,"test","","","",SCRIPT,"",("kw",),True)
TRACK = music_online.Listed("Demo","https://library.invalid/test/a.wav","wav","192.168.88.10")
ROW = ("演示","星河","录音",225)


class Dispatch(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(lib,"_response",side_effect=AssertionError))
        self.player=Mock()
        self.player.snapshot.return_value=Snapshot()
        self.a=a=SimpleNamespace(volume=0,muted=True,music_open=True,song_adding=False,song_offset=0)
        with patch.object(music_panel,"MusicPlayer",return_value=self.player):
            self.ui=music_panel.Panel(a,SimpleNamespace(ListModel=list,Image=object))
        self.ui.browser=self.b=music_discovery.Browser(self.ui)
        a.song_online=True
        self.c=self.b.library=music_finder.prepare(music_online.Collection("test",(TRACK,)))
        self.c.resolver=ITEM
        self.active=self.enterContext(patch.object(lx_personal,"active",return_value=ITEM))
        self.ui.search("星河",False)
        rows=music_providers._rows("kw",json.dumps({"abslist":[dict(
            ARTIST=ROW[0],SONGNAME=ROW[1],ALBUM=ROW[2],DURATION=225,MUSICRID="MUSIC_77",
            N_MINFO="level:x,bitrate:320,format:mp3;level:y,bitrate:2000,format:flac")]}).encode())
        self.b.batches["kw"]=rows
        self.b.rows()
        self.jobs=[]
        def thread(target,**kw):
            return SimpleNamespace(start=lambda:self.jobs.append(target))
        self.enterContext(patch.object(music_discovery.threading,"Thread",thread))

    def test_double_click_without_manifest_matches_a_connected_file(self):
        self.assertEqual(self.a.song_refs,[-3])
        with patch.object(lx_host,"run",return_value=TRACK.url) as run:
            self.ui.action("select-song",0)
            self.assertFalse(self.jobs)
            self.ui.action("select-song",0)
            self.assertEqual(len(self.jobs),1)
            self.jobs.pop()()
            self.b.poll()
            run.assert_called_once()
            event=run.call_args.args[1]
            self.assertEqual(event["source"],"kw")
            self.assertEqual(event["info"]["musicInfo"]["songmid"],"77")
            self.assertEqual(event["info"]["musicInfo"]["interval"],"03:45")
            self.assertNotIn("library.invalid",repr(event))
            self.player.play_results.assert_called_once_with((TRACK,),0)

    def test_slow_or_shifted_second_tap_is_not_playback(self):
        with patch.object(music_discovery.time,"monotonic",side_effect=[1.,1.401,1.51]):
            self.ui.action("select-song",0)
            self.ui.action("select-song",0)
            self.assertEqual(len(self.jobs),0)
            saved = self.b.batches["kw"]
            self.b.batches["kw"]=music_providers.Rows({ROW:78})
            self.b.rows()
            self.ui.action("select-song",0)
            self.assertFalse(self.jobs)
            self.assertEqual(saved.numbers,(77,))
        self.player.play_results.assert_not_called()

    def test_invalid_or_unsafe_answers_are_not_played(self):
        for answer in ("file:///bad","not a url",None,"x"*9000,"ftp://host/a.mp3",1):
            with self.subTest(answer=str(answer)[:20]):
                with patch.object(lx_host,"run",return_value=answer):
                    self.ui.action("play",0)
                    self.jobs.pop()()
                    self.b.poll()
                self.player.play_results.assert_not_called()
                self.assertTrue(self.b.note)

    def test_script_audio_url_is_played_as_remote_track(self):
        url = "https://cdn.invalid/media/song.flac?token=1"
        with patch.object(lx_host,"run",return_value=url) as run:
            self.ui.action("play",0)
            self.assertEqual(len(self.jobs),1)
            self.jobs.pop()()
            self.b.poll()
            self.assertTrue(run.call_args.kwargs.get("network"))
        played,index = self.player.play_results.call_args.args
        self.assertEqual(index,0)
        track, = played
        self.assertIsInstance(track,lib.RemoteTrack)
        self.assertEqual((track.url,track.title,track.ext),(url,"演示 - 星河","flac"))
        self.assertEqual(track.item,ITEM)
        self.assertEqual(track.details,ROW)
        self.assertEqual((track.platform,track.song_id),("kw","77"))
        legacy = lib.RemoteTrack(track.title,url,track.ext)
        self.assertEqual((legacy.platform,legacy.song_id),("",None))
        self.assertEqual(track,legacy)
        self.assertEqual(repr(track),repr(legacy))

    def test_favorite_keeps_wy_record_id_even_after_search_results_change(self):
        self.c.resolver = self.active.return_value = replace(ITEM,platforms=("kw","wy"))
        self.b.batches = {"wy":music_providers.Rows({ROW:8451})}
        self.b.rows()
        self.ui.action("like",0)
        # The same labels now identify a different result. Only the saved
        # platform and number belong to the selection made from favorites.
        self.b.batches = {"kw":music_providers.Rows({ROW:77})}
        self.b.rows()
        self.ui.action("scope",self.a.song_tabs.index("喜欢"))
        with patch.object(lx_host,"run",return_value="https://cdn.invalid/media?id=999") as run:
            self.ui.action("select-song",0)
            self.assertEqual(len(self.jobs),1)
            self.jobs.pop()()
            self.b.poll()
        run.assert_called_once()
        self.player.play_results.assert_called_once()
        track, = self.player.play_results.call_args.args[0]
        self.assertIsInstance(track,lib.RemoteTrack)
        self.assertEqual((track.platform,track.song_id),("wy",8451))
        self.assertEqual(track.details,ROW)

    def test_script_audio_url_without_extension_is_sniffed_later(self):
        url = "https://cdn.invalid/play?id=42"
        with patch.object(lx_host,"run",return_value=url):
            self.ui.action("play",0)
            self.jobs.pop()()
            self.b.poll()
        track, = self.player.play_results.call_args.args[0]
        self.assertEqual((track.url,track.ext),(url,""))

    def test_mixed_search_freezes_only_playable_rows_and_resolves_the_tap_once(self):
        local = replace(TRACK,title="本地 - 星河样本")
        self.b.library = music_finder.prepare(music_online.Collection("test",(local,local)))
        self.b.library.resolver = ITEM
        self.b.batches = {"kw": music_providers.Rows({
            ROW:77, ("演示","星河二号","",123):78,
            ("演示","星河别名","",125):77, ("资料","星河","",245):None})}
        self.b.rows()
        selected = next(i for i,r in enumerate(self.b.results) if r.number==78)
        with patch.object(lx_host,"run",return_value="https://cdn.invalid/selected") as run:
            self.ui.action("play",selected)
            self.player.play_results.assert_not_called()
            self.jobs.pop()()
            self.player.play_results.assert_not_called()
            self.b.poll()
            run.assert_called_once()
            self.assertEqual(run.call_args.args[1]["info"]["musicInfo"]["songmid"],"78")
        tracks,index = self.player.play_results.call_args.args
        self.assertEqual((len(tracks),index),(3,2))
        self.assertIs(tracks[0],local)
        self.assertEqual([t.record.song_id for t in tracks[1:]],["77","78"])
        self.assertIsNone(tracks[1].initial)
        self.assertEqual(tracks[2].initial.song_id,"78")
        self.assertIsInstance(tracks[2].initial,lib.RemoteTrack)
        self.assertIsNone(self.b.results[selected].candidate.initial)

    def test_play_next_and_direct_tap_never_resolve_other_candidates(self):
        local = replace(TRACK,title="本地 - 星河样本")
        self.b.library = music_finder.prepare(music_online.Collection("test",(local,)))
        self.b.library.resolver = ITEM
        self.b.rows()
        self.assertEqual(self.a.song_refs,[0,-3])
        with patch.object(lx_host,"run",side_effect=AssertionError) as run:
            self.ui.action("play",0)
            tracks,index = self.player.play_results.call_args.args
            self.assertEqual((index,tracks[0]),(0,local))
            self.assertIsInstance(tracks[1],bridge.Choice)
            self.assertIsNone(tracks[1].initial)
            self.ui.action("play-next",1)
            self.player.play_next.assert_called_once_with(tracks[1])
            self.player.play_results.assert_called_once()
            self.assertFalse(self.jobs)
            run.assert_not_called()

    def test_same_named_favorites_follow_playback_index_and_skip_unavailable(self):
        for number in (91,92):
            self.b.batches = {"kw":music_providers.Rows({ROW:number})}
            self.b.rows()
            self.ui.action("like",0)
        self.b.batches = {"apple":(ROW,)}
        self.b.rows()
        self.ui.action("like",0)
        self.ui.action("scope",self.a.song_tabs.index("喜欢"))
        self.assertEqual(self.a.song_refs,[-1,-3,-3])
        with patch.object(lx_host,"run",return_value="https://cdn.invalid/favorite") as run:
            self.ui.action("select-song",2)
            self.jobs.pop()()
            self.b.poll()
            run.assert_called_once()
        tracks,index = self.player.play_results.call_args.args
        self.assertEqual(index,1)
        self.assertEqual([t.record.song_id for t in tracks],["92","91"])
        self.player.linked_tracks.return_value = tracks
        for n in (1,0):
            self.player.snapshot.return_value = Snapshot(remote=True,index=n,state="playing")
            self.b.rows()
            self.assertEqual(self.a.song_active_row,n+1)
        self.ui.action("select-song",1)
        self.player.toggle.assert_called_once()
        self.player.play_results.assert_called_once()
        self.assertFalse(self.jobs)

    def test_long_favorites_bind_offscreen_only_on_worker_and_keep_selection(self):
        for number in range(1,1001):
            row = music_finder.Result(ROW,-1,"酷我",source="kw",number=number)
            self.b.book.toggle(self.c,row,self.a)
        self.ui.action("scope",self.a.song_tabs.index("喜欢"))
        self.b.rows(992)
        with patch.object(bridge,"choice",wraps=bridge.choice) as bind:
            self.ui.action("select-song",999)
            bind.assert_not_called()
        with patch.object(lib,"MAX_TRACKS",20), \
                patch.object(lx_host,"run",return_value="https://cdn.invalid/test") as run:
            self.jobs.pop()()
            self.b.poll()
            run.assert_called_once()
        tracks,index = self.player.play_results.call_args.args
        self.assertEqual((len(tracks),index),(20,19))
        self.assertEqual([t.record.song_id for t in tracks],list(map(str,range(20,0,-1))))
        self.assertTrue(all(t.initial is None for t in tracks[:-1]))
        self.assertIsInstance(tracks[index].initial,lib.RemoteTrack)

    def test_switching_search_drops_pending_script_resolution(self):
        with patch.object(lx_host,"run",return_value="https://cdn.invalid/a.wav"):
            self.ui.action("play",0)
            self.jobs.pop()()
            self.ui.search("换首歌",False)
            self.b.poll()
        self.player.play_results.assert_not_called()
        self.player.stop.assert_not_called()

    def test_bound_script_relative_answer_matches_connected_track(self):
        bound = replace(ITEM,binding="https://library.invalid/test/list.json")
        self.active.return_value = self.c.resolver = bound
        self.b.visible = None
        self.b.rows()
        with patch.object(lx_host,"run",return_value="./a.wav"):
            result = self.b.results[0].candidate.confirm(lambda:False)
        self.assertIs(result,TRACK)
        with patch.object(lx_host,"run",return_value="file:///tmp/a.wav"):
            with self.assertRaises(lib.LibraryError):
                self.b.results[0].candidate.confirm(lambda:False)

    def test_previously_active_source_cannot_receive_a_new_request(self):
        self.active.return_value=None
        with patch.object(lx_host,"run") as js:
            with self.assertRaises(lib.LibraryError):
                self.b.results[0].candidate.confirm(lambda:False)
            js.assert_not_called()

    @unittest.skipUnless(lx_host.ENGINE.is_file(),"requires isolated box runtime")
    def test_real_callback_uses_network_and_resolves_relative_url(self):
        self.c.resolver=self.active.return_value=replace(ITEM,binding="https://library.invalid/test/list.json")
        q=self.b.batches["kw"].qualities[0]
        self.assertEqual(len(q),2)
        self.b.visible=None
        self.b.rows()
        reply={"ok":True,"status":200,"statusText":"OK","headers":{"content-type":"application/json"},
               "bytes":12,"raw":"","body":{"url":"./a.wav"}}
        with patch.object(lx_host,"_net_call",return_value=reply) as call:
            result=self.b.results[0].candidate.confirm(lambda:False)
        self.assertIs(result,TRACK)
        url,spec,cancelled,until=call.call_args.args
        self.assertEqual(url,"https://library.invalid/test/info.json")
        self.assertEqual(spec["method"],"GET")
        self.assertEqual(spec["timeout"],500)
        self.assertEqual(lx_host.actions_for(SCRIPT,"local"),())
        self.assertIsNone(lx_host.actions_for(SCRIPT+" ","local"))

    @unittest.skipUnless(lx_host.ENGINE.is_file(),"requires isolated box runtime")
    def test_real_unbound_callback_plays_returned_url(self):
        reply={"ok":True,"status":200,"statusText":"OK","headers":{"content-type":"application/json"},
               "bytes":12,"raw":"","body":{"url":"https://cdn.invalid/song.flac"}}
        with patch.object(lx_host,"_net_call",return_value=reply) as call:
            result=self.b.results[0].candidate.confirm(lambda:False)
            self.assertEqual(call.call_args.args[0],"https://library.invalid/test/info.json")
            self.assertIsInstance(result,lib.RemoteTrack)
            self.assertEqual((result.url,result.ext,result.title),
                             ("https://cdn.invalid/song.flac","flac","演示 - 星河"))
        with patch.object(lx_host,"_net_call",return_value={"ok":False,"error":"request failed"}):
            with self.assertRaisesRegex(lib.LibraryError,"无法连接音源服务"):
                self.b.results[0].candidate.confirm(lambda:False)

    @unittest.skipUnless(lx_host.ENGINE.is_file(),"requires isolated box runtime")
    def test_real_next_resolver_only_returns_reference(self):
        from music_player import MusicPlayer
        queue=MusicPlayer()
        self.addCleanup(queue.close,True)
        selected=self.b.results[0].candidate
        reply={"ok":True,"status":200,"statusText":"OK","headers":{"content-type":"application/json"},
               "bytes":12,"raw":"","body":{"url":"https://cdn.invalid/next.flac"}}
        with patch.object(lx_host,"_net_call",return_value=reply) as call, \
             patch.object(lib,"fetch_remote",side_effect=AssertionError) as audio:
            queue._prepare_reference(selected)
            queue._prepare_reference(selected)
            self.assertEqual(len(self.jobs),1)
            self.jobs.pop()()  # this suite captures thread launches
            url=queue._upcoming.take(selected,lambda:False)
            self.assertIsInstance(url,lib.RemoteTrack)
            self.assertEqual(url.url,reply["body"]["url"])
            self.assertIsNone(queue._upcoming.take(selected,lambda:False))
            call.assert_called_once()
            audio.assert_not_called()
