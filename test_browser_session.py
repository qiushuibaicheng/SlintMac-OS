"""Offline browser handoff checks. No X server, user bus or device access."""
import os
from contextlib import nullcontext
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

import browser_session as browser
from browser_media import RK3528, SYSTEM


class BrowserSessionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.user = SimpleNamespace(pw_uid=1001, pw_gid=1002)
        self.alsa = Mock(return_value="")
        self.profile = self.enterContext(patch.object(browser, "platform_profile", return_value=RK3528))
        self.enterContext(patch.dict(sys.modules, pwd=SimpleNamespace(getpwnam=lambda _: self.user),
                                     bt_audio=SimpleNamespace(alsa_config=self.alsa)))

    def test_xinit_uses_only_private_client_mounts_and_preserves_cursor(self):
        with patch.object(browser, "ROOT", self.tmp), patch.object(browser, "_credentials") as files, \
             patch.object(browser.subprocess, "run") as run:
            files.return_value.__enter__.return_value = ("private-auth", "client")
            run.return_value.returncode = 0
            self.assertEqual(browser.run_browser("1360x768", volume=37), 0)
            files.assert_called_once_with(1001, 1002, False)
            args = run.call_args.args[0]
            self.assertEqual(args[:6], ["/usr/bin/xinit", "/usr/bin/unshare", "--mount",
                                        "--propagation", "private", "/bin/bash"])
            self.assertEqual(Path(args[6]).name, "browser_xsession.sh")
            self.assertEqual(args[7:12], ["--", "/usr/bin/Xorg", ":0", "vt1", "-config"])
            self.assertEqual(Path(args[12]).name, "native-xorg.conf")
            self.assertEqual(args[13:], ["-nolisten", "tcp", "-auth", "private-auth"])
            env = run.call_args.kwargs["env"]
            self.assertEqual((env["BROWSER_MODE"], env["SLINT_BROWSER_VOLUME"]), ("1360x768", "37"))
            self.assertNotIn("SLINT_BROWSER_MPP", env)
            self.assertEqual(env["BROWSER_DECODER"], "rkmpp")
            self.profile.return_value = SYSTEM
            browser.run_browser("1360x768;exec", muted=True)
            self.assertEqual(run.call_args.kwargs["env"]["BROWSER_DECODER"], "system")
            files.assert_called_with(1001, 1002, True)
            self.assertEqual(run.call_args.kwargs["env"]["BROWSER_MODE"], "")
            self.assertEqual(run.call_args.kwargs["env"]["SLINT_BROWSER_VOLUME"], "0")

    def test_rejects_root_account_or_root_group(self):
        with patch.object(browser, "_credentials") as files:
            for uid, gid in ((0, 1000), (1000, 0)):
                self.user.pw_uid, self.user.pw_gid = uid, gid
                with self.assertRaises(PermissionError):
                    browser.run_browser()
            files.assert_not_called()
        with patch.object(browser.os, "geteuid", create=True, return_value=0):
            with self.assertRaises(PermissionError):
                browser._client()

    def test_fbdev_requires_confirmed_tv_and_retries_only_without_mapping(self):
        driver = self.tmp / "web-xorg/drivers/fbdev_drv.so"
        driver.parent.mkdir(parents=True)
        driver.touch()
        with patch.object(browser, "ROOT", self.tmp), patch.object(browser, "_start_x") as start, \
             patch("tv_framebuffer.visible_tv", side_effect=lambda _: nullcontext(True)) as visible, \
             patch.object(Path, "exists", return_value=False):
            for mode in ("2048x1536", "3840x2160", "", None):
                browser.run_browser(mode)
                self.assertIs(start.call_args.args[-1], False)
            visible.assert_not_called()
            start.reset_mock()
            start.side_effect = [None, 0]
            self.assertEqual(browser.run_browser("1360x768"), 0)
            self.assertEqual([c.args[-1] for c in start.call_args_list], [True, False])
            start.reset_mock()
            start.side_effect = [0]
            self.assertEqual(browser.run_browser("1360x768"), 0)
            start.assert_called_once()
            self.assertIs(start.call_args.args[-1], True)
            visible.side_effect = lambda _: nullcontext(False)
            start.side_effect = [0]
            browser.run_browser("1280x720")
            self.assertIs(start.call_args.args[-1], False)

    def test_tv_geometry_and_driver_alone_do_not_authorize_rockchip_vop(self):
        driver = self.tmp / "web-xorg/drivers/fbdev_drv.so"
        driver.parent.mkdir(parents=True)
        driver.touch()
        with patch.object(browser, "ROOT", self.tmp), patch.object(browser, "_start_x") as start, \
             patch("tv_framebuffer.visible_tv") as visible, patch.object(Path, "exists", return_value=False):
            for profile in (SYSTEM, RK3528._replace(display="system"),
                            RK3528._replace(tv_modes=("1920x1080",))):
                with self.subTest(profile=profile):
                    self.profile.return_value = profile
                    start.reset_mock()
                    browser.run_browser("1360x768", volume=44, brightness=58)
                    start.assert_called_once_with(self.user, "1360x768", 44, 58, False)
                    visible.assert_not_called()

    def test_fallback_depends_on_first_window_marker_not_the_exit_code(self):
        with patch.object(browser, "_credentials") as files, patch.object(browser.subprocess, "run") as run:
            files.return_value.__enter__.return_value = ("private-auth", self.tmp)
            run.return_value.returncode = 0
            self.assertIsNone(browser._start_x(self.user, "1360x768", 80, 58, True))
            self.assertEqual(Path(run.call_args.args[0][12]).name, "browser-fbdev.conf")
            self.assertEqual(run.call_args.kwargs["env"]["SLINT_BROWSER_VOP"], "1")
            run.return_value.returncode = 1
            self.assertEqual(browser._start_x(self.user, "1360x768", 80, 58, False), 1)
            self.assertEqual(run.call_args.kwargs["env"]["SLINT_BROWSER_VOP"], "0")
            (self.tmp / "mapped").touch()
            self.assertEqual(browser._start_x(self.user, "1360x768", 80, 58, True), 1)

    def test_auth_and_private_alsa_removed_even_on_interruption(self):
        tempdir = tempfile.TemporaryDirectory

        def private(*, dir, prefix):
            self.assertEqual(dir, "/run")
            return tempdir(dir=self.tmp, prefix=prefix)

        def xauth(cmd, **options):
            self.assertEqual(cmd[:3], ["/usr/bin/xauth", "-q", "-f"])
            self.assertRegex(options["input"], r"^add :0 MIT-MAGIC-COOKIE-1 [a-f0-9]{32}\n$")
            Path(cmd[3]).write_bytes(b"temporary")

        self.alsa.return_value = 'pcm.!default "null"'
        with patch.object(browser.tempfile, "TemporaryDirectory", side_effect=private), \
             patch.object(browser.subprocess, "run", side_effect=xauth), \
             patch.object(browser.os, "chown", create=True) as owner:
            with self.assertRaises(InterruptedError):
                with browser._credentials(1001, 1002, True) as (auth, runtime):
                    self.assertNotEqual(auth.parent, runtime)
                    self.assertEqual((runtime / "Xauthority").read_bytes(), b"temporary")
                    self.assertEqual((runtime / "asound.conf").read_bytes(), self.alsa.return_value.encode())
                    self.alsa.assert_called_once_with("null")
                    owner.assert_any_call(runtime, 1001, 1002)
                    owner.assert_any_call(runtime / "Xauthority", 1001, 1002)
                    owner.assert_any_call(runtime / "asound.conf", 1001, 1002)
                    self.assertNotIn(auth, [call.args[0] for call in owner.call_args_list])
                    raise InterruptedError
            self.assertFalse(list(self.tmp.iterdir()))

    def test_no_modeset_if_already_correct_interlaced_or_not_on_active_hdmi(self):
        data = ("Screen 0: minimum 320 x 200, current 1360 x 768, maximum 8192 x 8192\n"
                "HDMI-1 connected primary 1360x768+0+0\n"
                "   1360x768    60.02*+\n   1280x720    59.94\n"
                "   1920x1080i   60.00\n   1920x1080    50.00\n"
                "DP-1 disconnected\n   2048x1536   60.00\n")
        for request in (None, "", "1360x768", "1920x1080", "2048x1536", "1280x960"):
            self.assertEqual(browser._mode(data, request), ("1360x768", None))
        self.assertEqual(browser._mode(data, "1280x720")[1],
                         ["/usr/bin/xrandr", "--output", "HDMI-1", "--mode", "1280x720", "--rate", "59.94"])

    @staticmethod
    def snapshot(mode, rates):
        return ("Screen 0: current " + mode.replace("x", " x ") + ", maximum 8192 x 8192\n"
                f"HDMI-A-1 connected {mode}+0+0\n   {mode}   {rates}\n")

    def test_only_upgrade_confirmed_slow_refresh_and_prefer_nearest_sixty(self):
        for rates, selected in (("59.94+  50.00*  60.00", "60.00"),
                                ("60.20  30.00*+  59.94", "59.94"),
                                ("58.99*  59.80", "59.80"),
                                ("24.00*  60.02+", "60.02")):
            data = self.snapshot("1360x768", rates)
            self.assertEqual(browser._mode(data, "1360x768"),
                             ("1360x768", ["/usr/bin/xrandr", "--output", "HDMI-A-1",
                                           "--mode", "1360x768", "--rate", selected]))
        for rates in ("59.94* 60.00+", "59.00* 60", "60.02* 60", "120.00* 60", "60+ 50",
                      "24.00* 59.79 60.21", "30.00* 60i", "50.00*"):
            self.assertEqual(browser._mode(self.snapshot("1360x768", rates), "1360x768"),
                             ("1360x768", None))

    def test_unknown_four_k_high_refresh_and_multiple_heads_are_probe_only(self):
        for mode, rates in (("3840x2160", "30.00* 60.00+"), ("2560x1440", "50.00* 60.00+"),
                            ("1366x768", "50.00* 60.00+"), ("1360x768", "120.00* 60.00+")):
            data = self.snapshot(mode, rates) + "   1920x1080   60.00\n"
            for request in (mode, "1920x1080", None):
                self.assertEqual(browser._mode(data, request), (mode, None))
            self.assertEqual(browser._signal(data)[2], rates.split("*")[0])
        data = self.snapshot("1360x768", "50* 60") + "DP-1 connected 1360x768+0+0\n   1360x768  60*\n"
        self.assertIsNone(browser._mode(data, "1360x768")[1])

    def test_reprobe_after_request_and_use_actual_signal_even_when_it_differs(self):
        before = self.snapshot("1280x720", "50.00* 60.00") + "   1920x1080  60.00\n"
        for after, expected_rate, dpi in ((self.snapshot("1920x1080", "59.94* 60.00"), "59.94", "1.25"),
                                          (before, "50.00", "1")):
            with patch.dict(os.environ), patch.object(browser.subprocess, "check_output",
                                                       side_effect=[before, after]) as read, \
                 patch.object(browser.subprocess, "run") as run:
                run.return_value.returncode = 0
                browser._display("1920x1080")
                self.assertEqual(read.call_count, 2)
                self.assertEqual(run.call_args_list[0].args[0][-4:], ["--mode", "1920x1080", "--rate", "60.00"])
                self.assertEqual(os.environ["SLINT_BROWSER_HZ"], expected_rate)
                self.assertEqual(os.environ["SLINT_BROWSER_DISPLAY"], browser._signal(after)[0])
                self.assertEqual(os.environ["GDK_DPI_SCALE"], dpi)

    def test_panel_and_tv_use_actual_mode_scale(self):
        with patch.dict(os.environ), patch.object(browser.subprocess, "check_output") as read, \
             patch.object(browser.subprocess, "run") as run:
            settings = (("2048x1536", "2", "1"), ("1360x768", "1", "1"), ("1280x720", "1", "1"),
                        ("1920x1080", "1", "1.25"), ("2560x1440", "2", "1"),
                        ("3840x2160", "2", "1.25"), ("1366x768", "1", "1"))
            for mode, scale, dpi in settings:
                os.environ["SLINT_BROWSER_HZ"] = "50"
                read.return_value = "Screen 0: current " + mode.replace("x", " x ")
                browser._display(mode)
                self.assertEqual(os.environ["GDK_SCALE"], scale)
                self.assertEqual(os.environ["GDK_DPI_SCALE"], dpi)
                self.assertNotIn("SLINT_BROWSER_HZ", os.environ)
                self.assertEqual(run.call_args.args[0][0], "/usr/bin/xset")
            self.assertEqual(run.call_count, len(settings))

    def test_ime_and_exit_keys_belong_to_one_session(self):
        config = self.tmp / "config"
        wm = ET.parse(browser._profile(config))
        keys = wm.findall(".//{*}keybind")
        self.assertEqual({k.get("key") for k in keys}, {"F12", "W-Escape"})
        for key in keys:
            self.assertEqual(key.find("{*}action").get("name"), "Exit")
            self.assertEqual(key.findtext("{*}action/{*}prompt"), "no")
        profile = (config / "fcitx5/profile").read_text(encoding="utf-8")
        self.assertIn("Name=keyboard-us", profile)
        self.assertIn("Name=pinyin", profile)
        self.assertIn("Control+space", (config / "fcitx5/config").read_text(encoding="utf-8"))

    def test_gamma_only_on_tv_and_restored_after_interruption(self):
        with patch.dict(os.environ), patch.object(browser.subprocess, "check_output") as read, \
             patch.object(browser.subprocess, "run") as run:
            read.return_value = self.snapshot("2048x1536", "60.00*")
            self.assertIsNone(browser._display("2048x1536"))
            read.return_value = self.snapshot("1360x768", "60.02*")
            output = browser._display("1360x768")
            self.assertEqual(output, "HDMI-A-1")
            run.reset_mock()
            with browser._tv_brightness(None, 58), browser._tv_brightness(output, 100):
                run.assert_not_called()
            with self.assertRaises(InterruptedError):
                with browser._tv_brightness(output, 58):
                    raise InterruptedError
            self.assertEqual([c.args[0][-1] for c in run.call_args_list], ["0.6724", "1"])

    def test_client_script_keeps_decoder_private_and_drops_privileges_before_apps(self):
        body = (browser.ROOT / "browser_xsession.sh").read_bytes()
        self.assertNotIn(b"\r", body)
        script = body.decode("utf-8")
        self.assertLess(script.index("/proc/self/ns/mnt"), script.index("mount -t tmpfs"))
        self.assertLess(script.index("BROWSER_DECODER-rkmpp"), script.index("mount -t tmpfs"))
        self.assertNotIn("LIBGL_ALWAYS_SOFTWARE", script)
        self.assertLess(script.index("mount --bind"), script.index("SLINT_BROWSER_MPP=1"))
        self.assertIn("--reuid=mac --regid=mac --groups=audio,video,render", script)
        self.assertIn("--no-new-privs --bounding-set=-all /usr/bin/env -i", script)
        self.assertIn("GTK_IM_MODULE=fcitx XMODIFIERS=@im=fcitx", script)
        self.assertIn('/usr/bin/dbus-run-session -- /usr/bin/python3 -Es', script)
        for forbidden in ("--no-sandbox", "DISABLE_SANDBOX", "chmod /dev", "chown mac /dev",
                          "xhost", "killall", "pkill", "eval "):
            self.assertNotIn(forbidden, script)

    def test_closing_an_unresponsive_app_is_bounded_and_scoped(self):
        exited, app = Mock(), Mock()
        exited.poll.return_value = 0
        app.poll.return_value = None
        app.wait.side_effect = [subprocess.TimeoutExpired("browser", 2), 0]
        browser._stop([exited, app])
        app.terminate.assert_called_once_with()
        app.kill.assert_called_once_with()
        exited.terminate.assert_not_called()
        exited.kill.assert_not_called()

    def simulate_client(self, *, mapped):
        wm, ime, app = (Mock(returncode=None) for _ in range(3))
        # A shortcut exits Openbox. A stalled cold start never receives one.
        wm.poll.side_effect = [None, 0, 0] if mapped else [None, None]
        ime.poll.return_value = app.poll.return_value = None
        xlib = Mock()
        conn = xlib.display.Display.return_value
        conn.screen.return_value.root.get_full_property.side_effect = [
            SimpleNamespace(value=[51]), SimpleNamespace(value=[52] if mapped else [])]
        with patch.dict(sys.modules, Xlib=xlib), \
             patch.dict(os.environ, XDG_CONFIG_HOME=str(self.tmp / "config"), clear=True), \
             patch.object(browser.os, "geteuid", create=True, return_value=1001), \
             patch.object(browser.os, "getegid", create=True, return_value=1002), \
             patch.object(browser.Path, "home", return_value=self.tmp), \
             patch.object(browser, "_display"), patch.object(browser, "time") as clock, \
             patch.object(browser.signal, "SIGHUP", create=True, new=1), \
             patch.object(browser.signal, "signal"), \
             patch.object(browser.subprocess, "Popen", side_effect=[wm, ime, app]) as launch:
            clock.monotonic.side_effect = [2, 3, 49, 49, 49, 49, 49]
            result = browser._client()
        self.assertEqual(launch.call_args.args[0], ["/usr/bin/python3", "-Es", str(browser.ROOT / "browser.py")])
        self.assertEqual(launch.call_args.kwargs["stderr"], subprocess.DEVNULL)
        app.terminate.assert_called_once_with()
        ime.terminate.assert_called_once_with()
        conn.close.assert_called_once_with()
        return result, wm

    def test_exit_key_returns_after_stopping_browser_and_ime(self):
        result, wm = self.simulate_client(mapped=True)
        self.assertEqual(result, 0)
        wm.terminate.assert_not_called()

    def test_stalled_cold_start_returns_instead_of_leaving_an_empty_desktop(self):
        result, wm = self.simulate_client(mapped=False)
        self.assertNotEqual(result, 0)
        wm.terminate.assert_called_once_with()

    def test_tv_imports_early_but_waits_for_wm_before_mapping(self):
        for failed in (True, False):
            app, wm, ime = Mock(), Mock(returncode=0), Mock()
            app.stdin = self.enterContext(tempfile.TemporaryFile())
            wm.poll.return_value = 0
            xlib = Mock()
            root = xlib.display.Display.return_value.screen.return_value.root
            root.get_full_property.return_value = None if failed else SimpleNamespace(value=[51])
            with patch.dict(sys.modules, Xlib=xlib), patch.object(browser.signal, "signal"), \
                 patch.object(browser.signal, "SIGHUP", create=True, new=1), \
                 patch.object(browser.subprocess, "Popen", side_effect=[app, wm, ime]) as start, \
                 patch.object(app.stdin, "write", wraps=app.stdin.write) as write:
                app.returncode = None
                result = browser._run_apps(self.tmp / "openbox.xml", preload=True)
                self.assertEqual(result, int(failed))
                self.assertEqual(start.call_args_list[0].args[0][-1], "--wait-wm")
                self.assertEqual(start.call_args_list[0].kwargs["stdin"], subprocess.PIPE)
                if failed:
                    write.assert_not_called()
                else:
                    write.assert_called_once_with(b"1")
                self.assertTrue(app.stdin.closed)


if __name__ == "__main__":
    unittest.main()
