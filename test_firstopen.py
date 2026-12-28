"""Replay accepted window commands before ACK, without a display or real I/O."""
import json
import queue
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import bili_login
import douyin_app as dy
from test_responsiveness import load_controller


class FirstOpenTests(unittest.TestCase):
    def setUp(self):
        m = self.m = load_controller()
        m.UI_BUDGET_S = 1
        m.slint.ListModel = list
        m.slint_mod.DouyinItem = SimpleNamespace
        self.thread = self.enterContext(patch("threading.Thread"))
        self.enterContext(patch.object(dy.source, "_request", side_effect=AssertionError("network")))
        self.discover = self.enterContext(patch.object(dy.source, "discover", return_value=[]))
        self.enterContext(patch.object(m, "load_state", return_value={"brightness": 28}))
        self.enterContext(patch.object(m, "load_favs", return_value=[]))
        a = self.a = m.App()
        self.thread.reset_mock()
        a._windows = SimpleNamespace(visible=set())
        a._motion = SimpleNamespace(pending=None, after=0, drag=None, command=self.defer,
                                    tick=Mock(), prime=Mock(), channel=lambda: None)
        a.fx_ready = a.mission_open = a.finder_open = a.popover = a.quick_open = False
        a.bili_login_open = a.dy_input = False
        a.bili_account = a.dy_link = ""
        a._dy = dy.Douyin(m.UI_QUEUE, m.slint, m.slint_mod, Mock())
        a._dy.jobs = queue.Queue()

    def defer(self, op, arg):
        self.a._motion.pending = (op, arg)

    def show(self, tab, *peers):
        self.a._motion.pending = None
        self.a.active_tab = tab
        self.a._windows.visible = {tab, *peers}

    def jobs(self, target):
        return [c.kwargs for c in self.thread.call_args_list if c.kwargs["target"] is target]

    def test_dock_coalesces_idle_work_but_not_audio_input_or_release(self):
        a=self.a
        a._music = Mock()
        a.poll_class = 2
        a._motion.channel = Mock(return_value=None)
        with patch.object(self.m.time,"monotonic",return_value=10.):
            a.drain_queue()
            a.drain_queue()
            self.assertEqual(a._motion.channel.call_count,1)
            self.assertEqual(a._music.poll.call_count,2)
            self.assertEqual(a._motion.tick.call_count,2)
            self.m.UI_QUEUE.put(("noop",))
            a.drain_queue()
            self.assertTrue(self.m.UI_QUEUE.empty())
            a.drain_queue()
            a.poll_class = 1
            a.drain_queue()
            self.assertEqual(a._motion.channel.call_count,4)

    def discovery(self):
        return next(c.kwargs["target"] for c in self.thread.call_args_list
                    if c.kwargs.get("name") == "douyin-load")

    def test_press_never_loads_and_confirmed_go_starts_personal_feed_before_ack(self):
        a = self.a
        a._login = bili_login.Login(self.m.UI_QUEUE, self.m.slint.Image)
        with patch.object(bili_login.account, "active", return_value=True) as local:
            a.wm_prime()
            local.assert_not_called()
            self.thread.assert_not_called()
            a.wm("go", 1)
            self.assertEqual(a.active_tab, -1)
            self.assertEqual(self.jobs(self.m.worker_load_bili)[0]["args"][1:], ("", 1, set(), None))
            a.drain_queue()
            self.show(1)
            a.drain_queue()
            a.wm("go", 1)
            local.assert_called_once()
            self.assertEqual(len(self.jobs(self.m.worker_load_bili)), 1)

    def test_dock_starts_content_only_on_open(self):
        a = self.a
        def dispatch(op, tab):
            self.assertEqual(op, "dock")
            action = "min" if a.active_tab == tab else "go"
            self.defer(action, tab)
            return action
        a._motion.command = dispatch
        with patch.object(a, "_open_content") as start:
            a.wm("dock", 1)
            start.assert_called_once_with((1,), 1)
            self.show(1)
            a.wm("dock", 1)
            self.assertEqual(a._motion.pending, ("min", 1))
            self.assertEqual(start.call_count, 1)

    def test_immediate_pair_loads_both_once_and_restored_pages_are_kept(self):
        a = self.a
        a._motion.command = lambda op, arg: self.show(1, 8)
        a.wm("pair", 1)
        self.assertEqual(self.jobs(self.m.worker_load_bili)[0]["args"][1:], ("", 1))
        self.assertEqual(a._dy.task, "first")
        a.drain_queue()
        self.thread.reset_mock()
        a._dy.restore(a, dict(items=[], page=1, mode="feed"))
        a.wm("pair", 1)
        self.assertEqual(a._dy.task, "init")
        self.assertEqual(self.thread.call_count, 1)

    def test_ime_prewarms_only_for_requested_keys_and_bili_search(self):
        a = self.a
        a.wm("go", 3)
        self.show(3)
        a.drain_queue()
        self.assertIsNone(a._ime_jobs)
        a.finder_open = True
        a._motion.command = lambda op, arg: setattr(a, "finder_keys", not a.finder_keys)
        a.ime_zh = False
        a.wm("keyboard", 0)
        self.assertIsNone(a._ime_jobs)
        a.wm("keyboard", 0)
        a.ime_zh = True
        a.wm("keyboard", 0)
        self.assertEqual(a._ime_jobs.get_nowait(), (None, ""))
        a.drain_queue()
        a.wm("keyboard", 0)
        a.finder_open = False
        a.drain_queue()
        self.assertTrue(a._ime_jobs.empty())
        a._bili_requested = True
        self.show(1)
        a.drain_queue()
        a.edit_bili_search(True)
        self.assertEqual(a._ime_jobs.get_nowait(), (None, ""))
        self.assertEqual(len(self.jobs(self.m.worker_ime)), 1)

    def test_douyin_first_request_runs_through_without_ui_roundtrip(self):
        a = self.a
        row = dict(id="7000000000000000001", title="first")
        a.wm("go", 8)
        self.discover.return_value = [row]
        with patch.object(dy, "_read_favs", return_value=[row]):
            self.discovery()()
            self.discover.assert_called_once_with(1, set())
        self.assertEqual(self.m.UI_QUEUE.qsize(), 2)
        self.assertEqual(a.active_tab, -1)
        a.drain_queue()  # Accepted and still waiting for the first window ACK.
        self.assertTrue(a.dy_list[0].fav)
        self.show(8)
        a.drain_queue()
        self.assertEqual(self.thread.call_count, 1)

    def test_cancel_during_likes_skips_network_and_late_results(self):
        a = self.a
        a.wm("go", 8)
        def leave():
            self.show(5)
            a.drain_queue()
            return []
        with patch.object(dy, "_read_favs", side_effect=leave):
            self.discovery()()
            self.discover.assert_not_called()
        a.drain_queue()
        self.assertFalse(a._dy.started or a.dy_loading or a._dy.items)

    def test_deferred_share_wins_over_already_queued_first_recommendations(self):
        a = self.a
        a.wm("go", 8)
        self.show(8)
        a.dy_input, a.dy_link = True, "7000000000000000002"
        a.dy_action("share", a.dy_link)
        self.discover.return_value = [dict(id="7000000000000000001")]
        with patch.object(dy, "_read_favs", return_value=[]):
            self.discovery()()
        a.drain_queue()
        self.assertEqual(a._dy.task, "share")
        self.assertFalse(a._dy.items)

    def test_splits_share_one_decode_and_hold_thumbnails_until_paint(self):
        a = self.a
        self.show(8, 1)
        a._bili_requested = a._dy.started = True
        a._pending_covers = {0: "b"}
        a._dy.pending = {"id": "d"}
        a._decode_one_cover = Mock()
        a._dy.decode_one_cover = Mock(side_effect=a._dy.pending.clear)
        a._motion.after = 1
        a.drain_queue()
        a._decode_one_cover.assert_not_called()
        a._dy.decode_one_cover.assert_not_called()
        a._motion.after = 0
        a.drain_queue()
        a._dy.decode_one_cover.assert_called_once()
        a._decode_one_cover.assert_not_called()
        a.drain_queue()
        a._decode_one_cover.assert_called_once()

    def test_player_handoff_uses_live_brightness_for_both_sources(self):
        a = self.a
        a._exit = Mock()
        a.muted = True
        with patch.object(self.m, "atomic_write") as write:
            for source, brightness in (("bili", 28), ("douyin", 51)):
                a.brightness = brightness
                a._launch_feed({"source": source})
                self.assertEqual(json.loads(write.call_args.args[1]),
                                 dict(source=source, brightness=brightness, volume=0))
        self.assertEqual(a._exit.call_count, 2)
