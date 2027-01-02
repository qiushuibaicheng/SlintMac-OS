"""Checks for the receiver event loop. No screen, network or real key input."""
import io
import json
import sys
import unittest
from unittest.mock import Mock, patch

try:
    import cryptography
except ImportError as exc:
    raise unittest.SkipTest("install cryptography to test remote control") from exc

try:
    import fcntl
    import linkpad_session as remote
except ModuleNotFoundError as exc:
    if exc.name != "fcntl":
        raise
    with patch.dict(sys.modules, {"fcntl": Mock()}):
        import linkpad_session as remote


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.s = remote.Session(Mock(), 9, 65)
        self.s.send = Mock()
        self.s.command = Mock()
        self.s.touch = Mock()
        self.s.touch.cancel.return_value = []
        self.s.shown = True
        self.s.data(dict(t="ready", control=True, mode="fast"))

    def zoom_session(self, control=True):
        s = self.s
        s.control = control
        s.touch = remote.LinkTouch(None)
        s.touch.view_only = not control
        s.rect = s.touch.rect
        s.event(dict(event="frame", width=1280, height=720))
        with patch.object(remote, "publish"):
            s.event(dict(event="shown", viewportV1=True))
        return s

    def test_pinch_is_local_and_resets_without_a_video_frame(self):
        from test_linkpad_touch import frame, down, move, up
        s = self.zoom_session(control=False)
        data = (frame(0, *down(0, 800, 700), *down(1, 1200, 700))
                + frame(10, *move(0, 600, 700), *move(1, 1400, 700))
                + frame(15, *up(0), *up(1)))
        for m in s.touch.feed(data):
            s.input(m)
        self.assertEqual(s.touch.crop[2:], (500000, 500000))
        self.assertEqual(s.touch.source_size, (1280, 720))
        s.command.assert_called_once()
        self.assertEqual(s.command.call_args.args, ("crop",))
        s.event(dict(event="crop", id=1, ok=True))
        self.assertEqual(s.touch.crop, s.applied_crop)
        s.input(dict(t="fit"))
        self.assertEqual(s.command.call_args.kwargs["w"], 1000000)
        s.event(dict(event="crop", id=2, ok=True))
        self.assertEqual(s.applied_crop, remote.FULL_CROP)
        s.send.assert_not_called()

    def test_crop_commands_coalesce_until_confirmed_and_recover_on_failure(self):
        s = self.zoom_session()
        for i in range(100):
            s.input(dict(t="crop", x=i*1000, y=0, w=500000, h=500000))
        s.command.assert_called_once()
        s.event(dict(event="crop", id=999, ok=True))
        s.input(dict(t="point", x=.5, y=.5))
        s.input(dict(t="click", button="left"))
        s.send.assert_not_called()
        s.event(dict(event="crop", id=1, ok=True))
        self.assertEqual(s.command.call_count, 2)
        self.assertEqual(s.command.call_args.kwargs["x"], 99000)
        s.event(dict(event="crop", id=2, ok=False))
        self.assertIsNone(s.crop_pending)
        self.assertEqual(s.touch.crop, (0, 0, 500000, 500000))
        s.event(dict(event="frame", width=1920, height=1080))
        self.assertEqual(s.touch.source_size, (1920, 1080))
        self.assertEqual(s.touch.crop, s.applied_crop)
        s.event(dict(event="crop_reset"))
        self.assertEqual(s.touch.crop, remote.FULL_CROP)

    def test_restore_wins_against_pending_zoom_and_legacy_receiver(self):
        s = self.zoom_session()
        zoom = dict(t="crop", x=125000, y=125000, w=500000, h=500000)
        s.input(zoom)
        s.input(dict(t="fit"))
        s.event(dict(event="crop", id=1, ok=True))
        self.assertEqual(s.command.call_args.kwargs["w"], 1000000)
        s.event(dict(event="crop", id=2, ok=True))
        self.assertEqual(s.applied_crop, remote.FULL_CROP)
        s.command.reset_mock()
        s.crop_enabled = False
        s.touch.crop = (0, 0, 500000, 500000)
        s.input(zoom)
        self.assertEqual(s.touch.crop, remote.FULL_CROP)
        s.command.assert_not_called()
        s.send.assert_not_called()

    def test_zoom_and_pan_never_change_stream_even_with_host_telemetry(self):
        s = self.zoom_session()
        s.draw = Mock()
        s.data(dict(t="ready", control=True, mode="balanced", screenW=1920, screenH=1080))
        for offset in (0, 100000, 250000, 450000):
            s.input(dict(t="crop", x=offset, y=250000, w=500000, h=500000))
            s.event(dict(event="crop", id=s.crop_serial, ok=True))
            for delay in (0, 55, 95):
                s.data(dict(t="rates", sent=45, queueMs=delay))
                s.wait_time()
        s.input(dict(t="fit"))
        s.event(dict(event="crop", id=s.crop_serial, ok=True))
        s.event(dict(event="crop_reset"))
        self.assertEqual(s.quality, "balanced")
        self.assertEqual(s.applied_crop, remote.FULL_CROP)
        s.draw.assert_not_called()
        s.send.assert_not_called()

    def test_explicit_quality_during_zoom_preserves_scroll_and_composition(self):
        from test_linkpad_touch import frame, down, move, up
        s = self.zoom_session()
        s.draw = Mock()
        s.data(dict(t="ready", mode="fast", control=False, screenW=1920, screenH=1080))
        self.assertTrue(s.touch.view_only)
        s.input(dict(t="crop", x=100000, y=250000, w=500000, h=500000))
        s.event(dict(event="crop", id=1, ok=True))
        s.input(dict(t="wheel", dy=-6))
        s.send.assert_not_called()
        s.data(dict(t="ready", control=True, mode="fast", screenW=1920, screenH=1080))
        self.assertFalse(s.touch.view_only)
        s.draw.reset_mock()
        s.input(dict(t="quality"))
        s.send.assert_called_once_with(dict(t="quality", mode="balanced"))
        s.send.reset_mock()
        s.touch.feed(frame(0, *down(0, 600, 610), *down(1, 900, 610)))
        s.data(dict(t="quality", mode="balanced"))
        s.draw.assert_called_once_with(feedback=True)
        s.event(dict(event="frame", width=1600, height=900))
        self.assertEqual(s.touch.crop, s.applied_crop)
        for msg in s.touch.feed(frame(21, *move(0, 600, 590), *move(1, 900, 590))
                                + frame(35, *up(0), *up(1))):
            s.input(msg)
        point, wheel = [c.args[0] for c in s.send.call_args_list]
        self.assertEqual(s.touch.cursor(point), (750, 610))
        self.assertEqual(wheel, dict(t="wheel", dy=-70))
        s.draw.reset_mock()
        s.keyboard = True
        s.ime = Mock()
        s.data(dict(t="quality", mode="sharp"))
        s.event(dict(event="frame", width=1920, height=1080))
        s.draw.assert_not_called()
        s.ime.clear.assert_not_called()

    def test_pad_does_not_click_unseen_content(self):
        s = self.zoom_session()
        s.mode = s.touch.mode = "pad"
        s.screen = (1920, 1080)
        s.cursor = dict(x=.9, y=.5)
        s.input(dict(t="crop", x=0, y=0, w=500000, h=500000))
        self.assertEqual(s.command.call_args.kwargs["px"], -1)
        s.event(dict(event="crop", id=1, ok=True))
        s.input(dict(t="click", button="left"))
        s.input(dict(t="down"))
        s.send.assert_not_called()
        s.input(dict(t="move", dx=1, dy=2))
        s.command.assert_called_with("cursor", x=-1, y=0)
        s.preview = None
        s.data(dict(t="cursor", p=dict(x=.3, y=.4)))
        s.input(dict(t="click", button="left"))
        s.send.assert_called_with(dict(t="click", button="left"))

    def test_keyboard_and_video_never_overlap(self):
        for wh in ((1280,720), (1600,900), (1920,1080), (960,720), (1920,800), (800,1280)):
            rect = remote.video_rect(*wh)
            for open_ in (False, True):
                (x,y,w,h),rows = remote.panel_layout(rect, open_)
                self.assertLessEqual(w,rect[2])
                self.assertLessEqual(h,rect[3])
                self.assertLess(abs(w-h*rect[2]/rect[3]),2)
                self.assertEqual((w%2,h%2),(0,0))
                self.assertGreaterEqual(rows,128)
                if open_:
                    self.assertEqual(rows,remote.KEYBOARD_HEIGHT)
                self.assertGreaterEqual(y,0)
                self.assertLessEqual(y+h+rows,1536)
                self.assertEqual(2*x + w,2048)
        self.assertEqual(remote.panel_layout(remote.video_rect(1280,720),True),
                         ((384,0,1280,720),816))
        self.assertEqual(remote.panel_layout(remote.video_rect(1280,720),False),
                         ((0,192,2048,1152),192))

    def test_abr_does_not_interrupt_drag_or_clear_keyboard(self):
        self.s.rect = remote.video_rect(1600,900)
        self.s.draw = Mock()
        self.s.event(dict(event="frame",width=1280,height=720))
        self.s.draw.assert_not_called()
        self.s.event(dict(event="frame",width=1280,height=800))
        self.s.draw.assert_called_once()

    def test_input_feedback_preserves_keys_and_video_geometry(self):
        for size in ((1280,720), (1920,1200), (1920,1080), (1600,900), (800,600)):
            rect = remote.video_rect(*size)
            for keyboard in (True, False):
                _, normal = remote.panel_layout(rect, keyboard)
                (x,y,w,h), rows = remote.panel_layout(rect, keyboard, True)
                self.assertEqual(rows, normal)
                self.assertGreaterEqual(y,0)
                self.assertLessEqual(y+h+rows+(44 if rows else 0),1536)
        self.assertEqual(remote.panel_layout(remote.video_rect(1920,1200),True,True),
                         ((484,0,1080,676),816))

    def test_permission_notice_coalesces_and_never_echoes_untrusted_text(self):
        s = self.s
        s.draw = Mock()
        s.data(dict(t="notice", text="untrusted"))
        s.draw.assert_not_called()
        for _ in range(5):
            s.data(dict(t="notice", text="操作未生效，请检查焦点和窗口权限"))
        s.draw.assert_called_once_with(feedback=True)
        self.assertEqual(s.warning, "blocked")
        s.input_suspended = True
        s.warn("offline")
        s.data(dict(t="notice", text="操作未生效，请检查焦点和窗口权限"))
        self.assertEqual(s.warning,"offline")
        s.data(dict(t="pong", at=round(remote.CLOCK()*1000)-3200))
        self.assertTrue(s.input_suspended)
        s.input(dict(t="key", key="enter"))
        s.input(dict(t="quality"))
        s.send.assert_not_called()
        s.data(dict(t="pong", at=round(remote.CLOCK()*1000)-20))
        self.assertFalse(s.input_suspended)
        self.assertEqual(s.warning,"")
        s.input(dict(t="key", key="enter"))
        s.send.assert_called_once_with(dict(t="key", key="enter"))

    def test_quality_and_permissions(self):
        self.s.input(dict(t="quality"))
        self.s.send.assert_called_once_with(dict(t="quality",mode="balanced"))
        self.s.send.reset_mock()
        self.s.control=False
        self.s.input(dict(t="key",key="tab"))
        self.s.input(dict(t="text",text="x"))
        self.s.send.assert_not_called()
        self.s.control=True
        self.s.last_pong -= 6
        self.s.input(dict(t="key",key="enter"))
        self.s.send.assert_not_called()
        self.s.input(dict(t="exit"))
        self.assertTrue(self.s.cancel.is_set())

    def test_missing_heartbeat_never_writes_a_key(self):
        self.s.last_pong -= 5
        self.s.input(dict(t="text",text="y"))
        self.s.send.assert_not_called()
        self.s.data(dict(t="pong"))
        self.s.input(dict(t="text",text="y"))
        self.s.send.assert_called_once_with(dict(t="text",text="y"))

    def test_finger_requires_explicit_control_and_matching_start(self):
        s = self.s
        start = dict(t="finger", phase="start", x=.1, y=.2)
        for ctrl, flag in ((False,True), (True,1), (True,"yes"), (True,None)):
            s.data(dict(t="ready", control=ctrl, nativeTouch=flag))
            s.input(start)
        s.data(dict(t="ready", control=True, nativeTouch=True))
        s.mode = "pad"
        s.input(start)
        s.mode = "direct"
        s.shown = False
        s.input(start)
        s.shown = True
        s.input(dict(start,phase="move"))
        s.input(dict(start,phase="end"))
        s.send.assert_not_called()
        for phase in ("start", "start", "move", "cancel", "end"):
            s.input(dict(start,phase=phase))
        self.assertEqual([c.args[0]["phase"] for c in s.send.call_args_list],
                         ["start", "move", "cancel"])

    def test_unavailable_releases_active_finger_then_uses_mouse_next_tap(self):
        from test_linkpad_touch import frame, down, up
        s = self.s
        s.touch = remote.LinkTouch(None)
        ready = dict(t="ready", control=True, nativeTouch=True)
        s.data(ready)
        for msg in s.touch.feed(frame(0, *down(0, 200, 600))):
            s.input(msg)
        s.data(dict(t="touchUnavailable"))
        s.data(dict(t="touchUnavailable"))
        s.data(ready)
        self.assertFalse(s.native_touch)
        self.assertEqual(s.touch.feed(frame(8,(3,53,333)) + frame(14,*up(0))), [])
        for msg in s.touch.feed(frame(20,*down(0,660,880)) + frame(80,*up(0))):
            s.input(msg)
        self.assertEqual([c.args[0]["t"] for c in s.send.call_args_list],
                         ["finger", "release", "point", "click"])

    def test_heartbeat_loss_releases_finger_even_if_local_end_was_filtered(self):
        s = self.s
        s.data(dict(t="ready",control=True,nativeTouch=True))
        start = dict(t="finger",phase="start",x=.4,y=.2)
        s.input(start)
        s.last_pong -= 3
        s.input(dict(start,phase="end"))
        s.release()
        s.release()
        self.assertEqual([c.args[0] for c in s.send.call_args_list], [start,dict(t="release")])

    def test_fresh_motion_lane_is_optional_and_fenced_by_reliable_positions(self):
        s = self.s
        s.touch = remote.LinkTouch(None)
        s.event(dict(event="open", motionV1=True))
        ready = dict(t="ready", control=True, nativeTouch=True, motionV1=True)
        s.data(ready)
        s.data(ready)
        s.send.assert_called_once_with(dict(t="motionV1"))
        s.send.reset_mock()
        with patch.object(remote,"CLOCK",return_value=10.) as clock:
            s.last_pong = 10
            s.input(dict(t="finger",phase="start",x=.1,y=.2))
            s.event(dict(event="motion",ok=True))
            s.input(dict(t="finger",phase="move",x=.2,y=.2))
            clock.return_value = 10.09
            s.input(dict(t="finger",phase="move",x=.3,y=.2))
            s.event(dict(event="motion",ok=False))
            s.input(dict(t="finger",phase="move",x=.4,y=.2))
            s.input(dict(t="finger",phase="end",x=.5,y=.2))
            s.input(dict(t="finger",phase="start",x=.1,y=.2))
            s.input(dict(t="finger",phase="cancel",x=.1,y=.2))
        stable = [c.args[0] for c in s.send.call_args_list]
        self.assertEqual([(m["stroke"],m["seq"]) for m in stable],
                         [(1,0),(1,2),(1,3),(1,4),(2,0),(2,1)])
        self.assertEqual(stable[3]["x"],.5)
        fast = [c.kwargs["data"] for c in s.command.call_args_list if c.args[0]=="motion"]
        self.assertEqual(fast,[dict(t="finger",phase="move",stroke=1,seq=1,x=.2,y=.2)])
        s.command.assert_called_with("contact",x=-1,y=-1)

    def test_legacy_binary_and_view_only_host_never_negotiate_motion(self):
        for binary, control, supported in ((False,True,True),(True,False,True),(True,True,False)):
            self.s.event(dict(event="open", motionV1=binary))
            self.s.data(dict(t="ready",control=control,nativeTouch=True,motionV1=supported))
            self.s.event(dict(event="motion",ok=True))
            self.assertFalse(self.s.motion_open)
            self.s.send.assert_not_called()

    def test_jitter_hysteresis_and_idle_desktop(self):
        s = self.s
        for n in range(9):
            s.transport(dict(late=10*n, submitted=0))
        self.assertEqual(s.latency,84)
        self.assertEqual(s.command.call_count,3)
        for _ in range(30):
            s.transport(dict(late=80, submitted=0))
        self.assertEqual(s.latency,84)
        s.send.assert_not_called()
        for n in range(30):
            s.transport(dict(late=80, submitted=n+1))
        self.assertEqual(s.latency,77)

    def test_only_refresh_if_sender_is_active_and_decoder_starves(self):
        s = self.s
        s.last_refresh = -10
        s.data(dict(t="rates", sent=53))
        for _ in range(5):
            s.transport(dict(late=0,submitted=0))
        s.send.assert_called_once_with(dict(t="quality",mode="fast"))

    def test_preview_uses_host_pixels_before_echo_and_settles_on_idle(self):
        s = self.s
        with patch.object(remote, "CLOCK", return_value=10.) as clock:
            s.data(dict(t="ready", control=True, screenW=3841, screenH=2161))
            s.roundtrip = 45
            s.touch = None
            s.data(dict(t="cursor", p={"x":.25, "y":.5}))
            s.touch = remote.LinkTouch(None)
            s.draw = Mock()
            s.input(dict(t="mode"))
            s.command.assert_called_once_with("cursor", x=512, y=768)
            move = dict(t="move", dx=960, dy=-540)
            s.input(move)
            s.send.assert_called_once_with(move)
            s.command.assert_called_with("cursor", x=1024, y=480)
            s.data(dict(t="cursor", p={"x":.375, "y":.375}))
            s.command.assert_called_with("cursor", x=1024, y=480)
            self.assertAlmostEqual(s.wait_time(), .075)
            s.input(dict(t="move", dx=3000, dy=-1500))
            s.command.assert_called_with("cursor", x=2047, y=192)
            clock.return_value += .08
            self.assertEqual(s.wait_time(), .14)
            s.command.assert_called_with("cursor", x=768, y=624)
            self.assertIsNone(s.preview)
            s.data(dict(t="cursor", p=None))
            s.command.assert_called_with("cursor", x=-1, y=0)

    def test_old_host_and_missing_permissions_never_predict_or_replay(self):
        s = self.s
        s.touch = remote.LinkTouch(None)
        s.mode = "pad"
        s.data(dict(t="cursor", p={"x":.5,"y":.5}))
        s.command.reset_mock()
        move = dict(t="move", dx=100, dy=20)
        s.input(move)
        s.send.assert_called_once_with(move)
        s.send.reset_mock()
        s.data(dict(t="ready", control=False, screenW=1920, screenH=1080))
        s.input(move)
        s.control = True
        s.last_pong -= 3
        s.input(move)
        s.send.assert_not_called()
        s.command.assert_not_called()
        self.assertIsNone(s.preview)

    def test_clean_motion_shrinks_window_but_loss_immediately_reopens_it(self):
        s = self.s
        s.roundtrip = 10
        s.stats_time = remote.CLOCK()
        def report(n, lost=0, jitter=500):
            s.event(dict(event="stats", submitted=n*45, decoded=n*45, packets=n*200,
                         late=0, lost=lost, jitter_us=jitter))
        for n in range(1, 5):
            report(n)
        self.assertEqual(s.latency,42)
        for n in range(5, 16):
            report(n)
        self.assertEqual(s.latency,12)
        s.roundtrip = 64
        report(16, lost=1)
        self.assertEqual(s.latency,72)
        report(17, lost=8)
        self.assertEqual(s.latency,84)
        for _ in range(40):
            report(17, lost=8)
        self.assertEqual(s.latency,84)
        for n in range(18,23):
            report(n, lost=8)
        self.assertEqual(s.latency,70)

    def test_missing_or_noisy_reports_never_qualify_as_clean_lan(self):
        s = self.s
        s.stats_time = remote.CLOCK()
        for n in range(1, 61):
            s.roundtrip = -1 if n < 21 else 10
            s.event(dict(event="stats",submitted=n*60,decoded=n*60,packets=n*110,
                         jitter_us=8000 if n >= 21 and n%5 == 0 else 500))
        self.assertEqual(s.latency,42)
        s.command.assert_not_called()

    def test_metrics_are_opt_in_integer_counters_only(self):
        s = self.s
        s.stats_time = remote.CLOCK()
        msg = dict(t="rates", sent=42, capture=45, encodeMs=7, queueMs=2, kbps=1890,
                   capKbps=3600, hw=1, screenW=2560, private="ignored", loss=True)
        stats = dict(event="stats", submitted=83, decoded=80, packets=200,
                     jitter_us=1700, latency_ms=42, address="ignored")
        with patch.object(sys,"stderr",new_callable=io.StringIO) as log:
            s.data(msg)
            s.event(stats)
            self.assertEqual(log.getvalue(), "")
            s.metrics = True
            s.data(msg)
            s.event(stats)
            label, payload = log.getvalue().strip().split(" ",1)
            self.assertEqual(label, "rklink-metrics")
            self.assertEqual(json.loads(payload), dict(sent=42,capture=45,encodeMs=7,
                queueMs=2,kbps=1890,capKbps=3600,hw=1,submitted=83,decoded=80,
                packets=200,jitter_us=1700,latency_ms=42,ping=-1,target_ms=42))

    def test_nonblocking_pipe_waits_only_when_full_and_preserves_fragments(self):
        raw = Mock()
        with patch.object(remote.os, "write", side_effect=[3, BlockingIOError(), 100]) as write, \
             patch.object(remote.select, "select", return_value=([], [raw.stdin], [])) as wait:
            self.s.raw = raw
            remote.Session.command(self.s, "cursor", x=400, y=350)
            wait.assert_called_once_with([], [raw.stdin], [], .35)
            self.assertEqual(bytes(write.call_args_list[2].args[1]),
                             bytes(write.call_args_list[0].args[1])[3:])
