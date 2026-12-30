"""Offline checks for the RK3528 display/input handoff. No real devices used."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, mock_open, patch


spec = importlib.util.spec_from_file_location("launcher", Path(__file__).with_name("launcher.py"))
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)

KEYBOARD = 'N: Name="UsbHID SingWon-CTP-V1.18B"\nH: Handlers=sysrq kbd event3\n'
PANEL = 'N: Name="UsbHID SingWon-CTP-V1.18B"\nH: Handlers=event2 mouse0\n'


class TestSessions(unittest.TestCase):
    def test_optimized_backend_is_local_and_falls_back_before_gl(self):
        env = {"SLINT_BACKEND":"linuxkms-software", "SLINT_BACKEND_LINUXFB":"1"}
        cmd = ["python", "main.py"]
        with patch.object(launcher.os.path, "isfile", return_value=True), \
                patch.object(launcher.subprocess, "run") as run:
            run.side_effect = [Mock(returncode=1), Mock(returncode=0)]
            self.assertEqual(launcher.run_desktop(cmd, env).returncode, 0)
            self.assertEqual(run.call_args_list, [
                call(cmd, env=dict(env, SLINTMAC_POINTER="1")), call(cmd, env=env)])
            self.assertNotIn("SLINTMAC_POINTER", env)
            run.side_effect = None
            run.return_value.returncode = 0
            for changes in ({"SLINT_STOCK_INPUT":"1"}, {"SLINT_BACKEND":"linuxkms-femtovg"},
                            {"SLINT_BACKEND_LINUXFB":"0"}):
                run.reset_mock()
                launcher.run_desktop(cmd, env | changes)
                run.assert_called_once_with(cmd, env=env | changes)

    def test_missing_or_successful_binding_starts_only_one_desktop(self):
        env = {"SLINT_BACKEND":"linuxkms-software", "SLINT_BACKEND_LINUXFB":"1"}
        for present in (False, True):
            with patch.object(launcher.os.path, "isfile", return_value=present), \
                    patch.object(launcher.subprocess, "run", return_value=Mock(returncode=0)) as run:
                launcher.run_desktop([], env)
                self.assertEqual(run.call_count, 1)
                self.assertEqual("SLINTMAC_POINTER" in run.call_args.kwargs["env"], present)

    def test_native_framebuffer_and_explicit_override(self):
        with patch.dict(launcher.os.environ, {}, clear=True), \
                patch.object(launcher.os, "access", return_value=True), \
                patch("builtins.open", side_effect=[mock_open(read_data=s)() for s in ("2048,1536", "32", "1920,1080", "32")]):
            env = launcher.display_env()
            self.assertEqual(env["SLINT_BACKEND"], "linuxkms-software")
            self.assertEqual(env["SLINT_BACKEND_LINUXFB"], "1")
            self.assertNotIn("SLINT_BACKEND_LINUXFB", launcher.os.environ)
            self.assertEqual(launcher.display_env()["SLINT_BACKEND"], "linuxkms-femtovg")
            launcher.os.environ["SLINT_BACKEND"] = "linuxkms-femtovg"
            self.assertNotIn("SLINT_BACKEND_LINUXFB", launcher.display_env())

    def test_service_generic_backend_still_selects_partial_rendering(self):
        with patch.dict(launcher.os.environ, {"SLINT_BACKEND": "linuxkms"}, clear=True), \
                patch.object(launcher.os, "access", return_value=True), \
                patch("builtins.open", side_effect=[mock_open(read_data=s)() for s in ("2048,1536", "32")]):
            env = launcher.display_env()
            self.assertEqual(env["SLINT_BACKEND"], "linuxkms-software")
            self.assertEqual(env["SLINT_BACKEND_LINUXFB"], "1")

    def test_panel_not_its_keyboard_interface(self):
        for n in (2, 10):
            devices = KEYBOARD + "\n" + PANEL.replace("event2", f"event{n}")
            with patch("builtins.open", mock_open(read_data=devices)):
                self.assertEqual(launcher.find_touch_device(), f"/dev/input/event{n}")

    def test_absent_touch_does_not_disable_display(self):
        with patch("builtins.open", mock_open(read_data=KEYBOARD)), \
                patch.object(launcher.glob, "glob", return_value=["HDMI"]), \
                patch.object(launcher, "_set_connector") as switch:
            with self.assertRaises(OSError):
                launcher.sleep_until_touch()
            switch.assert_not_called()

    def test_next_press_wakes_without_release_or_motion_trigger(self):
        def event(kind, code, value):
            return launcher.INPUT_EVENT.pack(0, 0, kind, code, value)

        release = event(1, 330, 0) + event(3, 57, -1) + event(3, 53, 88)
        for press in (event(1, 330, 1), event(3, 57, 0)):
            with patch.object(launcher.select, "select", return_value=([9], [], [])), \
                    patch.object(launcher.os, "read", side_effect=[release, press]) as read, \
                    patch.object(launcher.time, "sleep") as delay:
                launcher.wait_for_press(9)
                self.assertEqual(read.call_count, 2)
                delay.assert_not_called()

    def test_disconnect_and_service_stop_restore_display(self):
        for error in (OSError, SystemExit):
            with patch("builtins.open", mock_open(read_data=PANEL)), \
                    patch.object(launcher, "black_framebuffer", side_effect=OSError), \
                    patch.object(launcher.glob, "glob", return_value=["HDMI"]), \
                    patch.object(launcher, "_set_connector") as switch, \
                    patch.object(launcher, "_wait_for_display"), \
                    patch.object(launcher.signal, "signal", return_value="old") as register, \
                    patch.object(launcher, "wait_for_press", side_effect=error):
                with self.assertRaises(error):
                    launcher.sleep_until_touch()
                self.assertEqual(switch.call_args_list, [call("HDMI", "off"), call("HDMI", "detect")])
                register.assert_called_with(launcher.signal.SIGTERM, "old")

    def test_black_frame_clears_padding_without_crossing_mapping(self):
        with tempfile.TemporaryDirectory() as folder:
            fb = Path(folder)
            (fb / "virtual_size").write_text("1024,66\n")
            (fb / "stride").write_text("4112\n")
            (fb / "bits_per_pixel").write_text("32\n")
            raw = fb / "fb0"
            size = 4112 * 66
            raw.write_bytes(b"X" * size + b"tail")
            launcher.black_framebuffer(fb, raw)
            self.assertEqual(raw.read_bytes(), bytes(size) + b"tail")
            for field, invalid in (("stride", "2"), ("bits_per_pixel", "16"),
                                   ("virtual_size", "0,0")):
                original = (fb / field).read_bytes()
                (fb / field).write_text(invalid)
                with self.assertRaises(ValueError):
                    launcher.black_framebuffer(fb, raw)
                (fb / field).write_bytes(original)

    def test_black_sleep_keeps_signal_and_waits_for_one_new_touch(self):
        for error in (None, OSError, SystemExit):
            with patch("builtins.open", mock_open(read_data=PANEL)), \
                    patch.object(launcher, "black_framebuffer") as black, \
                    patch.object(launcher, "_set_connector") as switch, \
                    patch.object(launcher.signal, "signal", return_value="old") as register, \
                    patch.object(launcher, "wait_for_press", side_effect=error) as wait:
                if error:
                    with self.assertRaises(error):
                        launcher.sleep_until_touch()
                else:
                    launcher.sleep_until_touch()
                black.assert_called_once()
                wait.assert_called_once()
                switch.assert_not_called()
                register.assert_called_with(launcher.signal.SIGTERM, "old")

    def test_player_ends_naturally_or_via_touch(self):
        for status in (0, None):
            proc = Mock()
            proc.poll.return_value = status
            with patch("builtins.open", mock_open(read_data=PANEL)), \
                    patch.object(launcher.bt_audio, "alsa_config", return_value=""), \
                    patch.object(launcher.subprocess, "Popen", return_value=proc), \
                    patch.object(launcher, "wait_for_press"):
                launcher.play_video("mock-video")
                self.assertEqual(proc.terminate.called, status is None)
                proc.kill.assert_not_called()

    def test_headset_is_private_default_for_player_only(self):
        named = tempfile.NamedTemporaryFile
        def make_file(**kwargs):
            self.assertEqual(kwargs.pop("dir"), "/run/slint-os")
            return named(**kwargs)
        config = launcher.bt_audio.alsa_config("bluealsa:DEV=00:11:22:33:44:55,PROFILE=a2dp")
        with patch.object(launcher.tempfile, "NamedTemporaryFile", side_effect=make_file), \
                patch.object(launcher.bt_audio, "alsa_config", return_value=config), \
                patch.dict(launcher.os.environ, {}, clear=True), \
                patch.object(launcher, "find_touch_device", return_value=launcher.os.devnull), \
                patch.object(launcher.subprocess, "Popen", return_value=Mock()) as start, \
                patch.object(launcher, "wait_for_press"):
            launcher.play_video("sample")
            argv = start.call_args.args[0]
            self.assertIn("--audio-device=alsa/default", argv)
            self.assertIn("--audio-fallback-to-null=yes", argv)
            self.assertNotIn("00:11:22:33:44:55", " ".join(argv))
            conf = start.call_args.kwargs["env"]["ALSA_CONFIG_PATH"]
            self.assertFalse(Path(conf).exists())
            self.assertNotIn("ALSA_CONFIG_PATH", launcher.os.environ)


if __name__ == "__main__":
    unittest.main()
