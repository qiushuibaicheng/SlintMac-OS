"""Exercise the actual scheduling and handoff decisions without starting an X server."""
import json
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock

import desktop


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.w = SimpleNamespace(_state={"wallpaper":"anime"}, active_tab=-1, quick_open=False, brightness=28,
                                 wall_busy=False, focus_text="", wall_hint="",
                                 launch_text="", _exit=Mock())
        self.write = Mock()
        self.player = Mock(error="")
        self.player.poll.return_value = None
        patcher = patch("desktop.VideoWall", return_value=self.player)
        self.factory = patcher.start()
        self.addCleanup(patcher.stop)
        self.enterContext(patch("desktop.Overlay.available", return_value=False))
        self.enterContext(patch("desktop.Overlay.effects_available", return_value=False))
        with patch("desktop.Path.is_file", return_value=True), patch("desktop.Receive"):
            self.d = desktop.Desktop(self.w, Mock(), self.write)
        self.d.receive = Mock()

    def test_source_only_desktop_does_not_start_a_decoder(self):
        self.player.reset_mock()
        module = Mock()
        w = SimpleNamespace(_state={"wallpaper":"anime"})
        with patch("desktop.Path.is_file", return_value=False), patch("desktop.Receive"):
            desk = desktop.Desktop(w, module, self.write)
            desk.poll(w)
        self.assertFalse(w.has_anime)
        self.assertEqual(w.wall_style, 1)
        self.assertEqual(w._state["wallpaper"], "anime")
        self.player.set_source.assert_not_called()
        self.player.poll.assert_not_called()
        module.Image.load_from_path.assert_not_called()

    def test_saved_sunlight_uses_overlay_and_falls_back_to_software_on_failure(self):
        self.player.reset_mock()
        w = SimpleNamespace(_state={"wallpaper":"anime"}, brightness=28, active_tab=-1,
                            wall_busy=False, quick_open=False)
        self.factory.reset_mock()
        with patch("desktop.Receive"), patch("desktop.Overlay") as layer:
            layer.available.return_value = True
            layer.effects_available.return_value = False
            layer.return_value.video = True
            layer.return_value.failed = False
            first = desktop.Desktop(w, Mock(), self.write)
            layer.assert_called_once_with(28)
            self.assertIs(first.overlay, layer.return_value)
            self.assertEqual(w.wall_style, 0)
            self.player.set_source.assert_not_called()
            self.factory.assert_not_called()
            layer.return_value.failed = True
            with patch("builtins.print"):
                first.poll(w)
            self.assertIsNone(first.overlay)
            self.factory.assert_called_once_with()
            self.player.set_source.assert_called_once_with("anime")
            first.close()

    def test_first_run_is_static_even_with_a_local_video_pack(self):
        self.factory.reset_mock()
        with patch("desktop.Receive"), patch("desktop.Overlay") as layer:
            layer.effects_available.return_value = False
            for available in (False, True):
                layer.available.return_value = available
                with patch("desktop.Path.is_file", return_value=available):
                    w = SimpleNamespace(_state={})
                    desk = desktop.Desktop(w, Mock(), self.write)
                    desk.poll(w)
                    self.assertEqual(w.wall_style, 1)
                    self.assertEqual(w.has_anime, available)
                    self.assertNotIn("wallpaper", w._state)
                    desk.close()
            layer.assert_not_called()
        self.factory.assert_not_called()

    def effects(self):
        factory = self.enterContext(patch("desktop.Overlay"))
        factory.available.return_value = False
        factory.effects_available.return_value = True
        factory.return_value = Mock(ready=False, failed=False, video=False)
        return factory

    def test_static_effects_do_not_key_or_decode_the_slint_background(self):
        effect = self.effects()
        layer = effect.return_value
        w = self.w
        self.d.action(w, "wall:coast")
        effect.assert_called_once_with(28, effects_only=True)
        self.d.poll(w)
        self.assertFalse(w.stage_ready or w.plane_ready)
        layer.ready = True
        self.d.poll(w)
        self.assertTrue(w.stage_ready)
        self.assertFalse(w.plane_ready)
        self.assertIsNone(self.d.player)
        self.player.poll.assert_not_called()
        w.brightness = 56
        self.d.poll(w)
        layer.poll.assert_called_with(True, 56)
        w.music_open = w.src_zoom = w.src_has_qr = True
        w.src_mode = 8
        self.d.poll(w)
        layer.poll.assert_called_with(True, 100)
        self.assertEqual(w.brightness, 56)
        layer.failed = True
        self.d.poll(w)
        self.d.poll(w)
        layer.close.assert_called_once_with()
        self.assertIsNone(self.d.overlay)
        self.assertFalse(w.stage_ready or w.plane_ready)
        self.assertEqual(w.wall_style, 1)
        self.factory.assert_called_once()
        effect.assert_called_once()

    def test_switch_releases_old_master_before_starting_a_new_one(self):
        factory = self.effects()
        standalone = factory.return_value
        standalone.ready = True
        video = Mock(ready=True, failed=False, video=True)
        self.d.action(self.w, "wall:coast")
        self.d.poll(self.w)
        factory.available.return_value = True
        def launch(*args, **kwargs):
            standalone.close.assert_called_once_with()
            return video
        factory.side_effect = launch
        self.d.action(self.w, "wall:anime")
        self.assertFalse(self.w.stage_ready or self.w.plane_ready)
        self.d.poll(self.w)
        self.assertTrue(self.w.stage_ready and self.w.plane_ready)
        self.d.action(self.w, "wall:anime")
        video.close.assert_not_called()
        self.assertTrue(self.w.plane_ready)
        self.assertEqual(factory.call_count, 2)
        self.d.close()
        video.close.assert_called_once_with()

    def test_user_clip_reuses_stage_and_suspends_upload_during_effects(self):
        factory = self.effects()
        stage = factory.return_value
        w = self.w
        self.d.action(w, "wall:coast")
        self.d.receive.select.return_value = "video", "/home/mac/Downloads/Inbox/sample.mp4"
        with patch("desktop.native_session.validate_path", return_value=True):
            self.d.action(w, "setvideo:1")
        factory.assert_called_once_with(28, effects_only=True)
        self.d.poll(w)
        self.player.set_compositor.assert_not_called()
        stage.ready = True
        self.d.poll(w)
        self.player.set_compositor.assert_called_once_with(stage.channel)
        self.assertTrue(w.stage_ready)
        self.assertFalse(w.plane_ready)
        w._motion = SimpleNamespace(link=None, lens_channel=None)
        for tab, link, lens in ((0, None, None), (-1, object(), None), (-1, None, object())):
            w.active_tab, w._motion.link, w._motion.lens_channel = tab, link, lens
            self.d.poll(w)
            self.player.poll.assert_called_with(False, True)
        w._motion.link = w._motion.lens_channel = None
        self.d.poll(w)
        self.player.poll.assert_called_with(True, True)
        self.player.set_compositor.assert_called_once_with(stage.channel)
        stage.failed = True
        self.d.poll(w)
        self.assertFalse(w.stage_ready or w.plane_ready)
        self.player.set_compositor.assert_called_with(None)
        self.assertEqual(w.wall_style, 2)
        self.player.poll.assert_called_with(True, True)
        self.assertEqual(self.player.set_source.call_count, 2)

    def test_video_failure_retries_only_the_independent_compositor(self):
        factory = self.effects()
        stage = factory.return_value
        stage.ready = True
        self.d._stop_software()
        self.d.overlay = Mock(ready=True, failed=True, video=True)
        self.w.stage_ready = self.w.plane_ready = True
        with patch("builtins.print"):
            self.d.poll(self.w)
        self.assertFalse(self.w.stage_ready or self.w.plane_ready)
        self.assertIs(self.d.overlay, stage)
        self.d.poll(self.w)
        self.assertTrue(self.w.stage_ready)
        self.assertFalse(self.w.plane_ready)
        self.player.set_compositor.assert_called_once_with(stage.channel)
        self.player.set_source.assert_called_with("anime")
        self.d.action(self.w, "wall:coast")
        self.assertIsNone(self.d.player)
        self.assertIs(self.d.overlay, stage)
        self.d.action(self.w, "wall:anime")
        self.player.set_compositor.assert_called_with(stage.channel)
        self.assertEqual(self.player.set_compositor.call_count, 2)
        factory.assert_called_once_with(28, effects_only=True)

    def test_private_posters_load_once_and_use_the_normal_decoder(self):
        self.assertTrue(self.w.has_anime)
        loader = self.d.module.Image.load_from_path
        self.assertEqual(loader.call_count, 2)
        self.assertIs(self.w.coast_art, loader.return_value)
        self.assertIs(self.w.anime_art, loader.return_value)
        self.d.poll(self.w)
        self.assertEqual(loader.call_count, 2)

    def test_desktop_and_compositor_wallpaper_order(self):
        for available, broken, expected, calls in (
            (("coast.png", "horizon.png"), None, "coast.png", ["coast.png"]),
            (("horizon.png",), None, "horizon.png", ["horizon.png"]),
            (("coast.png", "horizon.png"), "coast.png", "horizon.png", ["coast.png", "horizon.png"]),
            (("horizon.png",), "horizon.png", "svg-binding", ["horizon.png"]),
            ((), None, "svg-binding", []),
        ):
            with self.subTest(available=available, broken=broken):
                w = SimpleNamespace(coast_art="svg-binding")
                seen = []
                def load(path):
                    name = Path(path).name
                    seen.append(name)
                    if name == broken:
                        raise ValueError("bad image")
                    return name
                module = SimpleNamespace(Image=SimpleNamespace(load_from_path=load))
                with patch.object(Path, "is_file", lambda p: p.name in available), \
                        patch.object(Path, "is_symlink", return_value=False):
                    desktop._load_wall_assets(w, module)
                self.assertEqual((w.coast_art, seen), (expected, calls))
        # A different backdrop while dragging would flash at every handoff.
        source = Path(__file__).with_name("rkcomp.c").read_text("utf8")
        order = [source.index(f'load_art("assets/{name}")')
                 for name in ("coast.png", "horizon.png", "horizon.svg")]
        self.assertEqual(order, sorted(order))

    def test_dock_throttles_only_software_uploads_and_release_is_immediate(self):
        self.player.set_source.assert_called_once_with("anime")
        self.d.poll(self.w)
        self.player.poll.assert_called_with(True, True)
        self.w.wall_busy = True
        self.player.poll.return_value = object()
        with patch("desktop.time.monotonic",return_value=5):
            self.d.poll(self.w)
            self.player.poll.assert_called_with(True, True)
            self.player.poll.reset_mock()
            self.d.poll(self.w)
            self.player.poll.assert_not_called()
            self.w.wall_busy = False
            self.d.poll(self.w)
            self.player.poll.assert_called_once_with(True, True)
        self.w.active_tab = 5
        self.w.wall_busy = False
        self.d.poll(self.w)
        self.player.poll.assert_called_with(False, True)

    def test_control_panel_keeps_desktop_and_floating_window_video_live(self):
        layer = self.d.overlay = Mock(ready=True,failed=False)
        w = self.w
        for w.active_tab in (-1, 4):
            for w.quick_open,w.brightness in ((False,58),(True,58),(True,64),(True,58),(False,58)):
                self.d.poll(w)
                layer.poll.assert_called_with(True,w.brightness)
        w.quick_open = True
        w.zoomed = True
        self.d.poll(w)
        layer.poll.assert_called_with(False,58)
        w.active_tab, w.zoomed = -1, False
        self.d.action(w,"pause")
        for w.quick_open in (False,True,False):
            self.d.poll(w)
            layer.poll.assert_called_with(False,58)
        self.d.action(w,"pause")
        self.d.poll(w)
        layer.poll.assert_called_with(True,58)
        self.player.poll.assert_not_called()

    def test_control_panel_respects_music_cover_and_qr_brightness(self):
        layer = self.d.overlay = Mock(ready=True,failed=False)
        w = self.w
        w.active_tab, w.brightness = 3, 58
        w.music_open = w.quick_open = w.song_scene = True
        w.src_zoom = False
        self.d.poll(w)
        layer.poll.assert_called_with(False,58)
        w.song_scene = False
        w.src_zoom = w.src_has_qr = True
        w.src_mode = 8
        self.d.poll(w)
        layer.poll.assert_called_with(False,58)
        w.quick_open = False
        self.d.poll(w)
        layer.poll.assert_called_with(False,100)

    def test_control_panel_keeps_software_video_live_until_manual_pause(self):
        self.w.quick_open = True
        self.d.poll(self.w)
        self.player.poll.assert_called_once_with(True, True)
        self.d.action(self.w, "pause")
        self.d.poll(self.w)
        self.player.poll.assert_called_with(False, True)

    def test_tv_pointer_holds_software_video_and_preserves_manual_pause(self):
        for busy, paused, active in ((True,False,False), (False,False,True), (False,True,False)):
            self.w.pointer_busy = busy
            self.w.video_paused = paused
            self.d.poll(self.w)
            self.player.poll.assert_called_with(active, True)
            self.assertEqual(self.w.video_paused, paused)
        layer = self.d.overlay = Mock(ready=True, failed=False)
        self.w.pointer_busy, self.w.video_paused = True, False
        self.d.poll(self.w)
        layer.poll.assert_called_once_with(True, self.w.brightness)

    def test_continuous_hardware_dock_sweep_respects_pause(self):
        layer = self.d.overlay = Mock(ready=True,failed=False)
        w = self.w
        w.brightness = 42
        for w.wall_busy in (False,True,True,False):
            self.d.poll(w)
            layer.poll.assert_called_with(True,42)
        w.wall_busy = w.video_paused = True
        self.d.poll(w)
        layer.poll.assert_called_with(False,42)
        self.player.poll.assert_not_called()

    def test_hardware_visible_around_window_but_not_under_fullscreen(self):
        layer = self.d.overlay = Mock(ready=True,failed=False)
        w = self.w
        w.brightness = 53
        w.active_tab = 3
        w.music_open = w.wall_busy = True
        w.src_zoom = False
        for w.song_scene, w.zoomed, playing in ((False,False,True),(True,False,False),
                                               (False,True,False),(False,False,True)):
            self.d.poll(w)
            layer.poll.assert_called_with(playing,53)

    def test_hardware_zoom_contrast_is_temporary(self):
        layer = self.d.overlay = Mock(ready=True,failed=False)
        w = self.w
        w.brightness = 28
        w.music_open = w.src_zoom = w.src_has_qr = True
        w.src_mode = 8
        self.d.poll(w)
        layer.poll.assert_called_once_with(False,100)
        self.assertEqual(w.brightness,28)
        w.src_zoom = False
        self.d.poll(w)
        layer.poll.assert_called_with(False,28)
        w.music_open = False
        self.d.poll(w)
        layer.poll.assert_called_with(True,28)

    def test_coast_stops_playback(self):
        self.d.action(self.w, "wall:coast")
        self.d.poll(self.w)
        self.player.close.assert_called_once()
        self.player.poll.assert_not_called()
        self.assertEqual(self.w._state["wallpaper"], "coast")

    def test_pause_and_error_fallback(self):
        self.d.action(self.w, "pause")
        self.d.poll(self.w)
        self.player.poll.assert_called_once_with(False,True)
        self.d.action(self.w, "pause")
        self.player.error = "bad"
        self.d.poll(self.w)
        self.assertEqual(self.w.wall_style, 1)
        self.assertTrue(self.w.wall_hint)

    def test_custom_file_and_clock(self):
        self.w.active_tab = 6
        self.d.receive.select.return_value = "video", "/home/mac/Downloads/Inbox/my.mp4"
        with patch("desktop.native_session.validate_path", return_value=True):
            self.d.action(self.w, "setvideo:1")
        self.assertEqual(self.w.active_tab, -1)
        self.assertEqual(self.w.video_name, "my.mp4")
        self.assertEqual(self.w._state["wallpaper"], "custom")
        self.d.action(self.w, "clock")
        self.assertFalse(self.w._state["wall_clock"])

    def test_legacy_launch_requests_cannot_switch_desktops(self):
        for command in ("start:editor", "start:files", "open:0", "start:browser",
                        "browser:", "browser:https://example.invalid", "browser\n"):
            self.d.action(self.w, command)
            self.d.poll(self.w)
        self.write.assert_not_called()
        self.w._exit.assert_not_called()

    def test_browser_only_hands_off_a_fixed_marker_before_desktop_exit(self):
        self.w.active_tab = 5
        self.w._exit.side_effect = lambda: self.write.assert_called_once_with(
            "/run/slint-os/browser.request", b"browser\n")
        self.d.action(self.w, "browser")
        self.w._exit.assert_called_once_with()
        self.assertEqual(self.w.active_tab, 5)

    def test_browser_request_error_keeps_desktop_open(self):
        self.write.side_effect = OSError("storage unavailable")
        self.d.action(self.w, "browser")
        self.assertIn("浏览器", self.w.launch_text)
        self.w._exit.assert_not_called()
        self.player.close.assert_not_called()

    def test_preview_cannot_reopen_after_dismiss(self):
        self.w.active_tab = 6
        self.w.look_open = True
        self.d.previewing = True
        self.d.previews.put((self.d.preview_id, "stale", object()))
        self.d.action(self.w,"look-close")
        self.d.poll(self.w)
        self.assertFalse(self.w.look_open)
        self.assertFalse(self.w.look_ready)
        self.assertEqual(self.w.look_text,"")

    def test_focus_continues_away_from_desktop(self):
        with patch('desktop.time.time',return_value=10000):
            self.d.action(self.w,"focus:25")
            self.assertEqual(self.w.focus_text, "25:00")
        self.w.active_tab = 4
        with patch('desktop.time.time',return_value=11501):
            self.d.tick(self.w)
            self.assertEqual(self.w.focus_text,"已完成")
            self.d.action(self.w,"focus:0")
            self.assertEqual(self.w.focus_text,"")

