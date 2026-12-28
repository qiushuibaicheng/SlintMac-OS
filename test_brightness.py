"""Offline playback handoffs. No DRM, media requests or mount operations."""
from contextlib import nullcontext
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import feed_session
import launcher


class TestBrightness(unittest.TestCase):
    url = "https://example.invalid/video?temporary=private"

    def setUp(self):
        self.env = {"ALSA_CONFIG_PATH": "/private/audio.conf"}
        self.enterContext(patch.object(launcher, "find_touch_device", return_value=os.devnull))
        self.enterContext(patch.object(launcher, "video_audio",
                                       side_effect=lambda: nullcontext({"env": self.env})))
        self.enterContext(patch.object(feed_session, "RESUME", os.devnull))
        self.play = self.enterContext(patch.object(feed_session, "play", return_value=({}, True)))
        self.direct = self.enterContext(patch.object(launcher, "_play_direct", return_value=True))
        self.start = self.enterContext(patch.object(launcher.subprocess, "Popen"))
        self.enterContext(patch.object(launcher, "_wait_player"))

    def test_single_video_normalizes_brightness_without_changing_audio(self):
        for value, expected in [(20, 20), ("58", 58), (0, 20), (184, 100), (None, 100),
                                (False, 100), ("25:invalid", 100), ([], 100)]:
            with self.subTest(value=value):
                launcher.play_video(self.url, 31, value)
                _, url, volume, options = self.direct.call_args.args
                self.assertEqual((url, volume), (self.url, 31))
                self.assertEqual(options["env"], dict(self.env, SLINT_BRIGHTNESS=str(expected)))
        self.assertNotIn("SLINT_BRIGHTNESS", self.env)
        self.start.assert_not_called()

    def test_old_handoffs_ignore_unrelated_parent_settings(self):
        with patch.dict(os.environ, SLINT_BRIGHTNESS="22"):
            launcher.play_video(self.url)
            launcher.play_feed({"source": "douyin", "url": self.url})
            self.assertEqual(self.direct.call_args.args[3]["env"]["SLINT_BRIGHTNESS"], "100")
            self.assertEqual(self.play.call_args.args[2]["env"]["SLINT_BRIGHTNESS"], "100")
            self.assertEqual(os.environ["SLINT_BRIGHTNESS"], "22")

    def test_feed_keeps_brightness_through_progressive_retry_and_single_video(self):
        self.play.side_effect = [({}, False), ({}, False)]
        info = dict(source="bili", items=[{"bvid": "BVmock"}], index=0,
                    volume=0, brightness=47, url=self.url+"\t"+self.url)
        with patch("bili_source.fetch_bili_play_url", return_value=self.url):
            launcher.play_feed(info)
        self.assertEqual(self.play.call_count, 2)
        for call in self.play.call_args_list:
            _, command, options, _ = call.args
            self.assertEqual(command[-3:], [launcher.PLAYER_SESSION, "0", "feed"])
            self.assertNotIn(self.url, " ".join(command))
            self.assertEqual(options["env"], dict(self.env, SLINT_BRIGHTNESS="47"))
        _, url, volume, options = self.direct.call_args.args
        self.assertEqual((url, volume), (self.url, 0))
        self.assertEqual(options["env"]["SLINT_BRIGHTNESS"], "47")

    def test_douyin_fallback_preserves_output_and_only_dims_below_full(self):
        self.direct.return_value = False
        self.play.return_value = ({}, False)
        for b, gain in [(20, "0.3760"), (50, "0.6100"), (100, None)]:
            with self.subTest(brightness=b), patch("builtins.print") as log:
                launcher.play_feed(dict(source="douyin", url=self.url, brightness=b, volume=29))
                self.assertEqual(self.play.call_args.args[2]["env"]["SLINT_BRIGHTNESS"], str(b))
                cmd = self.start.call_args.args[0]
                self.assertIn("--reuid=mac", cmd)
                self.assertIn("--no-new-privs", cmd)
                self.assertIn("--volume=29", cmd)
                self.assertEqual(self.start.call_args.kwargs["env"], self.env)
                self.assertNotIn(self.url, str(log.call_args_list))
                filters = [arg for arg in cmd if arg.startswith("--vf=")]
                if gain is None:
                    self.assertFalse(filters)
                else:
                    self.assertEqual(len(filters), 1)
                    self.assertIn("lutyuv=y=", filters[0])
                    self.assertEqual(filters[0].count(gain), 3)

    def test_clean_session_forwards_brightness_and_preserves_feed_argument(self):
        script = Path(__file__).with_name("rkplay_session.sh").read_bytes()
        self.assertNotIn(b"\r", script)
        clean = script.split(b"/usr/bin/env -i", 1)[1]
        self.assertIn(b'SLINT_BRIGHTNESS="$brightness"', clean)
        self.assertIn(b'"${config[@]}"', clean)
        self.assertTrue(clean.rstrip().endswith(b'/opt/slint_os/rkplay "$@"'))


if __name__ == "__main__":
    unittest.main()
