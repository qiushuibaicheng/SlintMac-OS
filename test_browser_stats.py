"""Offline F8 controls, WebKit timeouts and numerical media telemetry."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, Mock, patch


class BrowserStats(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("_stats_ui", Path(__file__).with_name("browser.py"))
        self.ui = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"gi": Mock(), "gi.repository": MagicMock()}):
            spec.loader.exec_module(self.ui)
        b = self.b = self.ui.Browser.__new__(self.ui.Browser)
        b.engine, b.view, b.hud, b.speed = Mock(), Mock(), Mock(), Mock()
        b.engine.hardware_label = "MPP 硬解"
        b.monitor, b.sync_direct = Mock(), Mock()
        b.codec_policy = self.ui.TVCodecPolicy(object(), ())
        b.sample, b.diagnostics, b.reading = None, False, False
        b.engine.sample.return_value = (None, None)
        b.engine.last_scanout.return_value = None
        self.clock = self.enterContext(patch.object(self.ui, "time")).monotonic
        self.clock.return_value = 0
        self.row = [1280, 720, False, 30, 1, 1, 2, 10, True, 4, 1, 0, False, False, 5, True]

    def hud(self):
        return self.b.hud.set_text.call_args.args[0]

    def test_compatibility_shortcut_does_not_reload_and_av1_is_software(self):
        b = self.b
        settings = Mock()
        settings.get_media_content_types_requiring_hardware_support.return_value = ""
        b.codec_policy = self.ui.TVCodecPolicy(settings, {"av1"})
        b.view.get_uri.return_value = "https://example.org/video"
        b.select_codec(b.view)
        self.row[11] = 4
        b.refresh_stats(self.row)
        self.assertIn("F7", self.hud())
        b.popup, b.notify = None, Mock()
        b.toggle_codec()
        b.view.reload.assert_not_called()
        self.assertIn("F5", b.notify.call_args.args[0])
        b.engine.sample.return_value = (Mock(hw=0, sw=40, codec=1, width=1920, height=1080), 30)
        b.refresh_stats(self.row)
        for phrase in ("软件解码", "AV1", "兼容播放"):
            self.assertIn(phrase, self.hud())
        b.toggle_codec(refresh=True)
        b.view.reload.assert_called_once()
        self.assertTrue(b.codec_policy.active)

    def test_distinct_video_states(self):
        for idx, value, expected in ((2, True, "暂停"), (9, 2, "缓冲中"), (12, True, "已结束"),
                                     (13, True, "正在定位"), (11, 3, "视频错误 3")):
            row = self.row.copy()
            row[idx] = value
            self.b.refresh_stats(row)
            self.assertIn(expected, self.hud())
        self.assertIn("已缓冲 5.0 秒", self.hud())

    def test_clock_only_and_no_progress_are_different(self):
        self.b.refresh_stats(self.row)
        self.clock.return_value = 1
        self.row[6] += 1
        self.b.refresh_stats(self.row)
        self.assertIn("视频帧未更新", self.hud())
        self.clock.return_value = 4.2
        self.b.refresh_stats(self.row)
        self.assertIn("3 秒无进展", self.hud())
        self.clock.return_value = 5.2
        self.row[3] += 25
        self.b.refresh_stats(self.row)
        self.assertIn("网页 25.0 fps", self.hud())
        self.assertNotIn("无进展", self.hud())

    def test_window_composition_and_presented_frame_delta(self):
        b = self.b
        b.engine.direct_available = True
        b.direct = Mock(enabled=True)
        b.full = False
        b.engine.sample.return_value = (Mock(hw=40, sw=0, codec=264, width=1920, height=1080), 30)
        b.refresh_stats(self.row)
        self.assertIn("播放器全屏", self.hud())
        self.clock.return_value = 1
        self.row[3] += 30
        self.row[4] += 6
        self.row[6] += 1
        b.full = True
        b.refresh_stats(self.row)
        self.assertIn("网页 24.0 fps", self.hud())
        self.assertIn("暂用网页合成", self.hud())
        b.direct.enabled = False
        b.refresh_stats(self.row)
        self.assertIn("F9", self.hud())
        b.engine.direct_available = False
        b.refresh_stats(self.row)
        self.assertNotIn("F9", self.hud())

    def test_pending_probe_keeps_hardware_live_and_stale_reply_cannot_replace_new_one(self):
        b = self.b
        b.engine.sample.return_value = (Mock(hw=1, sw=0, codec=264, width=1280, height=720), 30)
        b.engine.last_scanout.return_value = (60, 200, 0, 0)
        b.stats()
        tick = self.ui.GLib.timeout_add.call_args.args[1]
        old = b.view.evaluate_javascript.call_args.args[-1]
        for now in (1, 2.1):
            self.clock.return_value = now
            tick()
        b.view.evaluate_javascript.assert_called_once()
        self.assertIn("未响应", self.hud())
        self.assertIn("解码 30.0 fps", self.hud())
        self.assertIn("最近硬件直出", self.hud())
        self.assertEqual(b.engine.sample.call_count, 2)
        b.stats()
        self.ui.GLib.source_remove.assert_called_once()
        b.stats()
        current = b.view.evaluate_javascript.call_args.args[-1]
        b.view.evaluate_javascript_finish.return_value.to_string.return_value = json.dumps(self.row)
        old(b.view, None)
        self.assertTrue(b.reading)
        current(b.view, None)
        self.assertFalse(b.reading)
        self.assertIn("播放中", self.hud())

    @unittest.skipUnless(shutil.which("node"), "optional JavaScript runner unavailable")
    def test_visible_video_beats_hidden_playback_without_changing_control_fields(self):
        js = """
          const innerWidth=1280,innerHeight=720,getComputedStyle=v=>v.style;
          const v={style:{visibility:'visible',opacity:1},getBoundingClientRect:()=>
            ({left:0,top:0,right:1280,bottom:720}),videoWidth:1280,videoHeight:720,
            paused:true,playbackRate:1,currentTime:2,duration:10,seekable:{length:1},
            buffered:{length:1,start:()=>0,end:()=>7},readyState:4,networkState:1,
            ended:false,seeking:false,getVideoPlaybackQuality:()=>({totalVideoFrames:30,droppedVideoFrames:1})};
          const document={querySelectorAll:()=>[{...v,paused:false,style:{visibility:'hidden',opacity:1}},v]};
          console.log(%s);
        """ % (self.ui.VIDEO % "v.playbackRate=1.25;")
        data = json.loads(subprocess.check_output(["node", "-e", js], text=True, timeout=5))
        self.row[2], self.row[5] = True, 1.25
        self.assertEqual(data, self.row)
