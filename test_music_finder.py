"""Tests for search ranking, independent sources and the playback boundary."""
import queue
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch

import music_finder as finder
import music_panel
import music_online
from music_player import Snapshot


def fixture():
    rows = [("海风","日落","清晨",180),("海风","日落 Live","回声",191),("青叶","桥","湖面",160)]
    tracks = tuple(SimpleNamespace(details=r,title=r[0]+" - "+r[1]) for r in rows)
    return finder.prepare(music_online.Collection("示例",tracks))


class Finder(unittest.TestCase):
    def test_album_and_duration_conflicts_never_select_audio(self):
        c = fixture()
        rows = (("海风","日落","清晨",181),("海风","日落","现场",180),
                ("海风","日落","清晨",211),("别人","日落","清晨",180))
        hits = finder.combine(c,"晨","kw",{"kw":rows})
        self.assertEqual([r.index for r in hits],[0,-1,-1,-1])
        self.assertEqual(finder.stamp(181),"03:01")
        self.assertEqual(finder.stamp(0),"—")

    def test_group_equivalent_records_but_not_other_editions(self):
        same=("海风","日落","清晨",180)
        pool={"kw":(("风","片段","",100),same),"wy":(same,("海风","日落 Live","回声",212))}
        hits=finder.combine(None,"海风~~日落","all",pool)
        self.assertEqual(len(hits),3)
        self.assertEqual(hits[0].row,same)
        self.assertTrue(all(r.index<0 for r in hits))
        self.assertEqual(finder.clean("  海风～～日落 "),"海风 日落")

    def test_exact_phonetic_title_before_fragment_or_romanized_remix(self):
        pool = {"kw":(("甲","Haifeng (Remix)","",191),("乙","海风 (片段)","",18)),
                "wy":(("丙","海风","",180),),"_syllables":("海还","风封")}
        hits = finder.combine(None,"haifeng","all",pool)
        self.assertEqual(hits[0].row[1],"海风")
        self.assertEqual(hits[0].index,-1)

    def test_failure_does_not_clear_healthy_providers(self):
        out=queue.SimpleQueue()
        def send(k,*args):
            if k=="wy":raise ValueError("sensitive")
            return (("青叶","桥","湖面",160),)
        with patch.object(finder,"fetch",send):
            finder.worker(out,["kw","wy"],"桥",lambda:False)
        a,b,end=out.get(),out.get(),out.get()
        self.assertEqual({k:ok for k,r,ok in (a,b)},{"kw":False,"wy":True})
        self.assertNotIn("sensitive",str((a,b)))
        self.assertIsNone(end[0])

    def setUp(self):
        self.a=a=SimpleNamespace(volume=20, muted=False, music_open=True,song_adding=False,
                                  song_offset=0, ip_text="",wg_ip_text="")
        self.player=Mock()
        self.player.snapshot.return_value=Snapshot()
        with patch.object(music_panel,"MusicPlayer",return_value=self.player):
            self.p=music_panel.Panel(a,SimpleNamespace(ListModel=list,Image=object))
        self.enterContext(patch.object(music_online,"load",return_value=fixture()))
        self.p.action("catalog",2)
        self.drain()
        self.addCleanup(self.p.browser.close)

    def drain(self):
        end=time.monotonic()+3
        while self.p.browser.ticket:
            self.p.poll(self.p.next_poll+1)
            if time.monotonic()>end:self.fail("timeout")
            time.sleep(.002)

    def test_input_cached_tabs_and_bound_song(self):
        def send(k,*args):
            return (("青叶","桥","湖面",160),("海风","日落","另一场",211))
        with patch.object(finder,"fetch",side_effect=send) as fetch:
            self.p.phone(dict(action="type",text="other"))
            fetch.assert_not_called()
            self.p.action("find",0)
            self.drain()
            self.assertEqual(fetch.call_count,len(finder.TABS)-2)
            self.p.action("scope",2)
            self.assertEqual(fetch.call_count,len(finder.TABS)-2)
            self.assertEqual(self.a.song_refs,[2,-1])
            self.assertEqual(self.a.song_albums,["湖面","另一场"])
            self.p.action("play",1)
            self.player.play_results.assert_not_called()
            self.p.action("play",0)
            self.assertEqual(self.player.play_results.call_args.args[0][0].details[1],"桥")

    def test_stale_composition_and_choice(self):
        a=self.a
        a._start_ime=Mock()
        a._ime_jobs=queue.Queue()
        self.p.search("ri",True)
        e,t=a._ime_jobs.get_nowait()
        self.p.search("riluo",True)
        self.assertTrue(e.is_set())
        self.assertFalse(self.p.accept_word(e,t,["旧"]))
        e,t=a._ime_jobs.get_nowait()
        self.assertTrue(self.p.accept_word(e,t,["日落"]))
        self.p.action("word",0)
        self.assertEqual(a.song_query,"日落")
        self.assertEqual(a.song_hits,2)

    def test_hidden_source_not_requested_and_cancel_is_final(self):
        with patch.object(finder,"fetch",return_value=()) as fetch:
            self.p.search("日落",False)
            self.p.action("scope",1)
            self.p.action("find",0)
            fetch.assert_not_called()
            self.p.action("scope",0)
            self.p.action("find",0)
            self.p.action("find-cancel",0)
            self.assertFalse(self.a.song_finding)
            self.assertFalse(self.p.browser.ticket)
            self.assertEqual(self.a.song_refs,[0,1])
