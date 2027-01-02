"""Exercise the TV viewport and renderer fallback without a device."""
import contextlib
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import Mock, mock_open, patch

import launcher
import tv_framebuffer as fb


class TestTV(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = root = Path(folder)
        self.enterContext(patch.object(fb, "FB", root))
        self.enterContext(patch.object(fb, "DRI", root))
        (root / "name").write_text("rockchipdrmfb")
        (root / "stride").write_text("8192")
        (root / "summary").write_text("Display mode: 1360x768p60\n Esmart0-win0: ACTIVE\n")
        self.state = ("plane[58]: Esmart0-win0\nallocated by = [fbcon]\nformat=XR24 little-endian\n"
                      "pitch[0]=8192\noffset[0]=0\ncrtc-pos=1360x768+0+0\n"
                      "src-pos=1360.000000x768.000000+0.000000+0.000000\n")
        (root / "state").write_text(self.state)
        self.var = bytearray(160)
        fb.GEOMETRY.pack_into(self.var, 0, 2048, 1536, 2048, 1536, 0, 0, 32, 0)
        self.original = self.var.copy()
        self.writes = []
        self.enterContext(patch.object(fb, "ioctl", self.ioctl))
        self.enterContext(patch.object(fb, "open", mock_open(), create=True))

    def ioctl(self, file, op, data):
        if op == fb.GET_VAR:
            data[:] = self.var
            return
        self.assertEqual(op, fb.PUT_VAR)
        activate = struct.unpack_from("=I", data, 84)[0]
        self.writes.append(activate)
        if activate != fb.ACTIVATE_TEST:
            self.var[:] = data

    def test_oversized_buffer_preserves_pitch_and_restores_even_on_termination(self):
        with self.assertRaises(SystemExit):
            with fb.visible_tv("1360x768") as ok:
                self.assertTrue(ok)
                self.assertEqual(fb.GEOMETRY.unpack_from(self.var)[:4], (1360, 768, 2048, 1536))
                self.assertEqual(self.var[8:], self.original[8:])
                raise SystemExit
        self.assertEqual(self.var, self.original)
        self.assertEqual(self.writes, [2, 0, 0])

    def test_native_size_never_changes_fb_and_uncertain_primary_cannot_opt_in(self):
        struct.pack_into("=II", self.var, 0, 1360, 768)
        with fb.visible_tv("1360x768") as ok:
            self.assertTrue(ok)
        for state in (self.state.replace("[fbcon]", "python"), self.state.replace("8192", "5440"),
                      self.state.replace("1360", "1920"), ""):
            (self.root / "state").write_text(state)
            with fb.visible_tv("1360x768") as ok:
                self.assertFalse(ok)
        self.assertEqual(self.writes, [])

    def test_restore_leaves_changed_display_and_new_timing_alone(self):
        with fb.visible_tv("1360x768") as ok:
            self.assertTrue(ok)
            struct.pack_into("=I", self.var, 100, 12345)  # pixclock
        self.assertEqual(struct.unpack_from("=I", self.var, 100)[0], 12345)
        self.assertTrue(fb.panel_visible())
        with fb.visible_tv("1360x768") as ok:
            self.assertTrue(ok)
            struct.pack_into("=4I", self.var, 0, 1280, 720, 1280, 720)
        self.assertEqual(self.writes, [2, 0, 0, 2, 0])
        self.assertEqual(fb.GEOMETRY.unpack_from(self.var)[:4], (1280, 720, 1280, 720))

    def test_panel_rejects_stale_tv_viewport_or_offsets_even_in_2k_allocation(self):
        with patch.dict(launcher.os.environ, {"SLINT_TV_POINTER": "1"}, clear=True), \
             patch.object(launcher, "hdmi_mode", return_value="2048x1536"), \
             patch.object(launcher.os, "access", return_value=True), \
             patch.object(launcher, "open", create=True, side_effect=[
                 mock_open(read_data=s)() for s in ("2048,1536", "32") * 3]):
            for w, h, x in [(2048, 1536, 0), (1360, 768, 0), (2048, 1536, 4)]:
                struct.pack_into("=5I", self.var, 0, w, h, 2048, 1536, x)
                env = launcher.display_env()
                self.assertNotIn("SLINT_TV_POINTER", env)
                self.assertEqual("SLINT_BACKEND_LINUXFB" in env, w == 2048 and not x)
                self.assertEqual(env["SLINT_SCALE_FACTOR"], "1.8")
        self.assertEqual(self.writes, [])

    def test_rejected_probe_or_changed_scanout_rolls_back_before_fallback(self):
        with patch.object(fb, "ioctl", side_effect=OSError):
            with fb.visible_tv("1360x768") as ok:
                self.assertFalse(ok)
        with patch.object(fb, "_owns_scanout", side_effect=[True, False]):
            with fb.visible_tv("1360x768") as ok:
                self.assertFalse(ok)
                self.assertEqual(self.var, self.original)

    def test_crash_retries_separate_renderers_and_never_leaks_pointer_binding(self):
        with patch.dict(launcher.os.environ, {"SLINT_BACKEND": "linuxkms", "SLINT_TV_POINTER": "1"}, clear=True), \
                patch.object(launcher, "hdmi_mode", return_value="1920x1080"), \
                patch.object(launcher, "preferred_hdmi_mode", return_value="1360x768"), \
                patch.object(fb, "visible_tv", return_value=contextlib.nullcontext(True)), \
                patch.object(launcher.Path, "exists", return_value=False), \
                patch.object(launcher.Path, "is_file", return_value=True), \
                patch.object(launcher.subprocess, "run") as run:
            attempts = []
            def start(cmd, env):
                attempts.append(env.copy())
                return Mock(returncode=1)
            run.side_effect = start
            launcher.run_desktop(["python", "main.py"], launcher.display_env())
            self.assertEqual([a["SLINT_BACKEND"] for a in attempts], [
                "linuxkms-software", "linuxkms-software", "linuxkms-skia-software", "linuxkms-femtovg"])
            self.assertEqual([a.get("SLINT_TV_POINTER") for a in attempts], ["1", None, None, None])
            self.assertEqual([a.get("SLINT_BACKEND_LINUXFB") for a in attempts], ["1", "1", None, None])
            self.assertNotIn("SLINT_DRM_MODE", attempts[-1])
            self.assertEqual(attempts[-2]["SLINT_TV_SIZE"], "1536x864")
            self.assertEqual(attempts[-1]["SLINT_TV_SIZE"], "1360x768")
            self.assertEqual(attempts[-1]["SLINT_SCALE_FACTOR"], "1.0")
