"""Exercise the native Computer window without a network or a real display."""
from io import BytesIO
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from linkpad_bridge import Bridge, DISCOVERY, TAB


def worker(data=b"", finished=True):
    child = Mock(stdout=BytesIO(data), stdin=BytesIO())
    child.poll.return_value = 0 if finished else None
    return child


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch("linkpad_bridge.time.monotonic", return_value=10))
        self.spawn = self.enterContext(patch("linkpad_bridge.subprocess.Popen"))
        self.w = SimpleNamespace(active_tab=TAB, mission_open=False, finder_open=False,
                                 popover=False, partner=False, link_busy=False, link_code="",
                                 link_state="looking", wall_style=0, _desk=Mock(), wm=Mock())
        self.bridge = Bridge()
        self.bridge.start = Mock()
        self.bridge.kill = Mock()

    def test_busy_phone_then_ready_requires_tap(self):
        self.spawn.side_effect = [worker(b'["busy","PC",""]'), worker(b'["paired","PC",""]')]
        for _ in range(2):
            self.bridge.poll(self.w)
        self.assertEqual(self.w.link_state, "busy")
        self.bridge.action(self.w, "link-start")
        self.bridge.start.assert_not_called()
        self.clock.return_value += 4
        for _ in range(2):
            self.bridge.poll(self.w)
        self.assertTrue(self.w.link_paired)
        self.assertEqual(self.spawn.call_args.args[0], DISCOVERY)
        self.clock.return_value += 14
        self.bridge.poll(self.w)
        self.assertEqual(self.spawn.call_count, 2)
        self.bridge.start.assert_not_called()
        self.bridge.action(self.w, "link-start")
        self.bridge.start.assert_called_once_with(self.w)

    def test_hidden_window_cancels_probe_and_discards_late_result(self):
        p = self.spawn.return_value = worker(b'["ready","PC",""]', False)
        self.bridge.poll(self.w)
        self.w.active_tab = 0
        self.bridge.poll(self.w)
        p.kill.assert_called_once()
        p.poll.return_value = 0
        self.bridge.poll(self.w)
        self.assertTrue(p.stdout.closed)
        self.assertEqual(self.w.link_state, "looking")
        self.clock.return_value += 120
        self.bridge.poll(self.w)
        self.assertEqual(self.spawn.call_count, 1)

    def test_cancel_ignores_pending_code_and_late_frame(self):
        self.bridge.deadline = 90
        p = self.bridge.child = worker(b'["code","123456"]\n["frame",""]\n')
        self.w.link_busy = True
        self.bridge.action(self.w, "link-stop")
        self.bridge.poll(self.w)
        self.assertTrue(p.stdin.closed)
        self.assertFalse(self.w.link_busy)
        self.assertEqual(self.w.link_code, "")
        self.assertEqual(self.w._desk.mock_calls, [])
        self.w.wm.assert_not_called()

    def test_video_owns_display_only_between_first_frame_and_exit(self):
        self.bridge.deadline = 90
        p = self.bridge.child = worker(b'["frame",""]\n["frame",""]\n["shown",""]\n', False)
        self.bridge.poll(self.w)
        self.assertEqual(p.stdin.getvalue(), b"show\n")
        self.w._desk._stop_overlay.assert_called_once()
        self.w._desk.choose.assert_not_called()
        p.poll.return_value = 0
        self.bridge.poll(self.w)
        self.spawn.assert_not_called()
        self.assertIsNone(self.bridge.child)
        self.assertFalse(self.bridge.leased)
        self.w._desk.choose.assert_called_once_with(self.w, "anime")
        self.w.wm.assert_called_once_with("min", TAB)

    def test_connection_error_returns_wallpaper_and_keeps_retry_visible(self):
        self.bridge.leased = self.bridge.had_screen = True
        self.bridge.child = worker(b'["error","offline"]\n')
        self.bridge.poll(self.w)
        self.w._desk.choose.assert_called_once_with(self.w, "anime")
        self.w.wm.assert_not_called()
        self.assertEqual(self.w.link_state, "error")
        self.assertEqual(self.w.link_status, "offline")
