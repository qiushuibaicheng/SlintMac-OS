"""No X display, device node, site or live settings needed."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import browser_engine
import browser_home
import launcher
from browser_media import MediaProfile, RK3528, SYSTEM


class BrowserIntegration(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        env = patch.dict(os.environ, {"XDG_RUNTIME_DIR": folder.name, "XDG_CACHE_HOME": folder.name}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_no_codec_still_sandboxes_web_content(self):
        context = Mock()
        with patch.object(browser_engine.subprocess, "Popen") as run:
            engine = browser_engine.VideoEngine(profile=RK3528)
            engine.configure(context)
            engine.close()
        run.assert_not_called()
        self.assertFalse(engine.guarded)
        self.assertNotIn("GST_PLUGIN_PATH_1_0", os.environ)
        context.set_sandbox_enabled.assert_called_once_with(True)
        context.add_path_to_sandbox.assert_called_once_with(str(self.root / "codec"), False)
        context.get_sandbox_enabled.return_value = False
        with self.assertRaises(RuntimeError):
            engine.configure(context)

    def test_muted_tv_uses_clocked_silence_even_without_mpp(self):
        os.environ.update(SLINT_BROWSER_DISPLAY="1360x768", SLINT_BROWSER_VOLUME="0")
        engine = browser_engine.VideoEngine(profile=RK3528)
        self.addCleanup(engine.close)
        self.assertEqual(os.environ["GST_AUDIO_SINK"], "fakeaudiosink")
        self.assertEqual(os.environ["GST_PLUGIN_FEATURE_RANK"], "fakeaudiosink:1024,alsasink:0")

    def test_missing_speaker_takes_the_silent_route_but_bt_is_unchanged(self):
        conf = self.root / "asound.conf"
        os.environ.update(ALSA_CONFIG_PATH=str(conf), SLINT_BROWSER_VOLUME="65")
        conf.write_text('pcm.!default { type plug slave.pcm "null" }')
        self.assertTrue(browser_engine.silent_output())
        conf.write_text('pcm.!default { type plug slave.pcm "bluealsa:DEV=..." }')
        self.assertFalse(browser_engine.silent_output())

    def test_direct_frame_counter_is_separate_expires_and_ignores_repeat_intervals(self):
        engine = browser_engine.VideoEngine(profile=RK3528)
        log = self.root / "vop.log"
        log.write_text("0 0 0 0 0 0 0 0 0 0\n2 2000000 1000000 62 0 1 0 0 0 2\n")
        self.assertIsNone(engine.last_scanout())
        engine.direct_available = True
        with patch.object(browser_engine.time, "monotonic", return_value=2.5):
            self.assertEqual(engine.last_scanout(), (60, 62, 0, 2))
        with patch.object(browser_engine.time, "monotonic", return_value=62):
            self.assertIsNone(engine.last_scanout())

    def test_heartbeat_has_a_deadline_and_an_immediate_off_switch(self):
        engine = browser_engine.VideoEngine(profile=RK3528)
        engine.control = 42
        with patch.object(os, "pwrite", create=True) as write, \
             patch.object(browser_engine.time, "monotonic_ns", return_value=4000000000):
            engine.set_direct(True)
            write.assert_called_with(42, bytes(8), 0)
            engine.direct_available = True
            engine.set_direct(True)
            write.assert_called_with(42, (5600000).to_bytes(8, "little"), 0)
            engine.set_direct(False)
            write.assert_called_with(42, bytes(8), 0)

    def test_stats_are_bounded_and_expire(self):
        engine = browser_engine.VideoEngine(profile=RK3528)
        engine.stats.write_text("x"*20000+"\n1000000 2 264 1280 720 1 0 1\n"
                                "2000000 2 264 1280 720 31 0 31\n")
        with patch.object(browser_engine.time, "monotonic", return_value=2.1):
            row, rate = engine.sample()
            self.assertEqual(rate, 30)
            self.assertEqual((row.direct, row.hw, row.sw), (31, 31, 0))
        with patch.object(browser_engine.time, "monotonic", return_value=5.1):
            self.assertEqual(engine.sample(), (None, None))

    def test_pointer_never_renews_grant_and_needs_visible_native_plane(self):
        import struct
        engine = browser_engine.VideoEngine(profile=RK3528)
        engine.control = 42
        engine.pointer_available = True
        with patch.object(os, "pwrite", return_value=16, create=True) as write, \
             patch.object(os, "pread", side_effect=[b"\x01", b"\x02", b"\x00"], create=True), \
             patch.object(browser_engine.time, "monotonic_ns", return_value=1000000):
            self.assertFalse(engine.move_pointer(32, 20))
            self.assertTrue(engine.move_pointer(100, 200))
            self.assertFalse(engine.move_pointer(200, 300))
            self.assertFalse(engine.pointer_available)
            write.assert_called_once_with(42, struct.pack("=qii", 1000, 100, 200), 16)

    def test_av1_software_rate_does_not_span_a_codec_change(self):
        engine = browser_engine.VideoEngine(profile=RK3528)
        engine.stats.write_text("1000000 2 264 1280 720 10 0 10\n"
                                "2000000 2 1 1280 720 0 40 0\n")
        with patch.object(browser_engine.time, "monotonic", return_value=2.1):
            row, rate = engine.sample()
            self.assertEqual((row.codec, row.hw, row.sw, row.direct), (1, 0, 40, 0))
            self.assertIsNone(rate)
        with engine.stats.open("a") as stream:
            stream.write("3000000 2 1 1280 720 0 64 0\n"
                         "3100000 2 1 1280 720 1 68 1\n")
        with patch.object(browser_engine.time, "monotonic", return_value=3.2):
            row, rate = engine.sample()
            self.assertEqual((row.sw, rate), (64, 24))

    @contextmanager
    def codec_session(self, mode="1360x768", *, profile=RK3528, mpp=True, plugin=True,
                      access=True, dav1d=True, start_error=None):
        # Use the public entry point with local empty plugin files. No IPC,
        # decoder executable, device tree or inherited host plugin settings.
        with tempfile.TemporaryDirectory(dir=self.root) as folder:
            root = Path(folder)
            if plugin:
                (root / "gst-slint").mkdir()
                (root / "gst-slint/libgstslintmpp.so").touch()
            if dav1d:
                (root / "gst-tv").mkdir()
                (root / "gst-tv/libgstslintdav1d.so").touch()
            env = {"XDG_RUNTIME_DIR": folder, "XDG_CACHE_HOME": folder,
                   "SLINT_BROWSER_DISPLAY": mode, "SLINT_BROWSER_VOP": "0"}
            if mpp:
                env["SLINT_BROWSER_MPP"] = "1"
            with patch.dict(os.environ, env, clear=True), patch.object(browser_engine, "ROOT", root), \
                 patch.object(os, "access", return_value=access), patch.object(socket, "socket"), \
                 patch.object(socket, "AF_UNIX", 1, create=True), \
                 patch.object(socket, "SOCK_SEQPACKET", 5, create=True), \
                 patch.object(subprocess, "Popen", side_effect=start_error) as start:
                engine = browser_engine.VideoEngine(profile=profile)
                try:
                    yield engine, start
                finally:
                    engine.close()

    def test_tv_scaling_and_av1_guard_follow_real_screen_even_without_vop(self):
        for mode, reduce, tv in (("1360x768", "1", True), ("1280x720", "1", True),
                                 ("1920x1080", "0", True), ("2048x1536", "0", False),
                                 ("3840x2160", "0", False), ("", "0", False)):
            with self.subTest(mode=mode), self.codec_session(mode) as (engine, start):
                start.assert_called_once()
                self.assertEqual(os.environ["SLINT_MPP_RGB"], "1")
                self.assertEqual(os.environ["SLINT_MPP_720"], reduce)
                for key in ("SLINT_DAV1D_RGB", "SLINT_DAV1D_720"):
                    self.assertEqual(os.environ.get(key), "1" if reduce == "1" else None)
                self.assertEqual(os.environ["WEBKIT_DISABLE_DMABUF_RENDERER"], "1")
                self.assertEqual(os.environ["WEBKIT_GST_DISABLE_GL_SINK"], "1")
                self.assertNotIn("DISPLAY", start.call_args.kwargs["env"])
                self.assertFalse(engine.direct_available)
                self.assertEqual(engine.guarded, {"av1"} if tv else set())
                ranks = {"slintmpph264dec:520", "slintmpph265dec:520"}
                paths = [str(engine.path.parent / "gst-slint")]
                if tv:
                    ranks.add("slintdav1ddec:520")
                    paths.append(str(engine.path.parent / "gst-tv"))
                self.assertEqual(set(os.environ["GST_PLUGIN_FEATURE_RANK"].split(",")), ranks)
                self.assertEqual(os.environ["GST_PLUGIN_PATH_1_0"].split(os.pathsep), paths)

    def test_unavailable_mpp_or_unknown_board_leaves_system_decoders_alone(self):
        for case in (dict(profile=SYSTEM), dict(profile=RK3528._replace(decoder="other")),
                     dict(profile=RK3528._replace(hardware=frozenset())),
                     dict(profile=RK3528._replace(hardware=frozenset({"av1"}))),
                     dict(mpp=False), dict(plugin=False), dict(access=False),
                     dict(start_error=OSError("cannot start decoder"))):
            with self.subTest(case=case), self.codec_session(**case) as (engine, start):
                if "start_error" in case:
                    start.assert_called_once()
                else:
                    start.assert_not_called()
                self.assertFalse(engine.direct_available)
                self.assertFalse(engine.guarded)
                for key in ("SLINT_MPP_SOCKET", "GST_PLUGIN_PATH_1_0", "GST_PLUGIN_FEATURE_RANK",
                            "SLINT_MPP_RGB", "SLINT_MPP_720"):
                    self.assertNotIn(key, os.environ)

    def test_declared_av1_hardware_is_not_an_installed_mpp_factory(self):
        newer = RK3528._replace(hardware=RK3528.hardware | {"av1"})
        with self.codec_session(profile=newer) as (engine, _):
            self.assertEqual(engine.guarded, {"av1"})
            self.assertEqual(set(os.environ["GST_PLUGIN_FEATURE_RANK"].split(",")),
                             {"slintmpph264dec:520", "slintmpph265dec:520", "slintdav1ddec:520"})

    def test_alternate_hardware_av1_backend_needs_no_rockchip_environment(self):
        mode = "1360x768"
        os.environ["SLINT_BROWSER_DISPLAY"] = mode
        profile = MediaProfile(decoder="alternate", hardware=frozenset({"h264", "av1"}),
                               slow_software=frozenset({"av1"}), tv_modes=(mode,), fallback="dav1d")
        backend = browser_engine.DecoderBackend("gst-alt/libgstalt.so",
                                                {"h264": "alth264dec", "av1": "altav1dec"},
                                                Mock(return_value=True), "Alternate")
        for library in (backend.plugin, "gst-slint/libgstslintmpp.so", "gst-tv/libgstslintdav1d.so"):
            path = self.root / library
            path.parent.mkdir()
            path.touch()
        with patch.dict(browser_engine.DECODERS, {"alternate": backend}), \
             patch.object(browser_engine, "ROOT", self.root), patch.object(subprocess, "Popen") as spawn, \
             patch.object(os, "access") as access, patch.object(socket, "socket") as listener:
            engine = browser_engine.VideoEngine(profile=profile)
            self.addCleanup(engine.close)
            backend.start.assert_called_once_with(engine, mode)
            spawn.assert_not_called()
            access.assert_not_called()
            listener.assert_not_called()
            self.assertEqual(engine.hardware_label, "Alternate")
            self.assertFalse(engine.guarded)
            self.assertFalse(engine.direct_available)
            self.assertIsNone(engine.control)
            self.assertEqual(os.environ["GST_PLUGIN_PATH_1_0"], str(self.root / "gst-alt"))
            self.assertEqual(set(os.environ["GST_PLUGIN_FEATURE_RANK"].split(",")),
                             {"alth264dec:520", "altav1dec:520"})
            for key in ("SLINT_BROWSER_MPP", "SLINT_MPP_SOCKET", "SLINT_MPP_RGB", "SLINT_MPP_720",
                        "SLINT_BROWSER_VOP", "WEBKIT_DISABLE_DMABUF_RENDERER", "WEBKIT_GST_DISABLE_GL_SINK"):
                self.assertNotIn(key, os.environ)

    def test_partial_mpp_support_disables_the_other_factory_in_the_same_plugin(self):
        for codec, supported, missing in (("h264", 264, 265), ("hevc", 265, 264)):
            profile = RK3528._replace(hardware=frozenset({codec}))
            with self.subTest(codec=codec), self.codec_session(profile=profile) as (engine, _):
                self.assertEqual(engine.guarded, {"av1"})
                self.assertEqual(set(os.environ["GST_PLUGIN_FEATURE_RANK"].split(",")),
                                 {f"slintmpph{supported}dec:520", f"slintmpph{missing}dec:0",
                                  "slintdav1ddec:520"})

    def test_no_private_av1_plugin_unless_installed_and_requested(self):
        for case in (dict(dav1d=False), dict(profile=RK3528._replace(fallback=""))):
            with self.subTest(case=case), self.codec_session(**case) as (engine, _):
                self.assertEqual(engine.guarded, {"av1"})
                self.assertEqual(os.environ["GST_PLUGIN_PATH_1_0"], str(engine.path.parent / "gst-slint"))
                self.assertNotIn("SLINT_DAV1D_RGB", os.environ)
                self.assertEqual(set(os.environ["GST_PLUGIN_FEATURE_RANK"].split(",")),
                                 {"slintmpph264dec:520", "slintmpph265dec:520"})

    def test_only_fresh_request_without_payload(self):
        marker = self.root / "browser.request"
        state = self.root / "state.json"
        state.write_text(json.dumps({"volume": 150, "muted": True, "brightness": 58}))
        with patch.object(launcher, "MAIN_PY", str(self.root / "main.py")), \
             patch.object(launcher, "hdmi_mode", return_value="1360x768"), \
             patch("browser_session.run_browser", return_value=0) as start:
            for payload in (b"", b"browser", b"browser\n ", b"browser\nhttps://example.org/"):
                marker.write_bytes(payload)
                self.assertFalse(launcher.browser_handoff(marker))
                self.assertFalse(marker.exists())
            start.assert_not_called()
            marker.write_bytes(b"browser\n")
            self.assertTrue(launcher.browser_handoff(marker))
            start.assert_called_once_with("1360x768", volume=100, muted=True, brightness=58)
            self.assertFalse(launcher.browser_handoff(marker))

    def test_home_escapes_saved_titles_and_links(self):
        page = browser_home.render([("<script>bad()</script>", "https://example.org/"),
                                    ("forbidden", "javascript:bad()")])
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>bad()", page)
        self.assertNotIn("javascript:bad()", page)
        self.assertIn("https://www.bilibili.com/", page)
