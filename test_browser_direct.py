"""No display, GTK installation, video decoder or network required."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, Mock, call, patch

from browser_direct import DirectVideo, PROBE


class DirectTest(unittest.TestCase):
    def setUp(self):
        self.engine = Mock(direct_available=True)
        self.loop = Mock()
        self.replies = []
        self.direct = DirectVideo(self.engine, self.loop, self.replies.append)
        self.clock = self.enterContext(patch("browser_direct.time.monotonic", return_value=0))

    def tick(self, now):
        self.clock.return_value = now
        timeout, callback = self.loop.timeout_add.call_args.args
        self.assertEqual(timeout, 600)
        self.assertTrue(callback())

    def test_unavailable_or_disabled_does_not_probe(self):
        disabled = DirectVideo(Mock(direct_available=False), self.loop, self.replies.append)
        disabled.enabled = True
        disabled.sync(True)
        self.direct.sync(False)
        self.direct.enabled = False
        self.direct.sync(True)
        self.loop.timeout_add.assert_not_called()

    def test_quiet_period_fresh_renewals_and_loss_of_video(self):
        self.direct.sync(True)
        self.direct.sync(True)
        self.loop.timeout_add.assert_called_once()
        self.tick(1.5)
        self.assertFalse(self.replies)
        for now, reply in ((1.8, True), (2.4, True), (3, False), (4.8, "true")):
            self.tick(now)
            self.replies.pop()(reply)
        self.assertEqual(self.engine.set_direct.call_args_list, [call(True), call(True), call(False)])

    def test_input_revokes_immediately_and_discards_delayed_result(self):
        self.direct.sync(True)
        self.tick(1.8)
        self.replies.pop()(True)
        self.tick(2.4)
        self.direct.interrupt()
        self.engine.set_direct.assert_called_with(False)
        self.replies.pop()(True)
        self.tick(3.0)
        self.direct.interrupt()
        self.tick(4.5)
        self.assertFalse(self.replies)
        self.tick(4.8)
        self.replies.pop()(True)
        self.assertEqual(self.engine.set_direct.call_args_list, [call(True), call(False), call(True)])

    def test_navigation_then_reentry_cannot_reuse_old_reply(self):
        self.direct.sync(True)
        self.tick(1.8)
        self.direct.sync(False)
        self.direct.sync(False)
        self.loop.source_remove.assert_called_once_with(self.loop.timeout_add.return_value)
        self.direct.sync(True)
        self.replies.pop()(True)
        self.engine.set_direct.assert_not_called()

    def test_lost_document_reply_does_not_block_the_next_page(self):
        self.direct.sync(True)
        self.tick(1.8)
        old = self.replies.pop()
        self.direct.sync(False)
        self.direct.sync(True)
        self.tick(3.6)
        current = self.replies.pop()
        old(True)
        self.assertTrue(self.direct.pending)
        self.engine.set_direct.assert_not_called()
        current(True)
        self.engine.set_direct.assert_called_once_with(True)

    def pointer_fixture(self):
        ui = self.browser_module()
        b = ui.Browser.__new__(ui.Browser)
        b.full, b.direct, b.engine = True, self.direct, self.engine
        b.edge_timer = b.edge = None
        b.win, b.view = Mock(), Mock()
        b.win.get_allocated_height.return_value = 768
        b.reveal_tools = Mock()
        b.engine.pointer_available = True
        b.engine.move_pointer.return_value = True
        self.direct.sync(True)
        self.tick(1.8)
        self.replies.pop()(True)
        m = ui.Gdk.ModifierType
        m.BUTTON1_MASK, m.BUTTON2_MASK, m.BUTTON3_MASK = 1, 2, 4
        ev = Mock(type=ui.Gdk.EventType.MOTION_NOTIFY, x_root=640, y_root=380, state=0)
        ev.get_pointer_emulated.return_value = False
        return ui, b, ev

    def test_motion_does_not_touch_the_grant_or_leave_pending_timers(self):
        ui, b, event = self.pointer_fixture()
        for i in range(180):
            event.x_root = 500+i
            self.assertTrue(b.activity(b.view,event))
        b.engine.move_pointer.assert_called_with(679,380)
        b.reveal_tools.assert_not_called()
        ui.GLib.timeout_add.assert_not_called()
        self.engine.set_direct.assert_called_once_with(True)
        event.state = 1
        self.assertFalse(b.activity(b.view,event))
        self.engine.set_direct.assert_called_with(False)

    def test_edge_crossing_and_dwell_are_different(self):
        ui, b, event = self.pointer_fixture()
        event.y_root = 720
        self.assertFalse(b.activity(b.view,event))
        event.y_root = 400
        self.assertTrue(b.activity(b.view,event))
        ui.GLib.source_remove.assert_called_once()
        event.y_root = 18
        self.assertFalse(b.activity(b.view,event))
        self.engine.set_direct.assert_called_once_with(True)
        with patch.object(ui,"time") as clock:
            clock.monotonic.return_value = b.edge_last+.25
            ui.GLib.timeout_add.call_args.args[1]()
        self.engine.set_direct.assert_called_with(False)
        b.reveal_tools.assert_called_once()

    def test_pointer_loss_allows_web_controls(self):
        _, b, event = self.pointer_fixture()
        b.engine.pointer_available = False
        self.assertFalse(b.activity(b.view,event))
        b.engine.move_pointer.assert_not_called()
        self.engine.set_direct.assert_called_with(False)

    def test_touch_allows_web_controls(self):
        _, b, event = self.pointer_fixture()
        event.get_pointer_emulated.return_value = True
        self.assertFalse(b.activity(b.view,event))
        b.engine.move_pointer.assert_not_called()
        self.engine.set_direct.assert_called_with(False)

    def test_spa_progress_and_modifier_keys_do_not_revoke_scanout(self):
        ui, b, event = self.pointer_fixture()
        b.sync_direct = Mock()
        for _ in range(10):
            b.location_changed()
        ui.Gdk.keyval_name.return_value = "Shift_L"
        ev = MagicMock(is_modifier=False)
        self.assertFalse(b.key(None,ev))
        event.type = ui.Gdk.EventType.KEY_RELEASE
        self.assertFalse(b.activity(b.view,event))
        self.engine.set_direct.assert_called_once_with(True)

    def test_late_reply_or_lost_capability_cannot_request_output(self):
        self.direct.sync(True)
        self.tick(1.8)
        self.clock.return_value = 2.8
        self.replies.pop()(True)
        self.tick(3.4)
        self.assertFalse(self.replies)
        self.tick(4.6)
        self.engine.direct_available = False
        self.replies.pop()(True)
        self.engine.set_direct.assert_not_called()

    def test_stalled_probe_is_not_duplicated_and_fails_closed(self):
        self.direct.sync(True)
        self.tick(1.8)
        self.replies.pop()(True)
        self.tick(2.4)
        self.tick(3.0)
        self.tick(5)
        self.assertEqual(len(self.replies), 1)
        self.replies.pop()(True)
        self.assertEqual(self.engine.set_direct.call_args_list, [call(True), call(False)])

    def browser_module(self):
        spec = importlib.util.spec_from_file_location("_ui", Path(__file__).with_name("browser.py"))
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"gi": Mock(), "gi.repository": MagicMock()}):
            spec.loader.exec_module(module)
        return module

    def test_first_load_cannot_replace_early_address_or_submission(self):
        module = self.browser_module()
        b = module.Browser.__new__(module.Browser)
        b.closing = False
        b.view, b.entry, b.library = Mock(), Mock(), Mock()
        b.view.get_uri.return_value = None
        b.view.is_loading.return_value = False
        b.entry.is_focus.return_value = True
        b.library.bookmarks.return_value = []
        b.back, b.forward, b.star = Mock(), Mock(), Mock()
        self.assertFalse(b.start_page())
        b.update(b.view)
        b.entry.set_text.assert_not_called()
        b.view.grab_focus.assert_not_called()
        b.view.load_html.assert_called_once()
        b.view.is_loading.return_value = True
        self.assertFalse(b.start_page())
        b.view.is_loading.return_value = False
        b.view.get_uri.return_value = "https://example.org/"
        self.assertFalse(b.start_page())
        b.view.load_html.assert_called_once()

    def test_browser_focus_stats_navigation_and_shortcuts(self):
        module = self.browser_module()
        b = module.Browser.__new__(module.Browser)
        b.direct, b.popup = self.direct, None
        b.full = b.native_full = True
        b.diagnostics = b.closing = False
        b.win, b.view = Mock(), Mock()
        b.view.get_uri.return_value = "https://example.org/"
        b.view.is_loading.return_value = True  # A progressive MP4 may still be loading.
        b.committed = True
        b.win.is_active.return_value = b.view.has_focus.return_value = True
        b.direct_button, b.notify, b.reveal_tools = Mock(), Mock(), Mock()
        for obj, attr in ((b, "full"), (b, "native_full"), (b, "diagnostics"), (b, "closing"),
                          (b.win.is_active, "return_value"), (b.view.has_focus, "return_value"),
                          (b, "committed")):
            b.sync_direct()
            self.assertIsNotNone(self.direct.timer)
            old = getattr(obj, attr)
            setattr(obj, attr, not old)
            b.sync_direct()
            self.assertIsNone(self.direct.timer)
            setattr(obj, attr, old)
        b.sync_direct()
        b.speed, b.update = Mock(), Mock()
        b.loaded(b.view, module.Web.LoadEvent.STARTED)
        self.assertIsNone(self.direct.timer)
        b.loaded(b.view, module.Web.LoadEvent.COMMITTED)
        self.assertIsNotNone(self.direct.timer)
        for name in ("MOTION_NOTIFY", "SCROLL", "BUTTON_PRESS", "BUTTON_RELEASE"):
            self.tick(self.clock.return_value + 1.8)
            self.replies.pop()(True)
            self.assertFalse(b.activity(None, Mock(type=getattr(module.Gdk.EventType, name))))
            self.engine.set_direct.assert_called_with(False)
        b.reveal_tools.assert_called_once()
        module.Gdk.keyval_name.return_value = "F9"
        self.assertTrue(b.key(None, MagicMock()))
        self.assertFalse(self.direct.enabled)
        self.assertIsNone(self.direct.timer)
        b.toggle_direct()  # The same action is reachable with the mouse.
        self.assertTrue(self.direct.enabled)
        self.assertIsNotNone(self.direct.timer)


@unittest.skipUnless(shutil.which("node"), "optional JavaScript test runner unavailable")
class VideoProbeTest(unittest.TestCase):
    def test_isolated_webkit_predicate(self):
        # Run exactly the probe sent to WebKit against small DOM fixtures.
        script = """
          const innerWidth = 1360, innerHeight = 768;
          const getComputedStyle = () => ({visibility:'visible', opacity:1});
          const video = (props={}, w=1360, h=768, x=0, y=0) => ({
            paused:false, readyState:4, videoWidth:1920, videoHeight:1080, textTracks:[],
            getBoundingClientRect:()=>({width:w,height:h,left:x,top:y,right:x+w,bottom:y+h}),
            ...props
          });
          function probe(videos, doc={}) {
            const document = {querySelectorAll:()=>videos, ...doc};
            return %s;
          }
          const good = [probe([video()]),probe([video({},1360,768*.80)]),
                        probe([video({videoHeight:1088},1000,560,180,104)])];
          const bad = [probe([]), probe([video(),video()]), probe([video({paused:true})]),
            probe([video({seeking:true})]), probe([video({readyState:1})]), probe([video({ended:true})]),
            probe([video({textTracks:[{mode:'showing'}]})]),probe([video({videoWidth:720})]),
            probe([video({webkitPresentationMode:'picture-in-picture'})]),
            probe([video()],{pictureInPictureElement:{}}), probe([video()],{hidden:true}),
            probe([video({checkVisibility:()=>false})]),probe([video({},900,768,230)]),
            probe([video({},1360,480,0,144)]),probe([video({},980,550,0,109)]),
            probe([video({},1360,768,0,-200)])];
          console.log(JSON.stringify([good,bad]));
        """ % PROBE
        out = subprocess.check_output(["node", "-e", script], text=True, timeout=5)
        good, bad = json.loads(out)
        self.assertTrue(all(good), good)
        self.assertFalse(any(bad), bad)
