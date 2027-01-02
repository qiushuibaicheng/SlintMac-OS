"""Offline native-app checks. Never starts an X server or runs an application."""
import importlib.util
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import sys

spec = importlib.util.spec_from_file_location("native_session", Path(__file__).with_name("native_session.py"))
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)


def load_panel():
    """Load the event handlers without requiring GTK or opening a display."""
    spec = importlib.util.spec_from_file_location("native_panel", Path(__file__).with_name("native_panel.py"))
    panel = importlib.util.module_from_spec(spec)
    gi = Mock()
    overlay = SimpleNamespace(LinkPadOverlay=object, Gtk=Mock(), GLib=Mock(), Gdk=Mock(), xdo=Mock())
    with patch.dict(sys.modules, {"native_session": native, "gi": gi, "gi.repository": Mock(),
                                 "exit_overlay": overlay, "Xlib": Mock(), "native_panel": panel}):
        spec.loader.exec_module(panel)
    return panel


class TestNativeSession(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        home = self.root / "mac"
        self.inbox = home / "Downloads" / "Inbox"
        self.inbox.mkdir(parents=True)
        self.enterContext(patch.multiple(
            native, HOME=home, INBOX=self.inbox, PROFILE=home / ".slint-native",
            APPLICATIONS=self.root, XAUTHORITY=self.root / "native.Xauthority"))
        self.which = self.enterContext(patch.object(native.shutil, "which",
            side_effect=lambda program, **_: "/usr/bin/" + program))

    def test_availability_ignores_arbitrary_desktop_commands(self):
        self.assertEqual(native.available_apps(), native.APP_IDS)
        (self.root / "thunar.desktop").write_text("[Desktop Entry]\nExec=untrusted %f\n")
        self.assertEqual(native.app_command("files"), ["/usr/bin/thunar", str(self.inbox)])
        (self.root / "audacious.desktop").write_text("[Desktop Entry]\nTryExec=missing\n")
        self.which.side_effect = lambda name, **_: None if name == "missing" else name
        self.assertNotIn("music", native.available_apps())
        with self.assertRaises(FileNotFoundError):
            native.app_command("music")

    def test_argument_boundaries_and_strict_inbox(self):
        note = self.inbox / "a b & draft.txt"
        note.write_text("abc")
        self.assertEqual(native.app_command("editor", note), ["/usr/bin/mousepad", str(note)])
        self.assertEqual(native.app_command("files", note), ["/usr/bin/thunar", str(self.inbox)])
        for bad in ("../x", "https://example.org", self.inbox, note.parent / "missing",
                    self.root / "outside", self.inbox / ".." / "Inbox" / note.name):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                native.app_command("editor", bad)
        with self.assertRaises(ValueError):
            native.app_command("browser", note)
        with self.assertRaises(ValueError):
            native.run_app("bash")

    def test_symlinks_are_rejected(self):
        target = self.root / "outside.txt"
        target.touch()
        link = self.inbox / "link.txt"
        try:
            link.symlink_to(target)
        except OSError:
            # Windows can restrict symlink creation. Emulate the resolved path.
            link.touch()
            with patch.object(Path, "resolve", return_value=target), self.assertRaises(ValueError):
                native.validate_path("editor", link)
        else:
            with self.assertRaises(ValueError):
                native.validate_path("editor", link)

    def test_separate_browser_profile_and_normal_sandbox(self):
        args = native.app_command("browser")
        self.assertIn("--user-data-dir=" + str(native.PROFILE / "chromium"), args)
        self.assertIn("--lang=zh-CN", args)
        self.assertNotIn("--no-sandbox", args)
        self.assertNotIn("--ignore-certificate-errors", args)

    def test_only_user_profile_is_written(self):
        with patch.object(native.os, "geteuid", create=True, return_value=0):
            with self.assertRaises(PermissionError):
                native.prepare_profile()
        with patch.object(native.os, "geteuid", create=True, return_value=1000):
            native.prepare_profile()
            self.assertFalse((native.HOME / ".config").exists())
            marks = native.PROFILE / ".config/gtk-3.0/bookmarks"
            self.assertIn(self.inbox.as_uri(), marks.read_text(encoding="utf-8"))
            marks.write_text("custom")
            native.prepare_profile()
            self.assertEqual(marks.read_text(), "custom")

    def test_xinit_uses_auth_and_restricted_group_list(self):
        user = SimpleNamespace(pw_name="mac", pw_uid=1001, pw_gid=1001)
        groups = [SimpleNamespace(gr_name=g, gr_gid=i, gr_mem=["mac"])
                  for i, g in enumerate(("sudo", "audio", "video"), 100)]
        groups.append(SimpleNamespace(gr_name="render", gr_gid=103, gr_mem=[]))
        modules = dict(pwd=SimpleNamespace(getpwnam=lambda _: user),
                       grp=SimpleNamespace(getgrall=lambda: groups))
        with patch.dict(sys.modules, modules), patch.object(native, "_credentials") as auth, \
                patch.object(native.subprocess, "run") as run:
            auth.return_value.__enter__.return_value = self.root
            run.return_value.returncode = 0
            self.assertEqual(native.run_app("photos"), 0)
            auth.assert_called_once_with(1001, 1001)
            args = run.call_args.args[0]
            self.assertIn(":0", args)
            self.assertEqual(args[-4:], ["-nolisten", "tcp", "-auth", str(native.XAUTHORITY)])
            self.assertEqual(run.call_args.kwargs["env"]["NATIVE_GROUPS"], "101,102,103")
            self.assertEqual(run.call_args.kwargs["env"]["LANG"], "zh_CN.UTF-8")

    def test_window_switching_and_empty_session_timeout(self):
        for app, cls in zip(native.APP_IDS, ("Chromium", "Thunar", "org.xfce.mousepad",
                "Ristretto", "Audacious", "io.github.celluloid_player.Celluloid")):
            self.assertEqual(native.identify_app(("other", cls)), app)
        self.assertIsNone(native.identify_app(("Settings",)))
        self.assertFalse(native.session_finished(10, 1, {"browser": 18}, False))
        self.assertTrue(native.session_finished(18, 1, {"browser": 18}, False))
        self.assertFalse(native.session_finished(12, None, {}, True))
        self.assertFalse(native.session_finished(12, 11.6, {}, True))
        self.assertTrue(native.session_finished(12, 11, {}, True))

    def test_app_switch_focuses_existing_window_instead_of_relaunching(self):
        panel = load_panel()
        bar = panel.NativePanel.__new__(panel.NativePanel)
        bar._set_closing = Mock()
        bar.windows = Mock()
        bar.last_tap = (None, 0)
        bar.active = 2
        bar.clients = [panel.Client(1, "files", False), panel.Client(2, "editor", False)]
        with patch.object(panel.subprocess, "Popen") as start:
            bar.open_or_focus("files")
            bar.open_or_focus("files")
            bar.windows.activate.assert_called_once_with(1)
            start.assert_not_called()

    def test_cold_start_repeated_taps_do_not_duplicate_or_steal_focus(self):
        panel = load_panel()
        bar = panel.NativePanel.__new__(panel.NativePanel)
        bar._set_closing = Mock()
        bar.windows = Mock()
        bar.notice = Mock()
        bar.last_tap = (None, 0)
        bar.active = 2
        bar.clients = [panel.Client(2, "editor", False)]
        bar.children, bar.launches, bar.starting = [], {}, {}
        bar.closing = False
        proc = Mock(pid=100, returncode=None)
        proc.poll.return_value = None
        with patch.object(panel.subprocess, "Popen", return_value=proc) as start, \
                patch.object(panel.time, "monotonic", side_effect=[5, 5.1, 27, 28]):
            bar.open_or_focus("video")
            bar.open_or_focus("video")
            bar._check_launches(27, bar.clients)
            self.assertIn("video", bar.launches)
            bar.open_or_focus("video")
            start.assert_called_once()
            bar.open_or_focus("editor")
            bar.windows.reset_mock()
            bar.active = 3
            bar.clients.append(panel.Client(3, None, False, 100))
            bar._check_launches(30, bar.clients)
            self.assertEqual(bar.clients[-1].app, "video")
            bar.windows.activate.assert_called_once_with(2)
            self.assertFalse(bar.launches)

    def test_transient_x_error_keeps_window_state_and_poll_timer(self):
        panel = load_panel()
        bar = panel.NativePanel.__new__(panel.NativePanel)
        bar.clients = [panel.Client(2, "editor", False)]
        bar.poll_errors = 0
        bar._tick = Mock(side_effect=[RuntimeError, True])
        with patch("builtins.print"):
            self.assertTrue(bar.poll())
            self.assertTrue(bar.poll())
        self.assertEqual(bar.clients[0].xid, 2)
        self.assertEqual(bar.poll_errors, 0)
        panel.Gtk.main_quit.assert_not_called()

    def test_return_leaves_save_dialog_and_requires_confirmation_for_force(self):
        panel = load_panel()
        bar = panel.NativePanel.__new__(panel.NativePanel)
        bar.closing = bar.kb_visible = False
        bar.home_btn = bar.close_btn = Mock()
        bar.launches = {}
        bar.windows = Mock()
        bar.clients = [panel.Client(1, "editor", False), panel.Client(2, "editor", True)]
        bar.confirm_force = Mock()
        bar.on_exit(None)
        bar.windows.close.assert_called_once_with(1)
        bar.windows.activate.assert_called_once_with(2)
        panel.Gtk.main_quit.assert_not_called()
        bar.confirm_force.assert_not_called()
        bar.on_exit(None)
        bar.confirm_force.assert_called_once_with()
        bar.close_current(None)
        self.assertFalse(bar.closing)


if __name__ == "__main__":
    unittest.main()
