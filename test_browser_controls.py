"""Offline GTK event ordering and isolated-world video controls."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, Mock, patch


class BrowserControls(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("_controls_ui", Path(__file__).with_name("browser.py"))
        ui = self.ui = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"gi": Mock(), "gi.repository": MagicMock()}):
            spec.loader.exec_module(ui)
        b = self.b = ui.Browser.__new__(ui.Browser)
        b.view, b.speed, b.entry, b.library = Mock(), Mock(), Mock(), Mock()
        b.saved, b.recent, b.notify, b.update = Mock(), Mock(), Mock(), Mock()
        b.win, b.set_full, b.sync_direct = Mock(), Mock(), Mock()
        b.direct, b.codec_policy = Mock(available=False), Mock(enabled=False)
        b.full = b.closing = b.diagnostics = b.reading = False
        b.document, b.media_menu = object(), 0
        b.entry_select_idle = b.popup = None
        b.entry.get_text.return_value = "https://example.org/"
        b.entry.is_focus.return_value = True
        b.entry.get_selection_bounds.return_value = ()
        self.row = [1280, 720, False, 1, 0, 2, 10, 120, True, 4, 1, 0, False, False, 10, True]
        b.view.evaluate_javascript_finish.return_value.to_string.return_value = json.dumps(self.row)
        self.buttons = {}
        def textbutton(label, action, bar):
            self.buttons[label] = action
            return Mock()
        b.textbutton = textbutton

    def test_ctrl_l_cancels_focus_in_idle_and_selects_before_first_keystroke(self):
        b = self.b
        b.popup = Mock()
        b.entry.grab_focus.side_effect = lambda: b.focus_entry(b.entry, Mock())
        self.ui.GLib.idle_add.return_value = 19
        self.ui.Gdk.ModifierType.CONTROL_MASK = 1
        self.ui.Gdk.ModifierType.MOD1_MASK = 2
        self.ui.Gdk.keyval_name.return_value = "l"
        self.assertTrue(b.key(None, Mock(state=1, keyval=76)))
        b.popup.popdown.assert_called_once()
        self.ui.GLib.idle_add.assert_called_once()
        self.ui.GLib.source_remove.assert_called_once_with(19)
        b.entry.select_region.assert_called_once_with(0, -1)
        self.assertIsNone(b.entry_select_idle)

    def test_mouse_focus_never_overwrites_new_text_drag_selection_or_focus_loss(self):
        for change in ("none", "typing", "selection", "blur"):
            with self.subTest(change=change):
                entry = self.b.entry
                entry.reset_mock()
                entry.get_text.return_value = "old"
                entry.is_focus.return_value = True
                entry.get_selection_bounds.return_value = ()
                self.assertFalse(self.b.focus_entry(entry, Mock()))
                idle = self.ui.GLib.idle_add.call_args.args[0]
                if change == "typing":
                    entry.get_text.return_value = "new"
                if change == "selection":
                    entry.get_selection_bounds.return_value = (1, 2)
                if change == "blur":
                    entry.is_focus.return_value = False
                self.assertFalse(idle())
                self.assertEqual(entry.select_region.call_count, int(change == "none"))

    def test_navigation_or_crash_discards_all_old_media_callbacks_and_popup(self):
        b = self.b
        for change in ("navigation", "crash"):
            with self.subTest(change=change):
                b.popup = popup = Mock()
                position = Mock()
                label = b.speed.get_child.return_value.set_text
                b.video(callback=position)
                result = b.view.evaluate_javascript.call_args.args[-1]
                b.video("v.playbackRate=2;", True)
                error = b.view.evaluate_javascript.call_args.args[-1]
                if change == "navigation":
                    b.loaded(b.view, self.ui.Web.LoadEvent.STARTED)
                    b.loaded(b.view, self.ui.Web.LoadEvent.COMMITTED)
                else:
                    b.crashed()
                    b.set_full.assert_called_once_with(False)
                popup.destroy.assert_called_once()
                self.assertIsNone(b.popup)
                b.notify.reset_mock()
                label.reset_mock()
                b.view.evaluate_javascript_finish.return_value.to_string.return_value = json.dumps(self.row)
                result(b.view, None)
                b.view.evaluate_javascript_finish.return_value.to_string.return_value = ""
                error(b.view, None)
                position.assert_not_called()
                b.notify.assert_not_called()
                label.assert_not_called()

    def open_rates(self):
        self.b.rates()
        calls = self.b.view.evaluate_javascript.call_args.args
        calls[-1](self.b.view, None)
        slider = self.ui.Gtk.Scale.new_with_range.return_value
        slider.get_value.return_value = .75
        return {c.args[0]: c.args[1] for c in slider.connect.call_args_list}

    def test_slider_only_commits_a_primary_release_and_returns_focus(self):
        b, events = self.b, self.ui.Gdk.EventType
        handlers = self.open_rates()
        release = handlers["button-release-event"]
        release(None, Mock(type=events.BUTTON_RELEASE, button=3))
        self.ui.Gdk.keyval_name.return_value = "Escape"
        handlers["key-release-event"](None, Mock(type=events.KEY_RELEASE))
        b.view.evaluate_javascript.assert_called_once()
        release(None, Mock(type=events.BUTTON_RELEASE, button=1))
        self.assertEqual(b.view.evaluate_javascript.call_count, 2)
        self.assertIn("v.currentTime=90.000", b.view.evaluate_javascript.call_args.args[0])
        b.popup.popdown.assert_called_once()
        b.view.grab_focus.assert_called_once()

    def test_old_controls_do_not_operate_on_next_page(self):
        b = self.b
        release = self.open_rates()["key-release-event"]
        self.ui.Gdk.keyval_name.return_value = "Right"
        b.loaded(b.view, self.ui.Web.LoadEvent.STARTED)
        self.buttons["2×"]()
        self.buttons["播 / 停"]()
        release(None, Mock(type=self.ui.Gdk.EventType.KEY_RELEASE))
        b.view.evaluate_javascript.assert_called_once()
        b.view.grab_focus.assert_not_called()

    def test_reopening_rates_discards_delayed_response_from_the_first_menu(self):
        b = self.b
        b.rates()
        old = b.view.evaluate_javascript.call_args.args[-1]
        b.rates()
        old(b.view, None)
        b.speed.get_child.return_value.set_text.assert_not_called()
        self.ui.Gtk.Scale.new_with_range.return_value.show.assert_not_called()

    @unittest.skipUnless(shutil.which("node"), "optional JavaScript runner unavailable")
    def test_real_control_scripts_bind_to_video_element_source_and_menu(self):
        b = self.b
        release = self.open_rates()["button-release-event"]
        def script():
            return b.view.evaluate_javascript.call_args.args[0]
        remember = script()
        release(None, Mock(type=self.ui.Gdk.EventType.BUTTON_RELEASE, button=1))
        seek = script()
        b.rates()
        newer = script()
        self.buttons["2×"]()
        rate = script()
        js = """
          const innerWidth=1280,innerHeight=720,getComputedStyle=v=>v.style;
          const make=()=>({style:{visibility:'visible',opacity:1},getBoundingClientRect:()=>
            ({left:0,top:0,right:1280,bottom:720}),currentSrc:'one',currentTime:10,
            paused:false,playbackRate:1,duration:120,seekable:{length:1},buffered:{length:0},
            addEventListener(name,callback){this[name]=callback;}});
          let v;
          const document={querySelectorAll:()=>[v]};
          const remember=()=>%s, seek=()=>%s, newer=()=>%s, rate=()=>%s;
          const results=[];
          for(const change of [()=>{},()=>v=make(),()=>v.currentSrc='two',()=>v.srcObject={},
                               ()=>v.emptied(),()=>v.style.visibility='hidden',()=>newer()]){
            v=make(); remember(); change(); seek(); results.push(v.currentTime);
          }
          rate(); results.push(v.playbackRate);
          v=make(); rate(); results.push(v.playbackRate);
          console.log(JSON.stringify(results));
        """ % (remember, seek, newer, rate)
        result = subprocess.check_output(["node", "-e", js], text=True, timeout=5)
        self.assertEqual(json.loads(result), [90, 10, 10, 10, 10, 10, 10, 2, 1])

    def test_long_history_builds_one_page_and_reaches_the_last_item(self):
        b = self.b
        rows = [(str(i), f"https://example.org/{i}") for i in range(300)]
        b.library.history.return_value = rows
        b.button = Mock(side_effect=lambda *_: Mock())
        b.open = Mock()
        b.listing(False)
        self.assertEqual(b.button.call_count, 16)
        b.popup.get_relative_to.return_value = b.recent
        b.listing(False)
        b.library.history.assert_called_once()
        for _ in range(18):
            b.button.reset_mock()
            self.buttons["下一页"]()
            self.assertLessEqual(b.button.call_count, 16)
        self.assertEqual(b.button.call_count, 12)
        self.buttons["上一页"]()
        self.buttons["下一页"]()
        b.button.call_args.args[1]()
        b.open.assert_called_once_with(rows[-1][1])

    def test_short_bookmarks_have_no_pager_and_history_clear_restores_focus(self):
        b = self.b
        b.library.bookmarks.return_value = []
        b.listing(True)
        self.assertFalse(self.buttons)
        b.library.history.return_value = [("title", "https://example.org/")]
        b.listing(False)
        self.assertEqual(list(self.buttons), ["清空历史"])
        self.buttons["清空历史"]()
        b.library.clear_history.assert_called_once()
        b.view.grab_focus.assert_called_once()
