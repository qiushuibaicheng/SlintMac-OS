"""Playback handoff only. Hardware and audio routing need separate device tests."""
import contextlib
import io
import tempfile
import unittest
from unittest.mock import Mock, patch
import launcher


class TestVideo(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.touch = self.enterContext(open(launcher.os.devnull, 'rb'))
        self.enterContext(patch.object(launcher, 'find_touch_device', return_value=launcher.os.devnull))
        self.enterContext(patch.object(launcher, 'video_audio', side_effect=lambda: contextlib.nullcontext(
            {'env': {'ALSA_CONFIG_PATH': '/private/asound.conf'}})))
        self.enterContext(patch.object(launcher.os, 'access', return_value=True))
        self.enterContext(patch.object(launcher, 'wait_for_press'))
        file = tempfile.TemporaryFile
        self.enterContext(patch.object(launcher.tempfile, 'TemporaryFile',
                                       side_effect=lambda **kw: file(dir=self.folder)))
        self.start = self.enterContext(patch.object(launcher.subprocess, 'Popen'))
        self.url = 'https://media.example/video.mp4?session=no-log'
        self.code = 0
        self.playing = True
        self.started = []

        def spawn(cmd, **kw):
            p = Mock()
            self.started.append(p)
            p.poll.return_value = self.code
            if 'stdin' in kw:
                pipe = io.BytesIO()
                p.stdin.__enter__ = Mock(return_value=pipe)
                p.stdin.__exit__ = Mock(return_value=False)
                self.stdin = pipe
                if self.playing:
                    kw['stdout'].write(b"playing\n")
            return p
        self.start.side_effect = spawn

    def test_direct_route_has_no_url_in_argv_and_no_global_audio_override(self):
        launcher.play_video(self.url, 156)
        self.start.assert_called_once()
        args = self.start.call_args
        self.assertEqual(args.args[0][-2:], [launcher.PLAYER_SESSION, "100"])
        self.assertIn("--mount", args.args[0])
        self.assertNotIn(self.url, args.args[0])
        self.assertEqual(self.stdin.getvalue(), (self.url + '\n').encode())
        self.assertEqual(args.kwargs['env']['ALSA_CONFIG_PATH'], '/private/asound.conf')
        self.started[0].terminate.assert_not_called()

    def test_no_replay_on_tap_even_before_first_frame(self):
        self.playing = False
        self.code = None
        launcher.play_video(self.url, 0)
        self.start.assert_called_once()
        self.started[0].terminate.assert_called_once()

    def test_no_replay_on_error_after_first_frame(self):
        self.code = 15
        launcher.play_video(self.url)
        self.start.assert_called_once()

    def test_unsupported_stream_uses_unprivileged_drm_only(self):
        self.code = 4
        self.playing = False
        with patch('builtins.print'):
            launcher.play_video(self.url, 0)
        self.assertEqual(self.start.call_count, 2)
        cmd = self.start.call_args.args[0]
        self.assertIn('--reuid=mac', cmd)
        self.assertIn('--volume=0', cmd)
        self.assertIn('--vo=drm', cmd)
        self.assertIn('--drm-mode=preferred', cmd)
        self.assertFalse(any("gpu" in item or "opengl" in item for item in cmd))
        self.assertEqual(self.start.call_args.kwargs['env']['ALSA_CONFIG_PATH'], '/private/asound.conf')

    def test_only_one_url_can_reach_stdin(self):
        for bad in ["", "http://anything\nfile", "x\r", "https://a\0b", {}]:
            with self.assertRaises(ValueError):
                launcher.play_video(bad)
        self.start.assert_not_called()


if __name__ == '__main__':
    unittest.main()
