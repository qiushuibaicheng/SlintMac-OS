"""Offline Slint inbox tests. No network, display, or qrencode required."""
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import receive


class TestQR(unittest.TestCase):
    def test_music_qr_has_large_pixels_and_full_quiet_zone(self):
        side = 33
        white = b"  "*side + b"\n"
        row = b"  "*4 + b"##"*25 + b"  "*4 + b"\n"
        with patch.object(receive.subprocess, "run",return_value=SimpleNamespace(
                stdout=white*4+row*25+white*4)) as run:
            image=receive._qr("http://192.0.2.1:8891/bind",compact=True)
        self.assertIn("2",run.call_args.args[0])
        self.assertEqual(image.shape,(396,396,3))
        self.assertEqual(image[47,48,0],255)
        self.assertEqual(list(image[48,48,i] for i in range(3)),[16]*3)
        self.assertEqual(image[348,48,0],255)

    def test_qr_passes_url_only_over_stdin_and_preserves_margin(self):
        sample = b" " * 90 + b"\n"
        code = sample * 4 + (b"  " * 4 + b"##" * 37 + b"  " * 4 + b"\n") * 37 + sample * 4
        url = "http://10.72.15.42:8892/#dummy"
        with patch.object(receive.subprocess, "run", return_value=SimpleNamespace(stdout=code)) as run:
            image = receive._qr(url)
        self.assertEqual(run.call_args.kwargs["input"], url.encode())
        self.assertNotIn("dummy", str(run.call_args.args))
        self.assertEqual(image.shape, (360, 360, 3))
        self.assertEqual(image[31, 32, 0], 255)
        self.assertEqual(image[32, 32, 1], 16)
        self.assertEqual(image[328, 32, 2], 255)
        with patch.object(receive.subprocess, "run", return_value=SimpleNamespace(stdout=b"bad")):
            with self.assertRaises(ValueError):
                receive._qr(url)


