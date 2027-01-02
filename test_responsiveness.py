"""Offline tests. No display, link to the box, external commands, or Slint bindings needed."""
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


class FakeWindow:
    clock_text = date_text = finder_text = bili_status = ""
    wall_busy = plane_ready = False
    finder_open = finder_keys = False
    pinyin_buf = bili_query = ""
    bili_mode = 0
    bili_page = 1
    ime_zh = True
    kb_shift = False
    bili_search_open = False


class TestDictionaryProcess(unittest.TestCase):
    def test_child_protocol_eof_and_no_graphics_import(self):
        # A deterministic stand-in exercises the real subprocess entry point
        # without needing the dictionary, display, or a Slint installation.
        source = """
import runpy, sys, types
sys.modules["pinyin_ime"] = types.SimpleNamespace(get_candidates=lambda buf, limit: ["你", buf])
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        result = subprocess.run(
            [sys.executable, "-B", "-c", source, str(Path(__file__).with_name("main.py")),
             "--ime-worker", str(os.getpid())],
            text=True, input='"ni"\n"hao"\n', capture_output=True, check=True, timeout=10,
        )
        self.assertEqual([json.loads(line) for line in result.stdout.splitlines()], [["你", "ni"], ["你", "hao"]])


def load_controller():
    ui = SimpleNamespace(SlintOS=FakeWindow, BiliItem=SimpleNamespace)
    slint = SimpleNamespace(
        load_file=lambda *a, **kw: ui, callback=lambda fn: fn, Image=Mock(),
        Timer=Mock(), TimerMode=SimpleNamespace(Repeated=1),
    )
    spec = importlib.util.spec_from_file_location("controller", Path(__file__).with_name("main.py"))
    controller = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, slint=slint, pinyin_ime=Mock()), \
            patch("os.makedirs"), patch("builtins.open", side_effect=FileNotFoundError):
        spec.loader.exec_module(controller)
    return controller


class TestController(unittest.TestCase):
    def setUp(self):
        self.m = load_controller()
        self.m.UI_BUDGET_S = 1  # Keep results deterministic on a busy test machine.
        self.m.UI_QUEUE = queue.Queue()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for name in ("STATE_FILE", "PLAY_FILE", "WEB_FILE", "LINKPAD_FILE", "FAVS_FILE", "SLEEP_FILE"):
            setattr(self.m, name, str(Path(temp.name) / name))
        self.thread = self.enterContext(patch("threading.Thread"))
        self.exit = self.enterContext(patch("os._exit"))
        self.m.subprocess = Mock()
        self.app = self.m.App(start_tab=-1)

    def workers(self, fn):
        return [c.kwargs for c in self.thread.call_args_list if c.kwargs["target"] is fn]

    def test_get_ip_ignores_wireguard_and_virtual_links(self):
        self.m.subprocess.check_output.return_value=(
            "1: wg0 inet 198.51.100.7/24\n2: docker0 inet 172.17.0.1/16\n"
            "3: wlan0 inet 192.0.2.10/24 scope global")
        self.assertEqual(self.m.get_ip(),"192.0.2.10")

    def test_wireguard_address_is_live_and_optional(self):
        with patch.object(self.m, "wg_interface") as interface:
            interface.return_value = ipaddress.IPv4Interface("198.51.100.7/24")
            self.assertEqual(self.m.get_wg_ip(), "198.51.100.7")
            for error in (ImportError, OSError, ValueError):
                interface.side_effect = error
                self.assertEqual(self.m.get_wg_ip(), "未连接")
        self.m.subprocess.check_output.assert_not_called()

    def test_wireguard_diagnostic_needs_an_explicit_ipv4(self):
        for value in (None, "", "host.invalid", "::1", "-V", "224.0.0.1", "127.0.0.1", "0.0.0.0"):
            with self.subTest(value=value), patch.dict(os.environ, {}, clear=True):
                if value is not None:
                    os.environ["SLINT_WG_PC"] = value
                self.m.worker_diagnostic("ping_wg_pc")
                event = self.m.UI_QUEUE.get_nowait()
                self.assertEqual(event[:2], ("diagnostic", "ping_wg_pc"))
                self.assertIn("SLINT_WG_PC", event[2])
                self.assertEqual(event[2], event[3])
        self.m.subprocess.check_output.assert_not_called()

    def test_wireguard_diagnostic_stays_on_wg0(self):
        run = self.m.subprocess.check_output
        run.return_value = "time=9 ms"
        with patch.dict(os.environ, SLINT_WG_PC=" 198.51.100.8 "):
            self.m.worker_diagnostic("ping_wg_pc")
            event = self.m.UI_QUEUE.get_nowait()
            self.assertIn("9 ms", event[2])
            self.assertIn("198.51.100.8", event[3])
            run.assert_called_once_with(["ping", "-c", "1", "-W", "2", "-I", "wg0", "198.51.100.8"],
                                        text=True, timeout=4)
            run.side_effect = OSError
            self.m.worker_diagnostic("ping_wg_pc")
            self.assertIn("无法连接 198.51.100.8", self.m.UI_QUEUE.get_nowait()[3])

    def test_music_ack_from_ui_only_and_no_cross_window_delivery(self):
        future = self.m.concurrent.futures.Future
        link = {"field":"bind","action":"type","text":"https://example.invalid/hello.json"}
        reply = future()
        self.m.UI_QUEUE.put(("phone_input",link,reply))
        self.app.drain_queue()
        self.assertFalse(reply.result(timeout=.1)["ok"])
        self.assertEqual(self.app.finder_text,"")
        self.app.music_open=True
        self.app._music=Mock()
        ack={"ok":False,"private":True,"error":"请检查曲库格式"}
        self.app._music.phone.return_value=ack
        reply = future()
        self.m.UI_QUEUE.put(("phone_input",link,reply))
        self.assertFalse(reply.done())
        self.app.drain_queue()
        self.assertEqual(reply.result(timeout=.1),ack)
        stale = future()
        self.m.UI_QUEUE.put(("phone_input",link,stale))
        stale.cancel()
        self.app.drain_queue()
        self.app._music.phone.assert_called_once_with(link)

    def test_desktop_starts_without_network_or_video_work_on_ui(self):
        self.assertFalse(self.m.subprocess.mock_calls)
        self.assertEqual(self.app.active_tab, -1)
        self.assertRegex(self.app.clock_text, r"^\d\d:\d\d$")
        self.assertIn("星期", self.app.date_text)
        self.assertFalse(self.workers(self.m.worker_load_bili))
        self.app.active_tab = 1
        self.app.drain_queue()
        self.app.load_bili(1)
        self.assertEqual(len(self.workers(self.m.worker_load_bili)), 1)

    def test_old_video_and_old_page_cannot_take_over(self):
        self.app.active_tab = 1
        self.app.load_bili(1)
        feed = self.app._feed
        self.app.show_bili_favs()
        self.m.UI_QUEUE.put(("bili", feed, "stale", 1, [{"bvid": "old"}]))
        self.app.play_bili("a", "42", "A")
        self.app.active_tab = 2
        self.m.UI_QUEUE.put(("play", self.app._play_token, "test", "A", ""))
        reply = self.m.concurrent.futures.Future()
        self.m.UI_QUEUE.put(("phone_input", {"action": "type", "text": "接着输入"},reply))
        self.app.drain_queue()
        self.assertTrue(feed.is_set())
        self.assertEqual(self.app.b0.bvid, "")
        self.assertFalse(reply.result(timeout=.1)["ok"])
        self.assertEqual(self.app.finder_text, "")
        self.exit.assert_not_called()

    def test_cover_decode_budget_and_playback_handoff(self):
        self.app.active_tab = 1
        self.app.load_bili(1)
        feed = self.app._feed
        self.m.UI_QUEUE.put(("bili", feed, "ok", 1, [{"bvid": "a"}, {"bvid": "b"}]))
        for ch in "ab":
            self.m.UI_QUEUE.put(("cover", feed, ch, ch + ".jpg"))
        self.app.drain_queue()
        self.assertTrue(self.app.b0.has_cover)
        self.assertFalse(self.app.b1.has_cover)
        self.app.drain_queue()
        self.assertTrue(self.app.b1.has_cover)
        self.app.play_bili("a", "42", "A")
        self.app.play_bili("b", "43", "B")
        for call in self.workers(self.m.worker_play_bili):
            token, bvid, _, title = call["args"]
            self.m.UI_QUEUE.put(("play", token, bvid, title, ""))
        self.app.drain_queue()
        self.exit.assert_called_once_with(0)
        self.assertEqual(json.loads(Path(self.m.PLAY_FILE).read_text())["title"], "B")

    def test_missing_headphones_keep_bili_in_place_and_allow_retry(self):
        self.app.active_tab = 1
        self.app._bili_requested = True
        self.app.play_bili("demo", "8", "视频")
        args = self.workers(self.m.worker_play_bili)[0]["args"]
        with patch.object(self.m, "fetch_bili_play_url", return_value="sample"), \
                patch("bt_audio.playback_device", return_value="null"):
            self.m.worker_play_bili(*args)
        self.app.drain_queue()
        self.assertIn("重连", self.app.bili_status)
        self.assertTrue(self.app.bili_retry_ready)
        self.exit.assert_not_called()
        self.assertFalse(Path(self.m.PLAY_FILE).exists())

    def test_bluetooth_scan_does_not_override_user_connection(self):
        self.m.slint.ListModel = list
        self.m.slint_mod.BtItem = SimpleNamespace
        self.app.active_tab, self.app.settings_subtab = 4, 1
        self.app.bt_enabled = True
        self.app.scan_bt()
        token = self.app._bt_token
        self.assertTrue(self.app.bt_scanning)
        self.assertFalse(self.app.bt_busy)
        self.app.connect_bt("sample", "耳机")
        self.assertTrue(token.is_set())
        self.assertTrue(self.app.bt_busy)
        done = self.app._bt_token
        self.m.UI_QUEUE.put(("bt", done, (True, False, "耳机", [{"name": "耳机"}]), "就绪", True))
        self.m.UI_QUEUE.put(("bt", token, (True, True, "扬声器", []), "已停止搜索", True))
        self.app.drain_queue()
        self.assertEqual(self.app.bt_output, "耳机")
        self.assertEqual(self.app.bt_status, "就绪")
        self.assertFalse(self.app.bt_busy)
        self.app.scan_bt()
        scan = self.app._bt_token
        self.app.active_tab = -1
        self.app.drain_queue()
        self.assertTrue(scan.is_set())

    def test_quick_speaker_bypasses_bluez_even_during_discovery_and_reopens_music(self):
        import bt_audio
        self.m.slint.ListModel = list
        self.m.slint_mod.BtItem = SimpleNamespace
        self.app.quick_open = self.app.bt_enabled = True
        self.app._music = Mock()
        self.app._bt_view = (True, False, "耳机", [dict(name="耳机", mac="A", selected=True,
                              ready=True, connected=True, audio=True, paired=True)])
        self.app.scan_bt()
        scan = self.app._bt_token
        self.app.speaker_output()
        self.assertTrue(scan.is_set())
        with patch.object(bt_audio, "Bluetooth") as bus, patch.object(bt_audio, "select_output") as select:
            self.m.worker_bt(*self.workers(self.m.worker_bt)[-1]["args"])
            self.app.drain_queue()
            bus.assert_not_called()
            select.assert_called_once_with("speaker")
        self.assertTrue(self.app._bt_visible and self.app.bt_speaker)
        self.assertFalse(self.app.bt_outputs[0].selected)
        self.app._music.player.output_changed.assert_called_once()

    def test_first_bus_failure_does_not_claim_speaker_or_disable_switch_back(self):
        import bt_audio
        self.m.slint.ListModel = list
        self.m.slint_mod.BtItem = SimpleNamespace
        with patch.object(bt_audio, "Bluetooth", side_effect=OSError), \
                patch.object(bt_audio, "preference", return_value="unavailable"), patch("builtins.print"):
            self.m.worker_bt(*self.workers(self.m.worker_bt)[-1]["args"])
            self.app.drain_queue()
        self.assertFalse(self.app.bt_enabled or self.app.bt_speaker or self.app.bt_busy)
        self.assertIn("暂停外放", self.app.bt_output)
        self.app.speaker_output()
        self.assertEqual(self.workers(self.m.worker_bt)[-1]["args"][1], "speaker")

    def test_test_sound_respects_mute_and_music_ownership(self):
        self.app.bt_busy = False
        before = len(self.workers(self.m.worker_bt))
        self.app.muted = True
        self.app.test_output()
        self.assertIn("静音", self.app.bt_status)
        self.app.muted = False
        self.app._music = Mock()
        for state in ("paused", "loading", "playing"):
            self.app._music.player.snapshot.return_value.state = state
            self.app.test_output()
        self.assertEqual(len(self.workers(self.m.worker_bt)), before)
        self.app._music.player.snapshot.return_value.state = "stopped"
        self.app.test_output()
        self.assertEqual(self.workers(self.m.worker_bt)[-1]["args"][1:], ("test", self.app.volume))

    def test_favorites_page_boundaries_and_remove_last_item(self):
        self.app.active_tab = 1
        self.m.save_favs([{"bvid": f"item{i}"} for i in range(13)])
        self.app.show_bili_favs()
        self.app.turn_bili_page(-1)
        self.assertEqual((self.app.bili_page, self.app.b0.bvid), (1, "item0"))
        self.app.turn_bili_page(1)
        self.assertEqual((self.app.b0.bvid, self.app.b5.bvid), ("item6", "item11"))
        self.app.turn_bili_page(1)
        self.app.turn_bili_page(1)
        self.assertEqual((self.app.bili_page, self.app.b0.bvid, self.app.b1.bvid), (3, "item12", ""))
        self.assertFalse(self.app.bili_has_next)
        self.app.toggle_bili_fav("item12", "", "", "", "")
        self.assertEqual((self.app.bili_page, self.app.bili_fav_pages, self.app.b5.bvid), (2, 2, "item11"))
        self.assertEqual(len(self.m.load_favs()), 12)
        self.assertFalse(self.workers(self.m.worker_load_bili))

    def test_cancel_search_restores_query_and_discards_late_ime(self):
        self.app.active_tab = 1
        self.app.search_bili("科技", 2)
        items = [{"bvid": str(i)} for i in range(6)]
        self.m.UI_QUEUE.put(("bili", self.app._feed, "ok", 2, items))
        self.app.drain_queue()
        self.app.edit_bili_search(True)
        self.app.run_action("bili_clear")
        self.assertEqual(self.app.bili_query, "")
        pending = self.type_pinyin("ni", "bili")
        self.app.run_action("bili_space")
        self.app.edit_bili_search(False)
        self.m.UI_QUEUE.put(("ime", pending, "ni", ["你"]))
        self.app.drain_queue()
        self.assertEqual(self.app.bili_query, "科技")
        self.app.turn_bili_page(1)
        self.assertEqual(self.workers(self.m.worker_load_bili)[-1]["args"][1:], ("科技", 3))

    def test_feed_failure_retry_and_cancel_preserve_visible_items(self):
        self.app.active_tab = 1
        self.app.load_bili(1)
        self.m.UI_QUEUE.put(("bili", self.app._feed, "ok", 1, [{"bvid": "current"}]))
        self.app.drain_queue()
        self.app.search_bili("音乐", 1)
        with patch.object(self.m, "fetch_bili_search", side_effect=TimeoutError):
            self.m.worker_load_bili(self.app._feed, "音乐", 1)
        self.app.drain_queue()
        self.assertTrue(self.app.bili_retry_ready)
        self.assertFalse(self.app.bili_loading)
        self.assertEqual(self.app.b0.bvid, "current")
        self.app.retry_bili()
        self.assertEqual(self.workers(self.m.worker_load_bili)[-1]["args"][1:], ("音乐", 1))
        late = self.app._feed
        self.app.play_bili("current", "", "A")
        self.assertFalse(self.workers(self.m.worker_play_bili))
        self.app.cancel_bili_task()
        self.m.UI_QUEUE.put(("bili", late, "late", 1, [{"bvid": "late"}]))
        self.app.drain_queue()
        self.assertTrue(late.is_set())
        self.assertFalse(self.app.bili_loading)
        self.assertEqual(self.app.b0.bvid, "current")

    def test_play_failure_retry_cancel_cannot_launch_or_toggle_favorites(self):
        self.app.active_tab = 1
        self.app.show_bili_favs()
        for _ in range(3):
            self.app.play_bili("a", "42", "A")
        self.assertEqual(len(self.workers(self.m.worker_play_bili)), 1)
        self.app.toggle_bili_fav("a", "42", "A", "", "")
        self.assertEqual(self.app.bili_fav_count, 0)
        first = self.app._play_token
        self.m.UI_QUEUE.put(("play", first, None, "A", "unavailable"))
        self.app.drain_queue()
        self.assertTrue(self.app.bili_retry_ready)
        self.app.retry_bili()
        second = self.app._play_token
        self.assertIsNot(first, second)
        self.m.UI_QUEUE.put(("play", first, "old", "A", ""))
        self.app.drain_queue()
        self.assertEqual(self.app.bili_playing, "a")
        self.app.cancel_bili_task()
        self.m.UI_QUEUE.put(("play", second, "late", "A", ""))
        self.app.drain_queue()
        self.assertFalse(self.app.bili_playing)
        self.exit.assert_not_called()

    def test_failed_favorite_write_preserves_old_record(self):
        self.app.active_tab = 1
        self.m.save_favs([{"bvid": "kept"}])
        self.app.show_bili_favs()
        with patch.object(self.m, "atomic_write", side_effect=OSError):
            self.app.toggle_bili_fav("kept", "", "", "", "")
        self.assertEqual(self.app.bili_fav_count, 1)
        self.assertTrue(self.app.b0.fav)
        self.assertEqual(self.m.load_favs(), [{"bvid": "kept"}])

    def test_color_mode_changes_in_place_and_dock_motion_survives(self):
        self.app.apply_theme(0, True)
        self.assertTrue(self.app.light_mode)
        self.app.motion = False
        self.app.run_action("motion")
        self.app._flush_state()
        saved = json.loads(Path(self.m.STATE_FILE).read_text())
        self.assertTrue(saved["light_mode"])
        self.assertFalse(saved["dock_motion"])
        self.exit.assert_not_called()

    def test_sliders_merge_and_sleep_flushes_without_waiting(self):
        for volume in range(1, 73):
            self.app.set_volume(volume, False)
            self.app.set_brightness(volume)
        self.assertFalse(Path(self.m.STATE_FILE).exists())
        self.app.drain_queue()
        calls = self.workers(self.m.worker_apply_volume)
        self.assertEqual([c["args"] for c in calls], [(72,)])
        self.app.set_volume(30, True)
        self.app.sleep_screen()
        saved = json.loads(Path(self.m.STATE_FILE).read_text())
        self.assertEqual((saved["volume"], saved["muted"], saved["brightness"]), (30, True, 72))

    def test_diagnostics_and_scans_coalesce_repeated_taps(self):
        for _ in range(10):
            self.app.run_action("ping_wg_pc")
            self.app.scan_wifi()
        self.assertFalse(self.m.subprocess.mock_calls)
        self.assertEqual(len(self.workers(self.m.worker_diagnostic)), 1)
        self.assertEqual(len(self.workers(self.m.worker_scan_wifi)), 1)
        for c in self.thread.call_args_list:
            self.assertIsNone(getattr(c.kwargs["target"], "__self__", None))
            self.assertNotIn(self.app, c.kwargs.get("args", ()))

    def type_pinyin(self, raw, target="kb"):
        for ch in raw:
            self.app.run_action(f"{target}_char:{ch}")
        return self.app._ime_current

    def test_tv_search_accepts_printable_keys_and_candidate_numbers_only_in_search(self):
        a = self.app
        a.active_tab = 1
        a.mission_open = a.bili_login_open = a.quick_open = a.popover = False
        a.bili_text("a")
        self.assertFalse(a.pinyin_buf)
        a.bili_search_open = True
        a.bili_text("n")
        a.bili_text("i")
        self.assertEqual(a.pinyin_buf, "ni")
        self.m.UI_QUEUE.put(("ime", a._ime_current, "ni", ["你", "尼"]))
        a.drain_queue()
        a.bili_text("2")
        self.assertEqual((a.pinyin_buf, a.bili_query), ("", "尼"))
        a.ime_zh = False
        for key in ("A", "7", "\x1b", "\n"):
            a.bili_text(key)
        a.quick_open = True
        a.bili_text("x")
        self.assertEqual(a.bili_query, "尼A7")

    def test_film_submit_waits_for_pinyin_and_stays_out_of_bili(self):
        a = self.app
        a._hall = Mock(pending=[])
        a.film_open = a.film_typing = True
        a.film_scan = False
        a.film_genre, a.film_query = "tv", ""
        for key in "xiyouji":
            a.film_text(key)
        token = a._ime_current
        a.film_action("submit", 0)
        a._hall.start.assert_not_called()
        self.m.UI_QUEUE.put(("ime", token, "xiyouji", ["西游记"]))
        a.drain_queue()
        a._hall.start.assert_called_once_with(a, ("tv", "西游记", 1))
        self.assertFalse(a.film_typing or a.bili_query or self.workers(self.m.worker_load_bili))

    def test_phone_film_search_does_not_receive_private_music_field(self):
        a = self.app
        a._hall = Mock(pending=[])
        a.film_open = a.film_typing = True
        a.film_scan = False
        a.film_genre, a.film_query = "movie", ""
        self.m.UI_QUEUE.put(("phone_input", dict(action="type", text="private", field="url")))
        self.m.UI_QUEUE.put(("phone_input", dict(action="type", text="电影", enter=True)))
        a.drain_queue()
        a._hall.start.assert_called_once_with(a, ("movie", "电影", 1))

    def test_ime_discards_stale_candidates_and_handles_backspace(self):
        self.app.finder_open = self.app.finder_keys = True
        n = self.type_pinyin("n")
        ni = self.type_pinyin("i")
        self.assertTrue(n.is_set())
        self.assertEqual(len(self.workers(self.m.worker_ime)), 1)
        self.m.UI_QUEUE.put(("ime", ni, "ni", ["你"]))
        self.m.UI_QUEUE.put(("ime", n, "n", ["那"]))
        self.app.drain_queue()
        self.assertEqual(self.app.cand0, "你")
        self.app.run_action("kb_back")
        self.assertEqual((self.app.pinyin_buf, self.app.cand0), ("n", ""))
        n = self.app._ime_current
        self.app.run_action("kb_space")
        self.app.run_action("kb_back")
        self.assertTrue(n.is_set())
        self.m.UI_QUEUE.put(("ime", n, "n", ["那"]))
        self.app.drain_queue()
        self.assertFalse(self.app.finder_text)

    def test_ime_two_fast_words_then_hide_keys_and_close_spotlight(self):
        from test_window_controller import Model
        from window_controller import Controller
        a = self.app
        a.screen_w, a.screen_h = 1138, 853
        a.quick_open = a.look_open = a.bili_login_open = a.mission_open = a.popover = False
        a._windows = wm = Controller(a, SimpleNamespace(ListModel=Model),
                                    SimpleNamespace(Pane=SimpleNamespace, Tile=SimpleNamespace),
                                    -1, self.m.STATE_FILE)
        wm.command("search",0)
        wm.command("keyboard",0)
        first = self.type_pinyin("ni")
        self.m.UI_QUEUE.put(("phone_input", {"action":"key","key":"space"}))
        a.drain_queue()
        second = self.type_pinyin("hao")
        wm.command("keyboard",0)
        self.assertTrue(a.finder_open)
        self.assertFalse(a.finder_keys)
        self.assertEqual(a.finder_text, "nihao")
        self.m.UI_QUEUE.put(("ime", first, "ni", ["你"]))
        a.drain_queue()
        self.assertEqual(a.finder_text, "你hao")
        self.m.UI_QUEUE.put(("ime", second, "hao", ["好"]))
        self.m.UI_QUEUE.put(("phone_input", {"action":"type","text":"呀"}))
        a.drain_queue()
        self.assertEqual(a.finder_text, "你好呀")
        wm.command("keyboard",0)
        last = self.type_pinyin("ma")
        a.run_action("kb_space")
        wm.command("dismiss",0)
        wm.command("dismiss",0)
        self.assertTrue(last.is_set())
        wm.command("search",0)
        self.m.UI_QUEUE.put(("ime", last, "ma", ["吗"]))
        a.drain_queue()
        self.assertEqual(a.finder_text, "")
        self.assertEqual(a.active_tab, -1)

    def test_ime_search_waits_for_space_and_clear_cancels(self):
        self.app.active_tab = 1
        self.app.bili_search_open = True
        first = self.type_pinyin("ni", "bili")
        self.app.run_action("bili_space")
        self.app.search_bili(self.app.bili_query, 1)
        self.assertFalse(self.workers(self.m.worker_load_bili))
        self.m.UI_QUEUE.put(("ime", first, "ni", ["你"]))
        self.app.drain_queue()
        self.assertEqual(self.workers(self.m.worker_load_bili)[0]["args"][1:], ("你", 1))
        second = self.type_pinyin("hao", "bili")
        self.app.run_action("bili_space")
        self.app.run_action("bili_clear")
        self.m.UI_QUEUE.put(("ime", second, "hao", ["好"]))
        self.app.drain_queue()
        self.assertEqual(self.app.bili_query, "")


if __name__ == "__main__":
    unittest.main()
