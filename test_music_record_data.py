"""Offline, synthetic metadata; never contact a provider, run JS or decode audio."""
from contextlib import nullcontext
from dataclasses import replace
import io
from ipaddress import ip_address
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import lx_dispatch
import lx_personal
import music_art as art
import music_catalog
import music_library as lib
import music_online as online
import music_player as music
import music_record_data as data
import music_search_art as images
from test_music_player import FakeSession

ITEM = SimpleNamespace(enabled=True,platforms=("kw","wy"))
CATALOG = SimpleNamespace(resolver=ITEM,tracks=())
ROW = ("演示者","标记","只读测试",100)
TRACK = lib.RemoteTrack("演示者 - 标记","https://fixture.invalid/a",details=ROW,platform="kw",song_id="12")
PIC = "http://img1.kwcdn.kuwo.cn/star/albumcover/500/s9s26/28/123456.jpg"
WY = "https://p2.music.126.net/ABC_ddgUZbfE==/18392102948.jpg"
PNG = b"\x89PNG\r\n\x1a\n" + bytes(20)+b"IEND\xaeB\x60\x82"


def choice(n):
    return lx_dispatch.choice(CATALOG,"kw",ROW,n,())


def fake(key,field,cancelled):
    return ("RGB"+key[1]).encode() if field=="cover" else ((0.,key[1]),)


def until(predicate):
    end = time.monotonic()+3
    while time.monotonic()<end:
        if predicate():
            return
        time.sleep(.008)
    raise AssertionError("metadata condition timed out")


class Transport(unittest.TestCase):
    def setUp(self):
        self.dns = self.enterContext(patch.object(lib,"_resolve",return_value=(ip_address("8.8.8.8"),)))
        self.http = self.enterContext(patch.object(lib,"_response"))

    def reply(self,body,mime="text/html",status=200):
        stream=io.BytesIO(body)
        stream.status=status
        stream.getheader={"Content-Type":mime,"Content-Length":str(len(body))}.get
        self.http.return_value=nullcontext((stream,None))
        return stream

    def test_numeric_id_only(self):
        for invalid in ("","123?id=9","00",-5,True,10**16,"12/3"):
            self.assertIsNone(data.identity(replace(TRACK,song_id=invalid)))
        self.assertEqual(data.identity(TRACK),("kw","12"))
        self.assertEqual(data.identity(choice(15)),("kw","15"))
        self.assertIsNone(data.identity(lib.Track("local","", "wav")))
        self.assertIsNone(data.read(("other","12"),"lyrics",lambda:False))
        self.assertIsNone(data.read(("kw","12"),"audio",lambda:False))
        self.dns.assert_not_called()

    def test_timed_kw_text_sorted_deduplicated_and_record_bound(self):
        self.reply(b'{"status":200,"data":{"songinfo":{"id":12},"lrclist":['
                   b'{"time":"2.055","lineLyric":"second"},{"time":0.01,"lineLyric":"first"},'
                   b'{"time":"2.055","lineLyric":"duplicate"},{"time":2.2,"lineLyric":"https://hidden"}]}}')
        self.assertEqual(data.read(("kw","12"),"lyrics",lambda:False),((.01,"first"),(2.055,"second")))
        self.assertEqual(self.http.call_args.args[0].hostname,"m.kuwo.cn")
        self.assertEqual(self.http.call_args.args[1],"8.8.8.8")
        self.assertFalse(data._kw_lines({"status":200,"data":{"songinfo":{"id":9},
                          "lrclist":[{"time":1,"lineLyric":"wrong"}]}},"12"))

    def test_wy_timed_plain_and_instrumental(self):
        self.reply(b'{"code":200,"lrc":{"lyric":"[00:02.45]sample"}}',"application/json")
        self.assertEqual(data.read(("wy","12"),"lyrics",lambda:False),((2.45,"sample"),))
        self.assertEqual(data._wy_lines({"code":200,"lrc":{"lyric":"one\ntwo\nhttps://skip"}}),("one","two"))
        self.assertFalse(data._wy_lines({"code":200,"nolyric":True,"lrc":{"lyric":"ignore"}}))

    def test_cdns_size_content_and_protocol(self):
        self.assertEqual(data._picture_url("kw","12",PIC),PIC.replace("http://img1.kwcdn.","https://img1."))
        for value in (PIC.replace("kuwo.cn","bad.invalid"),PIC+"?q",PIC.replace("albumcover","starheads")):
            self.assertFalse(data._picture_url("kw","12",value))
        obj={"code":200,"songs":[{"id":12,"album":{"picUrl":WY}}]}
        self.assertFalse(data._picture_url("wy","45",obj))
        self.assertEqual(data._picture_url("wy","12",obj),WY)
        self.reply(PNG,"image/jpg; charset=UTF-8")
        pixels,ext=images._download(WY,lambda:False,time.monotonic()+4,album=True)
        self.assertEqual((pixels,ext),(PNG,"png"))
        self.assertEqual(self.http.call_args.args[0].query,"param=600y600")
        stream=self.reply(b'ID3'+bytes(30),"image/jpg")
        self.assertFalse(images._download(WY,lambda:False,time.monotonic()+4,album=True))
        self.assertEqual(stream.tell(),3)

    def test_no_redirects_no_media_no_private_hosts(self):
        for status,mime,size in [(302,"text/plain",15),(200,"audio/mpeg",20),(200,"text/html",200000)]:
            b=self.reply(bytes(size),mime,status)
            self.assertFalse(data.read(("kw","12"),"lyrics",lambda:False))
            self.assertEqual(b.tell(),0)
        self.http.reset_mock()
        self.dns.return_value=(ip_address("127.0.0.1"),)
        with self.assertRaises(lib.LibraryError):
            data.read(("wy","12"),"cover",lambda:False)
        self.http.assert_not_called()


