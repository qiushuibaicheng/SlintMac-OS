"""Protocol tests for the optional KMS helper. No display or DRM privileges needed."""
import unittest
from unittest.mock import Mock, patch

import hardware_wall as hw


class OverlayTests(unittest.TestCase):
    def setUp(self):
        self.proc = Mock()
        self.proc.poll.return_value = None
        self.proc.stdin.write.side_effect = len
        self.proc.stdout.read.return_value = None
        with patch.object(hw.subprocess, "Popen", return_value=self.proc) as launch, \
                patch.object(hw.os, "set_blocking"):
            self.layer = hw.Overlay(28)
        self.assertEqual(launch.call_args.args[0], [str(hw.PLAYER), str(hw.SOURCE), "28"])
        self.addCleanup(self.layer.close)

    def test_wait_for_success_before_keying_the_desktop(self):
        self.layer.poll(True, 28)
        self.assertFalse(self.layer.ready)
        self.proc.stdout.read.return_value = b"ready\n"
        self.layer.poll(True, 28)
        self.assertTrue(self.layer.ready)
        self.proc.stdin.write.assert_not_called()

    def test_one_write_per_state_change(self):
        self.layer.poll(False, 66)
        self.layer.poll(False, 66)
        self.proc.stdin.write.assert_called_once_with(bytes((66, 1)))
        self.layer.poll(True, 66)
        self.proc.stdin.write.assert_called_with(b"\x02")

    def test_dock_overlay_can_fail_without_losing_the_wallpaper(self):
        self.proc.stdout.read.side_effect = [b"ready dock\n",None,b"dock-off\n"]
        for supported in (True,True,False):
            self.layer.poll(True,28)
            self.assertTrue(self.layer.ready)
            self.assertEqual(self.layer.dock_ready,supported)

    def test_lost_hardware_falls_back(self):
        self.proc.poll.return_value = 3
        self.layer.poll(True, 28)
        self.assertTrue(self.layer.failed)

    def test_timed_out_startup(self):
        self.layer.started -= 6
        self.layer.poll(True, 28)
        self.assertTrue(self.layer.failed)

    def test_close_idempotently_releases_master(self):
        self.layer.close()
        self.layer.close()
        self.proc.stdin.close.assert_called_once()
        self.proc.wait.assert_called_once()
        self.proc.terminate.assert_not_called()

    def test_no_drm_on_a_different_backend(self):
        with patch.dict(hw.os.environ, {"SLINT_BACKEND_LINUXFB":"0"}):
            self.assertFalse(hw.Overlay.available())
            self.assertFalse(hw.Overlay.effects_available())

    def test_tv_music_socket_is_never_shared_with_panel_effects(self):
        channel, peer = Mock(), Mock()
        peer.fileno.return_value = 23
        with patch.object(hw.os, "name", "posix"), patch.object(hw, "TV_PLAYER") as player, \
                patch.object(hw.socket, "SOCK_SEQPACKET", 5, create=True), \
                patch.object(hw.socket, "AF_UNIX", 1, create=True), \
                patch.object(hw.socket, "socketpair", return_value=(channel, peer)), \
                patch.object(hw, "SOURCE") as clip, patch.dict(hw.os.environ, {
                    "SLINT_BACKEND_LINUXFB": "1", "SLINT_TV_SIZE": "1360x768"}, clear=True), \
                patch.object(hw.subprocess, "Popen", return_value=self.proc) as start, \
                patch.object(hw.os, "set_blocking"):
            player.is_file.return_value = clip.is_file.return_value = True
            self.assertTrue(hw.Overlay.available())
            self.assertTrue(hw.Overlay.effects_available())
            layer = hw.Overlay(58)
            self.assertEqual(start.call_args.args[0], [str(player), str(clip), "58"])
            self.assertEqual(start.call_args.kwargs["pass_fds"], (23,))
            self.assertIs(layer.tv_music, channel)
            self.proc.stdout.read.return_value = b"ready record\n"
            layer.poll(False, 58)
            self.assertTrue(layer.record_ready)
            self.assertFalse(layer.dock_ready)
            self.assertIsNone(layer.channel)
            layer.close()
            channel.close.assert_called_once()
            layer = hw.Overlay(58, effects_only=True)
            self.assertEqual(start.call_args.args[0], [str(player), "--effects", "58"])
            self.assertIn("LD_LIBRARY_PATH", start.call_args.kwargs["env"])
            self.assertIsNone(layer.channel)
            layer.close()
            with patch.dict(hw.os.environ, {"SLINT_NO_FX":"1"}):
                self.assertFalse(hw.Overlay.effects_available())
                layer = hw.Overlay(58)
                self.assertIsNone(layer.tv_music)
                self.assertNotIn("pass_fds", start.call_args.kwargs)
                layer.close()
            player.is_file.return_value = False
            self.assertFalse(hw.Overlay.available())
            player.is_file.return_value = True
            hw.os.environ.pop("SLINT_BACKEND_LINUXFB")
            self.assertFalse(hw.Overlay.available())

    def test_standalone_compositor_requires_no_video_or_decoder(self):
        with patch.object(hw, "COMPOSITOR") as compositor, patch.object(hw, "PLAYER") as decoder, \
                patch.object(hw, "SOURCE") as clip, patch.object(hw.os, "name", "posix"), \
                patch.object(hw.socket, "SOCK_SEQPACKET", 5, create=True), \
                patch.dict(hw.os.environ, {"SLINT_BACKEND_LINUXFB": "1"}, clear=True):
            compositor.is_file.return_value = True
            self.assertTrue(hw.Overlay.effects_available())
            clip.is_file.assert_not_called()
            decoder.is_file.assert_not_called()
            for key in ("SLINT_WALL_SOFTWARE", "SLINT_NO_FX"):
                with patch.dict(hw.os.environ, {key: "1"}):
                    self.assertFalse(hw.Overlay.effects_available())

    def test_effects_command_and_own_brightness_without_video_controls(self):
        channel, peer = Mock(), Mock()
        peer.fileno.return_value = 22
        with patch.object(hw.Overlay, "_can_animate", return_value=True), \
                patch.object(hw.socket, "SOCK_SEQPACKET", 5, create=True), \
                patch.object(hw.socket, "AF_UNIX", 1, create=True), \
                patch.object(hw.socket, "socketpair", return_value=(channel, peer)), \
                patch.object(hw.subprocess, "Popen", return_value=self.proc) as launch, \
                patch.object(hw.os, "set_blocking"):
            stage = hw.Overlay(28, effects_only=True)
        self.addCleanup(stage.close)
        self.assertFalse(stage.video)
        self.assertEqual(launch.call_args.args[0], [str(hw.COMPOSITOR), "--effects", "28"])
        self.assertNotIn("LD_LIBRARY_PATH", launch.call_args.kwargs["env"])
        self.assertEqual(launch.call_args.kwargs["env"]["SLINT_FX_FD"], "22")
        self.assertEqual(launch.call_args.kwargs["pass_fds"], (22,))
        peer.close.assert_called_once()
        self.proc.stdout.read.side_effect = [b"ready dock record\n", None, b"music-reset\n"]
        stage.poll(False, 28)
        self.assertTrue(stage.ready and stage.dock_ready and stage.record_ready)
        stage.poll(False, 52)
        stage.poll(True, 52)
        self.assertEqual(stage.record_epoch, 1)
        self.proc.stdin.write.assert_called_once_with(bytes([52]))
        stage.close()
        channel.close.assert_called_once()

    def test_status_messages_do_not_enable_unadvertised_features(self):
        self.proc.stdout.read.side_effect = [b"ready record\nmusic-reset\n", b"music-off\n"]
        self.layer.poll(True, 28)
        self.assertTrue(self.layer.record_ready)
        self.assertEqual(self.layer.record_epoch, 1)
        self.assertFalse(self.layer.dock_ready)
        self.layer.poll(True, 28)
        self.assertFalse(self.layer.record_ready)

    def test_bad_handshake_never_hides_slints_background(self):
        self.proc.stdout.read.return_value = b"failed\n"
        self.layer.poll(True, 28)
        self.assertTrue(self.layer.failed)
        self.assertFalse(self.layer.ready)
