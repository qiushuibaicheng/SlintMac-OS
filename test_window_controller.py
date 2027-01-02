"""Exercise the Slint bridge and suspended remote endpoints without a GUI or socket."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import Mock, patch
from window_controller import Controller
from workspace import LEFT, RIGHT, FULL, NORMAL
from test_responsiveness import load_controller


class Model(list):
    def row_count(self):
        return len(self)

    def set_row_data(self,i,row):
        self[i] = row


def app():
    a = Obj(screen_w=1138,screen_h=853,settings_subtab=0,mission_open=False,
               finder_open=False,finder_keys=False,finder_text="",quick_open=False,look_open=False,
               bili_login_open=False,selected_ssid="",bili_search_open=False,bili_loading=False,
               pinyin_buf="",_clear_ime=Mock(),focus_text="",scan_wifi=Mock(),_bili_requested=False,_dy=None,
               _current_bili_raw=[],_render_bili_slots=Mock(),_recommendations={},
               cpu_pct=.25,mem_pct=.35,bili_mode=3,play_bili=Mock(),dy_action=Mock(),
               wifi_pass="never-serialize",bili_query="hidden-query",linkpad_url="no-url")
    a._delete_text = lambda field, clear: setattr(a, field, "" if clear else getattr(a, field)[:-1])
    return a


class Bridge(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"state"
        self.a=app()
        self.controller=self.create(self.a,-1)
        self.cmd=self.controller.command

    def create(self,a,tab):
        return Controller(a,Obj(ListModel=Model,Image=object),Obj(Pane=Obj,Tile=Obj),tab,self.path)

    def test_stack_and_overlay(self):
        self.cmd("go",5)
        self.cmd("go",0)
        self.assertEqual(self.controller.visible,{0})
        self.cmd("min",0)
        self.assertEqual(self.a.running[0],2)
        self.cmd("overview",0)
        self.assertEqual(len(self.a.tiles),2)
        self.controller.move(5,1)
        self.assertEqual((self.a.space,list(self.a.counts)),(1,[1,1,0]))
        self.cmd("close",5)
        self.assertTrue(self.a.mission_open)
        self.cmd("go",0)
        self.assertFalse(self.a.mission_open)
        self.assertEqual((self.a.space,self.a.active_tab),(0,0))

    def test_focus_and_search(self):
        self.cmd("search",0)
        self.controller.phone({"action":"type","text":"clock","enter":True})
        self.assertEqual(self.a.active_tab,2)
        self.cmd("cinema",0)
        self.assertTrue(self.a.ambient)
        self.assertEqual(self.a.active_tab,-1)
        self.cmd("go",-1)
        self.assertEqual(self.a.active_tab,2)
        self.cmd("search",0)
        self.a.finder_text="蓝牙"
        state = self.controller.ws.state()
        self.cmd("keyboard",0)
        self.assertTrue(self.a.finder_open and self.a.finder_keys)
        self.assertEqual(self.a.finder_text,"蓝牙")
        self.controller.phone({"action":"key","key":"Escape"})
        self.assertTrue(self.a.finder_open)
        self.assertFalse(self.a.finder_keys)
        self.assertEqual(self.a.finder_text,"蓝牙")
        self.assertEqual(self.controller.ws.state(),state)
        self.cmd("keyboard",0)
        self.controller.phone({"action":"key","key":"clear"})
        self.controller.phone({"action":"type","text":"ly","enter":True})
        self.assertEqual((self.a.active_tab,self.a.settings_subtab),(4,1))
        self.assertFalse(self.a.finder_open or self.a.finder_keys or self.a.finder_text)
        self.cmd("keyboard",0)
        self.assertFalse(self.a.finder_keys)
        self.assertNotIn(3, self.controller.ws.order)

    def test_one_music_window_across_dock_spotlight_spaces_and_overview(self):
        a = self.a
        a._music = None
        a.music_open = False
        a._windows = self.controller
        a._music_window = load_controller().App._music_window.__get__(a)
        def focus(flag):
            a.music_open = flag
        with patch("music_panel.Panel") as factory:
            panel = factory.return_value
            panel.action.side_effect = lambda name, n: focus(name == "show")
            panel.focus.side_effect = focus
            self.cmd("go",3)
            panel.action.assert_called_once_with("show",0)
            self.cmd("go",2)
            self.assertFalse(a.music_open)
            self.cmd("search",0)
            self.controller.phone({"action":"type","text":"music","enter":True})
            self.assertTrue(a.music_open)
            self.cmd("min",3)
            self.assertEqual(a.running[3],2)
            self.cmd("go",3)
            self.cmd("space",1)
            self.assertFalse(a.music_open)
            self.cmd("space",0)
            self.assertTrue(a.music_open)
            self.cmd("min",3)
            panel.shutdown.assert_not_called()
            self.cmd("overview",0)
            self.cmd("close",3)
            self.assertEqual(a.running[3],0)
            factory.assert_called_once()
            panel.shutdown.assert_called_once()
            self.assertIsNone(a._music)

    def test_video_handoff_layout_survives_and_newer_player_state_wins(self):
        self.cmd("pair",1)
        self.a.bili_page=2
        self.a.bili_has_next=True
        self.a._current_bili_raw=[dict(bvid="BV1",cid="55",title="test",url="private-media-url")]
        self.controller.compact(1,"play","0")
        self.a.play_bili.assert_called_once_with("BV1","55","test")
        self.controller.compact(8,"play","0")
        self.a.dy_action.assert_not_called()
        self.controller.save(lambda p,data:Path(p).write_bytes(data))
        raw=self.path.read_text(encoding="utf8")
        for s in ("never-serialize","hidden-query","private-media-url","no-url"):
            self.assertNotIn(s,raw)
        a=app()
        a._bili_requested=True
        a.bili_page=4
        c=self.create(a,1)
        self.assertFalse(self.path.exists())
        self.assertEqual((c.ws.order[1].mode,c.ws.order[8].mode),(LEFT,RIGHT))
        self.assertEqual((c.visible,a.active_tab,a.bili_page),({1,8},1,4))
        a._render_bili_slots.assert_not_called()
        c.command("layout",3)
        self.assertEqual(c.ws.order[1].mode,FULL)
        c.command("layout",3)
        self.assertEqual(c.visible,{1,8})

    def test_first_show_uses_logical_dimensions(self):
        a=app()
        a.screen_w,a.screen_h=2048,1536
        c=self.create(a,-1)
        a.screen_w,a.screen_h=1138,853
        c.command("go",5)
        c.command("go",0)
        self.assertEqual(c.ws.frame(5),c.ws.frame(0))
        self.assertEqual(c.ws.frame(0),(34,63,1070,674))

    def test_tv_first_show_and_restore_use_logical_size(self):
        for width, height, short in ((1280, 720, True), (1360, 768, True), (1536, 864, False)):
            with self.subTest(size=(width, height)), patch.dict(
                    os.environ, SLINT_TV_SIZE=f"{width}x{height}"):
                a = app()
                a.screen_w, a.screen_h = 2048, 1536  # before first show
                c = self.create(a, 1)
                normal = (34, 63, width - 68, height - 179)
                self.assertEqual(c.ws.frame(1), (0, 44, width, height - 44) if short else normal)
                self.assertTrue(c.is_wide(1))
                a.screen_w, a.screen_h = width, height
                if short:
                    c.command("layout", FULL)
                c.command("go", 3)
                self.assertTrue(c.is_wide(3))
                self.assertEqual(c.ws.order[3].mode, FULL if short else NORMAL)
                c.command("go", 1)
                self.assertEqual(c.ws.frame(1), normal)
                c.save(lambda p, data: Path(p).write_bytes(data))
                restored = self.create(app(), 1)
                self.assertEqual(restored.ws.frame(1), normal)

    @patch.dict(os.environ, SLINT_TV_SIZE="1360x768")
    def test_tv_pair_survives_handoff_and_fullscreen_toggle(self):
        a = app()
        a.screen_w, a.screen_h = 1360, 768
        c = self.create(a, -1)
        c.command("pair", 1)
        c.save(lambda p, data: Path(p).write_bytes(data))
        c = self.create(a, 8)
        self.assertEqual(c.ws.frame(1), (8, 52, 668, 600))
        c.command("layout", FULL)
        c.command("layout", FULL)
        self.assertEqual(c.ws.frame(8), (684, 52, 668, 600))
        self.assertEqual(c.visible, {1, 8})

    def test_bad_tv_size_keeps_panel_defaults(self):
        for size in ("", "0x0", "1920x1080p60", "65535x768", "768x1360"):
            with self.subTest(size=size), patch.dict(os.environ, SLINT_TV_SIZE=size):
                self.assertEqual(self.create(app(), 1).ws.frame(1), (34, 63, 1070, 674))

    def player_return(self,tab,feed=None,favs=()):
        m=load_controller()
        for name in ("STATE_FILE","FAVS_FILE","RETURN_FILE"):
            setattr(m,name,str(self.path.parent/name))
        Path(m.FAVS_FILE).write_text(json.dumps(favs))
        if feed:
            Path(m.RETURN_FILE).write_text(json.dumps(feed))
        with patch("threading.Thread"):
            a=m.App(start_tab=tab)
        a.screen_w,a.screen_h=1138,853
        a.look_open=a.bili_login_open=a.finder_open=a.mission_open=a.quick_open=False
        c=self.create(a,tab)
        self.assertFalse(self.path.exists())
        self.assertFalse(Path(m.RETURN_FILE).exists())
        return a,c

    def test_player_return_from_second_space_and_short_recommendations(self):
        self.cmd("space",1)
        self.cmd("pair",1)
        self.a.bili_page=2
        self.a.bili_has_next=True
        self.a._current_bili_raw=[dict(bvid="BV1",cid="5")]
        self.controller.save(lambda p,data:Path(p).write_bytes(data))
        a,c=self.player_return(8)
        self.assertTrue(a._current_bili_raw[-1]["has_more"])
        self.assertEqual((a.active_tab,c.ws.space,c.visible),(8,1,{1,8}))
        c.command("go",1)
        c.save(lambda p,data:Path(p).write_bytes(data))
        a,c=self.player_return(1,dict(source="bili",page=4,mode="recommend",
                                 items=[dict(bvid="BV2",cid="6")],quality="1080p60"))
        self.assertTrue(a.bili_has_next)
        self.assertEqual((a.active_tab,c.ws.space,c.visible),(1,1,{1,8}))
        self.assertEqual((a.bili_page,a.b0.bvid,a.bili_mode),(4,"BV2",3))
        self.assertEqual((c.ws.order[1].mode,c.ws.order[8].mode),(LEFT,RIGHT))

    def test_other_player_preserves_favourite_pagination(self):
        self.cmd("pair",1)
        self.a.bili_page,self.a.bili_mode,self.a.bili_has_next=2,1,False
        self.a._current_bili_raw=[dict(bvid="stale")]
        self.controller.save(lambda p,data:Path(p).write_bytes(data))
        a,c=self.player_return(8,favs=[dict(bvid=str(i)) for i in range(8)])
        self.assertEqual((a.bili_page,a.bili_fav_pages,a.b0.bvid),(2,2,"6"))
        self.assertEqual(c.visible,{1,8})

    def test_snap_companion_and_restore(self):
        self.cmd("go",0)
        self.cmd("go",5)
        self.cmd("layout",RIGHT)
        self.assertEqual((self.a.partner,self.controller.visible),(RIGHT,{5}))
        self.cmd("partner",2)
        self.assertEqual(self.controller.ws.order[2].mode,LEFT)
        self.assertEqual(self.a.active_tab,2)
        self.assertEqual(self.controller.visible,{5,2})
        self.cmd("layout",LEFT)
        self.cmd("layout",LEFT)
        self.assertFalse(self.a.partner)
        self.cmd("close",5)
        self.cmd("layout",LEFT)
        self.cmd("layout",LEFT)
        self.cmd("partner",-1)
        self.assertEqual(self.a.partner,0)
        self.assertEqual(self.controller.ws.order[2].mode,LEFT)

    def test_search_drafts_and_closed_windows_are_not_stored(self):
        self.cmd("go",1)
        self.a.bili_mode=2
        self.a._current_bili_raw=[{"bvid":"test"}]
        self.cmd("go",4)
        self.cmd("close",4)
        self.assertEqual(self.a.wifi_pass,"")
        self.controller.save(lambda p,data:Path(p).write_bytes(data))
        state=json.loads(self.path.read_bytes())
        self.assertNotIn("bili",state)
        self.assertEqual([w["tab"] for w in state["windows"]],[1])

    def test_remote_request_rejected_without_reading_or_queueing(self):
        m=load_controller()
        handler=Obj(path="/open",_send=Mock(),rfile=Mock())
        m.InputHandler.do_POST(handler)
        self.assertEqual(handler._send.call_args.args[0],403)
        handler.rfile.read.assert_not_called()
        self.assertTrue(m.UI_QUEUE.empty())
        handler.path="/status"
        m.InputHandler.do_GET(handler)
        info=json.loads(handler._send.call_args.args[-1])
        self.assertFalse(info["remote_enabled"])
        self.assertNotIn("last_url",info)