class Coalescing(unittest.TestCase):
    def setUp(self):
        self.store=data.RecordData()
        self.fetch=self.enterContext(patch.object(data,"read",side_effect=fake))
        self.addCleanup(self.store.cancel,True)
        self.local=art.Art(ROW[1],ROW[0])

    def test_first_result_never_waits_for_the_other(self):
        gate=threading.Event()
        self.addCleanup(gate.set)
        def slow(key,field,stale):
            if field=="cover":
                gate.wait(2)
            return fake(key,field,stale)
        self.fetch.side_effect=slow
        def poll():
            return self.store.tick(TRACK,self.local,None)
        until(lambda:poll().lyrics)
        self.assertFalse(poll().cover)
        gate.set()
        until(lambda:poll().cover)
        self.assertEqual(poll().lyrics,((0.,"12"),))
        tagged=replace(self.local,cover=b"file",lyrics=((1.,"own"),))
        self.assertIs(self.store.tick(TRACK,tagged,None),tagged)
        self.assertEqual(self.fetch.call_count,2)

    def test_changed_edition_and_rapid_browse(self):
        other=replace(self.local,title="other")
        self.assertIs(self.store.tick(TRACK,other,None),other)
        self.fetch.assert_not_called()
        gate=threading.Event()
        self.addCleanup(gate.set)
        def delayed(key,field,stale):
            gate.wait(2)
            return fake(key,field,stale)
        self.fetch.side_effect=delayed
        self.store.tick(TRACK,self.local,None)
        until(lambda:self.fetch.call_count==2)
        for n in range(13,90):
            self.store.tick(choice(n),self.local,None)
        self.assertEqual(self.fetch.call_count,2)
        gate.set()
        last=choice(89)
        until(lambda:self.store.tick(last,self.local,None).cover==b"RGB89")
        self.assertEqual(self.store.tick(last,self.local,None).lyrics,((0.,"89"),))
        self.assertEqual(self.fetch.call_count,4)

    def test_cache_bound_and_negative_entries(self):
        self.fetch.side_effect=lambda *args:None
        for n in range(5,14):
            track=choice(n)
            for _ in range(5):
                self.store.tick(track,self.local,None)
            until(lambda:not self.store.words.worker and not self.store.image.worker)
        self.assertEqual(self.fetch.call_count,18)
        self.assertEqual(len(self.store.image.cache),4)
        self.assertEqual(len(self.store.words.cache),4)


