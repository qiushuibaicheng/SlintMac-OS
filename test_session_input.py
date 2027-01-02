"""Replay panel and remote evdev records without opening any system devices."""
import io
import unittest
from unittest.mock import Mock, call, patch

import feed_session
import launcher
import session_input as si


def node(name, handlers):
    return f'N: Name="{name}"\nH: Handlers={handlers}\n\n'


BOARD = node("bt-powerkey", "kbd event1") + node("ffa90030.pwm", "kbd event0")
KEYS = node("ESP32-TV-Remote Keyboard", "sysrq kbd event2")
MOUSE = node("ESP32-TV-Remote Mouse", "event3 mouse0")
WEB = node("RK3528-Web-Touchpad-KB", "kbd mouse1 event4")
REMOTE = BOARD + MOUSE + KEYS + WEB
PANEL = node("UsbHID SingWon-CTP", "sysrq kbd event5") + node("UsbHID SingWon-CTP", "event11 mouse2")


def event(kind, code, value, ms=0):
    return si.INPUT_EVENT.pack(ms // 1000, ms % 1000 * 1000, kind, code, value)


def move(dx, dy, ms):
    return event(2, 0, dx, ms) + event(2, 1, dy, ms) + event(0, 0, 0, ms)


class TestSessionInput(unittest.TestCase):
    def setUp(self):
        self.nodes = REMOTE
        self.streams = {}

        def fake_open(path, *args, **kwargs):
            if path == "/proc/bus/input/devices":
                return io.StringIO(self.nodes)
            number = int(path.removeprefix("/dev/input/event"))
            stream = self.streams[number] = Mock()
            stream.name = path
            stream.fileno.return_value = number
            return stream

        self.enterContext(patch("builtins.open", side_effect=fake_open))
        self.enterContext(patch("swipe_input.fcntl", None))
        self.clock = self.enterContext(patch.object(si.time, "monotonic", return_value=42))
        self.read = self.enterContext(patch.object(si.os, "read"))

    def test_panel_is_exclusive_and_swipes_still_use_absolute_coordinates(self):
        self.nodes += PANEL
        self.read.return_value = (
            event(1, 330, 1) + event(3, 0, 520) + event(3, 1, 420) + event(0, 0, 0)
            + event(3, 1, 100, 50) + event(0, 0, 0, 50)
            + event(1, 330, 0, 100) + event(0, 0, 0, 100))
        with si.SessionInputs(feed=True) as inputs:
            self.assertEqual(inputs.fds(), [11])
            self.assertEqual(inputs.actions(11), ["next"])
            self.assertEqual(list(self.streams), [11])
        self.streams[11].close.assert_called_once()

    def test_split_remote_and_combined_web_controls_do_not_leak_into_linkpad(self):
        with self.assertRaises(OSError):
            launcher.find_touch_device()
        with si.SessionInputs() as inputs:
            self.assertCountEqual(inputs.fds(), [2, 3, 4])
            for fd, code in ((2, 30), (2, 1), (2, 158), (3, 272), (4, 273), (4, 28)):
                self.read.return_value = event(1, code, 1)
                self.assertEqual(inputs.actions(fd), ["exit"])
        for stream in self.streams.values():
            stream.close.assert_called_once()

    def test_remote_wakes_black_screen_on_click_or_key_only(self):
        noise = event(2, 0, 20) + event(2, 8, -1) + event(1, 272, 0) + event(1, 28, 2)
        for fd, code in ((3, 272), (2, 28), (4, 1)):
            self.read.side_effect = [noise, event(1, code, 1)]
            with patch.object(launcher.select, "select", side_effect=[([3], [], []), ([fd], [], [])]), \
                    patch.object(launcher, "black_framebuffer") as black:
                launcher.sleep_until_touch()
                black.assert_called_once()

    def test_keyboard_mouse_and_media_feed_actions(self):
        with si.SessionInputs(feed=True) as inputs:
            self.assertCountEqual(inputs.fds(), [2, 3, 4])
            for action, codes in (("exit", (1, 14, 158, 172, 273)), ("pause", (28, 57, 164, 272)),
                                  ("prev", (103, 165)), ("next", (108, 163)), ("progress", (23,)),
                                  ("skip -10", (105,)), ("skip 10", (106,))):
                for code in codes:
                    self.read.return_value = event(1, code, 1) + event(1, code, 2) + event(1, code, 0)
                    self.assertEqual(inputs.actions(3 if code >= 272 else 2), [action])
            self.read.return_value = event(0, 3, 0) + event(1, 1, 1) + event(0, 0, 0) + event(1, 30, 1)
            self.assertEqual(inputs.actions(4), [])

    def test_mouse_click_waits_for_release_and_ignores_launch_release_or_vertical_drag(self):
        with si.SessionInputs(feed=True) as inputs:
            inputs.fds()
            down = event(1, 272, 1)
            up = event(1, 272, 0, 120)
            self.read.side_effect = [up, down, move(3, -1, 30), up,
                                     down + move(12, 20, 70) + up, down + event(1, 272, 0, 800)]
            self.assertEqual([inputs.actions(3) for _ in range(6)], [[], [], [], ["pause"], [], []])

    def test_drag_uses_cumulative_raw_displacement_and_flushes_before_release(self):
        for fd in (3, 4):  # Split BLE mouse, combined Web keyboard/pointer.
            with self.subTest(fd=fd), si.SessionInputs(feed=True, width=1280) as inputs:
                inputs.fds()
                self.read.side_effect = [
                    event(1, 272, 1) + move(3, 0, 5) + move(61, -2, 10),
                    move(64, 0, 15), move(0, 3, 52), move(-128, 0, 57) + move(-64, 1, 60),
                    event(1, 272, 0, 62), event(1, 272, 0, 64)]
                self.assertEqual([inputs.actions(fd) for _ in range(6)],
                                 [["drag 62"], [], ["drag 125"], [], ["drag -62", "drop"], []])

    def test_drag_clamps_at_one_duration_and_never_turns_into_click_on_reversal(self):
        with si.SessionInputs(feed=True, width=1920) as inputs:
            inputs.fds()
            self.read.return_value = (event(1, 272, 1) + move(768, 0, 20) + move(1024, 0, 60)
                                      + move(-1792, 0, 130) + event(1, 272, 0, 200))
            self.assertEqual(inputs.actions(3), ["drag 500", "drag 1000", "drag 0", "drop"])

    def test_mouse_motion_rate_limits_progress_without_skipping_or_pausing(self):
        with si.SessionInputs(feed=True) as inputs:
            inputs.fds()
            self.read.return_value = b"".join(move(i, 0, i * 10) for i in range(1, 61))
            self.assertEqual(inputs.actions(3), ["progress", "progress"])

    def test_dropped_sync_unplug_and_switch_on_separate_keyboard_cancel_drag(self):
        with si.SessionInputs(feed=True) as inputs:
            inputs.fds()
            drag = event(1, 272, 1) + move(-544, 0, 10)
            release = event(1, 272, 0, 100)
            self.read.side_effect = [drag, event(0, 3, 0) + release + event(0, 0, 0) + release,
                                     drag, event(1, 108, 1), release, drag, OSError()]
            result = [inputs.actions(fd) for fd in (3, 3, 3, 2, 3, 3, 3)]
            self.assertEqual(result, [["drag -500"], ["cancel_seek"], ["drag -500"],
                                      ["cancel_seek", "next"], [], ["drag -500"], ["cancel_seek"]])

    def test_touchscreen_unplug_cancels_preview_before_switching_to_remotes(self):
        self.nodes += PANEL
        with si.SessionInputs(feed=True) as inputs:
            self.assertEqual(inputs.fds(), [11])
            self.read.side_effect = [event(1, 330, 1) + event(3, 0, 1024) + event(3, 1, 1470)
                                     + event(0, 0, 0), b""]
            self.assertEqual(inputs.actions(11), ["scrub 500"])
            self.nodes = REMOTE
            self.assertEqual(inputs.actions(11), ["cancel_seek"])
            self.assertCountEqual(inputs.fds(), [2, 3, 4])

    def test_clip_replacement_disarms_remote_and_touch_releases(self):
        with si.SessionInputs(feed=True) as inputs:
            inputs.fds()
            self.read.side_effect = [event(1, 272, 1) + move(544, 0, 10), event(1, 272, 0, 80),
                                     event(1, 330, 1) + event(3, 0, 1024) + event(3, 1, 1460)
                                     + event(0, 0, 0), event(1, 330, 0) + event(0, 0, 0)]
            self.assertEqual(inputs.actions(3), ["drag 500"])
            self.nodes += PANEL
            self.clock.return_value += 1
            self.assertCountEqual(inputs.fds(), [2, 3, 4])
            inputs.cancel_gestures()
            self.assertEqual(inputs.actions(3), [])
            self.clock.return_value += 1
            self.assertEqual(inputs.fds(), [11])
            self.assertEqual(inputs.actions(11), ["scrub 500"])
            inputs.cancel_gestures()
            self.assertEqual(inputs.actions(11), [])

    def test_wheel_coalesces_phone_bursts_but_accepts_reversal(self):
        with si.SessionInputs(feed=True) as inputs:
            inputs.fds()
            self.read.side_effect = [event(2, 8, -3), event(2, 11, -120) + event(2, 8, -1, 25),
                                     event(2, 8, 1, 40), event(2, 8, 1, 300)]
            self.assertEqual([inputs.actions(3) for _ in range(4)], [["next"], [], ["prev"], ["prev"]])

    def test_reconnect_with_new_event_number_while_other_controllers_remain(self):
        with si.SessionInputs() as inputs:
            self.assertCountEqual(inputs.fds(), [2, 3, 4])
            self.nodes = BOARD + WEB
            self.read.side_effect = [OSError(), b"", event(1, 158, 1)]
            inputs.actions(2)
            inputs.actions(3)
            self.assertEqual(inputs.fds(), [4])
            self.nodes += KEYS.replace("event2", "event10")
            self.clock.return_value += 1
            self.assertCountEqual(inputs.fds(), [4, 10])
            self.assertEqual(inputs.actions(10), ["exit"])
        for stream in self.streams.values():
            stream.close.assert_called_once()

    def test_disconnecting_last_controller_stops_playback(self):
        self.nodes = MOUSE
        proc = Mock()
        proc.poll.return_value = None
        self.read.return_value = b""
        with si.SessionInputs() as inputs, patch.object(launcher.select, "select",
                                                       return_value=([3], [], [])) as select:
            self.assertEqual(inputs.fds(), [3])
            self.nodes = BOARD
            launcher._wait_player(inputs, proc)
            self.assertEqual(select.call_args_list, [call([3], [], [], .1)])
            proc.terminate.assert_called_once()

    def test_no_controller_returns_to_list_without_decoding_or_blocking(self):
        self.nodes = BOARD
        info = dict(source="bili", items=[dict(bvid="A")], index=0, page=1, url="https://example.invalid/v")
        with si.SessionInputs(feed=True) as inputs, patch.object(launcher.subprocess, "Popen") as start, \
                patch.object(launcher.bt_audio, "alsa_config", return_value=""):
            launcher.play_video("sample")
            state, handled = feed_session.play(info, [], {}, inputs)
            self.assertTrue(handled and state["error"])
            self.assertEqual(state["items"], info["items"])
            start.assert_not_called()