class TestReceiver(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name).resolve()
        self.callbacks = []
        self.window = SimpleNamespace(active_tab=6, ip_text="192.168.77.15", wg_ip_text="10.72.15.42")
        self.ui_thread = threading.get_ident()
        self.slint = Mock()
        self.slint.ListModel = list
        self.slint.Image.load_from_array.side_effect = self.image
        self.receiver = receive.Receive(self.slint)
        self.addCleanup(self.receiver.close)
        for mocked in (
            patch.object(receive.native_session, "INBOX", self.directory),
            patch.object(receive.inbox, "start", side_effect=self.start),
            patch.object(receive, "_prepare", side_effect=lambda ip, url, cancel, cb: cb("ready", ip)),
        ):
            mocked.start()
            self.addCleanup(mocked.stop)

    def image(self, value):
        self.assertEqual(threading.get_ident(), self.ui_thread)
        return value

    def start(self, ip, notify, *, mode):
        session = SimpleNamespace(mode=mode, close=Mock(), url="fake", notify=notify)
        self.callbacks.append(session)
        return session

    def wait_for(self, ready):
        limit = time.monotonic() + 2
        while time.monotonic() < limit:
            self.receiver.poll(self.window)
            if ready():
                return
            time.sleep(.005)
        self.fail("no UI update")

    def test_receive_and_leave(self):
        w, r = self.window, self.receiver
        r.action(w, "lan")
        self.assertTrue(w.receive_pending)
        self.wait_for(lambda: w.receive_live)
        self.assertEqual(w.receive_qr, w.ip_text)
        self.assertEqual(self.callbacks[-1].mode, "lan")
        self.assertLessEqual(w.receive_seconds, 180)
        self.assertGreater(w.receive_seconds, 176)
        self.assertFalse(w.receive_pending)
        (self.directory / "旅途.txt").write_bytes(b"content")
        self.callbacks[0].notify("received", "/unrelated.txt")
        self.wait_for(lambda: w.receive_names == ["旅途.txt"])
        w.active_tab = 3
        r.poll(w)
        self.callbacks[0].close.assert_called_once()
        self.assertFalse(w.receive_live or w.receive_pending)
        self.assertEqual(w.receive_seconds, 0)
        self.assertEqual(r.select(0), ("files", None))
        r.action(w, "wg")
        self.assertEqual(len(self.callbacks), 1)

    def test_stale_result_after_switch_and_cancel(self):
        w, r = self.window, self.receiver
        r.action(w, "lan")
        r.action(w, "wg")
        r.action(w, "stop")
        self.assertFalse(w.receive_pending)
        r.action(w, "wg")
        self.callbacks[0].notify("error", "stale")
        self.wait_for(lambda: w.receive_live)
        self.assertEqual(w.receive_qr, w.wg_ip_text)
        self.assertEqual(self.callbacks[-1].mode, "wg")
        self.callbacks[0].notify("expired", "")
        r.poll(w)
        self.assertTrue(w.receive_live)
        self.assertEqual(w.receive_hint, "")
        self.callbacks[-1].notify("expired", "")
        r.poll(w)
        self.assertFalse(w.receive_live)
        self.callbacks[-1].close.assert_called_once()

    def test_no_fallback_ip_and_disconnect(self):
        w, r = self.window, self.receiver
        for act, ip in [("lan", "0.0.0.0"), ("lan", "10.72.15.42"), ("wg", "192.168.77.15"), ("wg", "未连接")]:
            w.ip_text = w.wg_ip_text = ip
            r.action(w, act)
            self.assertTrue(w.receive_hint)
            self.assertFalse(self.callbacks)
        w.wg_ip_text = "10.72.15.42"
        r.action(w, "wg")
        self.wait_for(lambda: w.receive_live)
        w.wg_ip_text = "未连接"
        r.tick(w)
        self.assertFalse(w.receive_live)
        self.assertTrue(w.receive_hint)
        self.callbacks[0].close.assert_called_once()

    @patch.object(receive.inbox.net_profile, "wg_interface")
    def test_address_change_closes_session_without_ui_probes(self, probe):
        w, r = self.window, self.receiver
        w.wg_ip_text = "172.21.14.5"
        r.action(w, "wg")
        self.wait_for(lambda: w.receive_live)
        self.assertEqual(w.receive_qr, "172.21.14.5")
        w.wg_ip_text = "172.21.14.6"
        r.tick(w)
        self.assertFalse(w.receive_live)
        self.callbacks[-1].close.assert_called_once()
        probe.assert_not_called()

    def test_timeout_and_error(self):
        w, r = self.window, self.receiver
        r.action(w, "lan")
        self.wait_for(lambda: w.receive_live)
        r._deadline = time.monotonic() - 1
        r.tick(w)
        self.assertFalse(w.receive_live)
        r.action(w, "lan")
        self.wait_for(lambda: len(self.callbacks) == 2)
        self.callbacks[-1].notify("error", "端口被占用")
        r.poll(w)
        self.assertFalse(w.receive_live or w.receive_pending)
        self.assertEqual(w.receive_hint, "端口被占用")

    def test_recent_files_and_selection(self):
        w, r = self.window, self.receiver
        names = ["old.mp4", "笔记.txt", "旅行 1.JPG", "sound.m4a", "clip.MOV", "unknown.desktop"]
        for i, name in enumerate(names + [".incoming-part", ".hidden.png"]):
            path = self.directory / name
            path.write_bytes(b"a" * 1024)
            os.utime(path, (100 + i, 100 + i))
        (self.directory / "dir.png").mkdir()
        try:
            (self.directory / "link.txt").symlink_to(self.directory / names[0])
        except OSError:
            pass
        self.wait_for(lambda: len(w.receive_names) == 5)
        self.assertEqual(w.receive_names, names[:0:-1])
        self.assertEqual(w.receive_sizes, ["1.0 KB"] * 5)
        self.assertEqual(w.receive_ids, ["files", "video", "music", "photos", "editor"])
        for i in (-1, 5, 0):
            self.assertEqual(r.select(i), ("files", None))
        for i in range(1, 5):
            self.assertEqual(r.select(i), (w.receive_ids[i], str(self.directory / w.receive_names[i])))
        (self.directory / "笔记.txt").unlink()
        self.assertEqual(r.select(4), ("files", None))
        r.action(w, "refresh")
        self.wait_for(lambda: "old.mp4" in w.receive_names)

    def test_lrc_is_a_companion_not_a_playable_or_previewable_file(self):
        w, r = self.window, self.receiver
        (self.directory / "demo.LRC").write_bytes(b"[00:01]sample")
        self.wait_for(lambda: getattr(w, "receive_names", []) == ["demo.LRC"])
        self.assertEqual(w.receive_ids, ["files"])
        self.assertIn("歌词", w.receive_sizes[0])
        self.assertEqual(r.select(0), ("files", None))

    def test_js_only_displays_manual_import_hint_and_never_hands_off_a_path(self):
        w, r = self.window, self.receiver
        (self.directory / "source.Js").write_bytes(b"// private-fixture")
        self.wait_for(lambda: getattr(w, "receive_names", []) == ["source.Js"])
        self.assertEqual(w.receive_ids, ["files"])
        for label in ("JS", "音乐", "手动导入"):
            self.assertIn(label, w.receive_sizes[0])
        self.assertNotIn("private-fixture", w.receive_sizes[0])
        with patch.object(receive.native_session, "validate_path") as validate:
            self.assertEqual(r.select(0), ("files", None))
            validate.assert_not_called()