class Playlist(unittest.TestCase):
    def setUp(self):
        self.p=music.MusicPlayer()
        self.opened=[]
        self.resolutions=[]
        self.fetch=self.enterContext(patch.object(data,"read",side_effect=fake))
        self.enterContext(patch.object(lib,"_response",side_effect=AssertionError))
        self.enterContext(patch.object(music_catalog,"saved",return_value=()))
        self.enterContext(patch.object(lx_personal,"active",return_value=ITEM))
        self.enterContext(patch.object(self.p,"_play_track",self.open))
        self.enterContext(patch.object(self.p,"_start_art",self.tag))
        def resolve(track,stale):
            self.resolutions.append(track.record.song_id)
            return replace(TRACK,song_id=track.record.song_id)
        self.enterContext(patch.object(lx_dispatch.Choice,"resolve",resolve))
        self.addCleanup(self.p.close,True)

    def tag(self,serial,session):
        if self.p._state.art is None:
            self.p._publish(art=art.Art(ROW[1],ROW[0]))

    def open(self,track,serial,position,volume):
        s=FakeSession(track,volume,position)
        self.opened.append(s)
        self.p._drive(serial,s)

    def check(self,predicate):
        until(lambda:predicate(self.p.snapshot()))

    def start(self):
        p=self.p
        p.set_mode("shuffle")
        p.play_results((replace(choice(12),initial=TRACK),choice(13),choice(14),choice(15)),0)
        self.check(lambda s:s.art and s.art.cover==b"RGB12" and s.art.lyrics)
        self.assertFalse(self.resolutions)
        self.assertIsNone(p._tracks[0].initial)
        return p.snapshot().next_index

    def test_actual_shuffled_successor_is_warm_and_only_selected_audio_opens(self):
        first=self.start()
        self.p.seek(5)
        self.check(lambda s:self.fetch.call_count==4 and not self.p._records.image.worker)
        self.assertEqual({c.args[0][1] for c in self.fetch.call_args_list},{"12",str(12+first)})
        until(lambda:bool(self.resolutions))
        self.assertEqual(self.resolutions,[str(12+first)])
        self.assertEqual(len(self.opened),1)
        self.p.next()
        self.check(lambda s:s.index==first and s.art and s.art.cover==("RGB"+str(12+first)).encode())
        self.assertEqual(self.resolutions,[str(12+first)])
        self.assertEqual(self.fetch.call_count,4)

    def test_promote_changes_plan_and_one_does_not_warm_neighbor(self):
        first=self.start()
        self.p.set_mode("one")
        self.p.seek(6)
        self.check(lambda s:s.position==6.)
        self.assertEqual(self.fetch.call_count,2)
        other=13 if first!=1 else 14
        self.assertTrue(self.p.play_next(choice(other)))
        self.check(lambda s:self.fetch.call_count==4)
        self.assertEqual(len(self.p._tracks),4)
        self.assertEqual(self.p.snapshot().next_index,other-12)
        self.p.stop()
        self.assertIsNone(self.p.snapshot().art)
        self.assertFalse(self.p._records.words.wanted)

    def test_connected_library_reference_is_consumed_once(self):
        p=self.p
        current=lib.Track("fixture","https://fixture.invalid/unused.wav","wav")
        planned=online.Deferred("second","wav","","",ITEM,"local",1,None)
        with patch.object(online.Deferred,"resolve",return_value=current) as resolve:
            p.play_results((current,planned),0)
            self.check(lambda s:s.state=="playing")
            p.seek(85.)
            self.check(lambda s:resolve.call_count==1)
            self.assertEqual(len(self.opened),1)
            p.next()
            self.check(lambda s:s.index==1 and s.state=="playing")
            self.assertEqual(resolve.call_count,1)



    def test_address_refresh_once_on_rejection_but_never_output_error(self):
        self.p.set_mode("order")
        calls=[]
        def denied(track,serial,pos,volume):
            if track.song_id=="13":
                calls.append(track)
                if len(calls)==1:
                    raise music._RejectedReference("expired")
                raise music._MusicError("device")
            self.open(track,serial,pos,volume)
        def resolve(t,stale):
            self.resolutions.append(t.record.song_id)
            return replace(TRACK,url="https://fixture.invalid/%d"%len(self.resolutions),song_id=t.record.song_id)
        with patch.object(lx_dispatch.Choice,"resolve",resolve),patch.object(self.p,"_play_track",denied):
            self.p.play_results((replace(choice(12),initial=TRACK),choice(13)),0)
            self.check(lambda s:s.state=="playing")
            self.p.seek(6.)
            until(lambda:len(self.resolutions)==1)
            self.p.next()
            self.check(lambda s:s.state=="error")
            self.assertEqual(self.p.snapshot().error,"device")
            self.assertEqual(self.resolutions,["13","13"])
            self.assertEqual(len(calls),2)

    def test_automatic_transition_promotes_inserted_address_not_previous(self):
        self.p.set_mode("order")
        self.p.play_results((replace(choice(12),initial=TRACK),choice(13),choice(14)),0)
        self.check(lambda s:s.state=="playing")
        self.p.seek(6.)
        until(lambda:len(self.resolutions)==1)
        self.assertTrue(self.p.play_next(choice(14)))
        until(lambda:len(self.resolutions)==2)
        self.assertEqual(len(self.opened),1)
        self.opened[0].eof=True
        self.check(lambda s:s.state=="playing" and s.index==2)
        self.assertEqual(self.opened[-1].track.song_id,"14")
        self.assertEqual(self.resolutions,["13","14"])

    def test_same_target_skip_promotes_inflight_once(self):
        started, release=threading.Event(),threading.Event()
        def slow(t,stale):
            self.resolutions.append(t.record.song_id)
            started.set()
            release.wait(2)
            return replace(TRACK,song_id=t.record.song_id)
        with patch.object(lx_dispatch.Choice,"resolve",slow):
            self.p.play_results((replace(choice(12),initial=TRACK),choice(13)),0)
            self.check(lambda s:s.state=="playing")
            self.p.seek(4.)
            self.assertTrue(started.wait(2))
            self.p.next()
            self.check(lambda s:s.index==1)
            release.set()
            self.check(lambda s:s.state=="playing" and s.index==1)
            self.assertEqual(self.resolutions,["13"])

    def test_pause_resume_preserves_one_completed_reference(self):
        self.p.play_results((replace(choice(12),initial=TRACK),choice(13)),0)
        self.check(lambda s:s.state=="playing")
        self.p.seek(5.)
        until(lambda: self.p._upcoming and self.p._upcoming._result is not None)
        self.p.toggle()
        self.check(lambda s:s.state=="paused")
        self.p.toggle()
        self.check(lambda s:s.state=="playing")
        self.p.next()
        self.check(lambda s:s.state=="playing" and s.index==1)
        self.assertEqual(self.resolutions,["13"])

    def test_disabled_source_discards_cached_result(self):
        self.p.play_results((replace(choice(12),initial=TRACK),choice(13)),0)
        self.check(lambda s:s.state=="playing")
        self.p.seek(5.)
        until(lambda: self.p._upcoming and self.p._upcoming._result is not None)
        with patch.object(lx_personal,"active",return_value=None):
            self.p.next()
            self.check(lambda s:s.state=="error")
            self.assertEqual(len(self.opened),1)
            self.assertIn("音源",self.p.snapshot().error)


if __name__=="__main__":
    unittest.main()
