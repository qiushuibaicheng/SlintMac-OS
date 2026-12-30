"""Opt-in hidden Slint component checks. No physical keys, network or device.

Run on a development workstation with SLINT_TEST_KEYS=1 and Slint installed.
The regular offline suite covers the Python controller without a UI backend.
"""
import os
from pathlib import Path
import shutil
import tempfile
import unittest


@unittest.skipUnless(os.environ.get("SLINT_TEST_KEYS") == "1", "requires a workstation Slint backend")
class HardwareKeys(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import slint
        source = Path(__file__).resolve().parent
        if not (source / "app.slint").exists():
            source = source.parents[1] / "ui"
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        dest = Path(temp.name)
        for p in source.glob("*.slint"):
            shutil.copyfile(p, dest / p.name)
        shutil.copytree(source / "assets", dest / "assets")
        # Expose the real routing function in a throwaway copy only. Never
        # show a window, run the app controller or inject native input.
        ui = dest / "app.slint"
        code = ui.read_text("utf-8")
        point = code.index("    function physical-key(")
        key_names = ("Return", "Escape", "Tab", "Backspace", "LeftArrow", "RightArrow",
                     "UpArrow", "PageUp", "PageDown")
        methods = "".join(f"    public function key-{i}() -> string {{ return Key.{name}; }}\n"
                          for i, name in enumerate(key_names))
        methods += """    public function press(value:string, ctrl:bool, alt:bool, shift:bool, repeat:bool) -> bool {
            return root.physical-key({text:value, modifiers:{control:ctrl,alt:alt,shift:shift},
                                      repeat:repeat}) == EventResult.accept;
        }
        public function ask-restart() { root.confirm-reboot = true; }
"""
        ui.write_text(code[:point] + methods + code[point:], "utf-8")
        cls.ui = slint.load_file(str(ui), style="cupertino-light")
        cls.keys = key_names
        # A second harness exercises the editor's capture handler and its
        # actual accepted callback, including both ends of the result list.
        panel = dest / "mission.slint"
        code = panel.read_text("utf-8").replace("            FocusScope {", "            nav := FocusScope {")
        point = code.index("    init => { field.focus(); }", code.index("component Spotlight"))
        panel.write_text(code[:point] + """    public function pick(delta:int) {
            if delta == 0 { field.accepted(); }
            else { nav.capture-key-pressed({text: delta > 0 ? Key.DownArrow : Key.UpArrow}); }
        }
""" + code[point:], "utf-8")
        harness = dest / "probe.slint"
        harness.write_text("""import { Spotlight } from "mission.slint";
export component Probe inherits Window {
    out property <int> selected: -1;
    public function choose(n:int) -> int { panel.pick(n); return root.selected; }
    panel := Spotlight {
        results: [{key:7,tab:0}, {key:8,tab:1}];
        act(op,n) => { root.selected = n; }
        shortcut(e) => { return reject; }
    }
}""", "utf-8")
        cls.probe = slint.load_file(str(harness), style="cupertino-dark")

    def setUp(self):
        a = self.app = self.ui.SlintOS()
        self.events = []
        self.special = {v: getattr(a, f"key_{i}")() for i, v in enumerate(self.keys)}
        for callback in ("wm", "bili_text", "music_text", "music_action", "edit_bili_search",
                         "turn_bili_page", "dy_action", "run_action", "search_bili",
                         "ime_toggle", "connect_wifi", "bili_account_action"):
            setattr(a, callback, lambda *args, name=callback: self.events.append((name, *args)))

    def key(self, text, ctrl=False, alt=False, shift=False, repeat=False):
        return self.app.press(self.special.get(text, text), ctrl, alt, shift, repeat)

    def test_spotlight_arrows_only_move_selection_enter_opens_the_selected_result(self):
        view = self.probe.Probe()
        self.assertEqual([view.choose(i) for i in (1, 1, 0, -1, -1, 0)], [-1, -1, 8, 8, 8, 7])

    def test_shortcuts_and_repeats(self):
        self.app.active_tab = 2
        self.key(" ", ctrl=True)
        self.key("Tab", alt=True, shift=True)
        self.key("UpArrow", ctrl=True)
        self.key("RightArrow", ctrl=True)
        self.key("m", ctrl=True)
        self.key("w", ctrl=True)
        self.key("w", ctrl=True, repeat=True)
        self.key("Tab", alt=True, repeat=True)
        self.key("w", ctrl=True, alt=True)
        self.assertEqual(self.events, [("wm", "search", 0), ("wm", "cycle", 1),
                         ("wm", "overview", 0), ("wm", "space", 1),
                         ("wm", "min", 2), ("wm", "close", 2)])

    def test_search_capture_and_native_editor_passthrough(self):
        a = self.app
        a.active_tab = 1
        self.key("PageDown")
        self.key("f", ctrl=True)
        a.bili_search_open = True
        self.key("w", ctrl=True)
        self.key("Tab", alt=True)
        self.key("b")
        self.key("Backspace")
        self.key(" ", ctrl=True)
        a.bili_query = "test"
        self.key("Return")
        self.key("Return", repeat=True)
        self.key("Escape")
        self.assertEqual(self.events, [("turn_bili_page", 1), ("edit_bili_search", True),
                         ("wm", "cycle", 0), ("bili_text", "b"), ("run_action", "bili_back"), ("ime_toggle",),
                         ("search_bili", "test", 1), ("edit_bili_search", False)])
        a.finder_open = True
        self.assertFalse(self.key("z"))
        self.assertFalse(self.key("LeftArrow", ctrl=True))
        self.key("Escape")
        self.assertEqual(self.events[-1], ("wm", "dismiss", 0))

    def test_private_and_modal_views_do_not_forward_text_or_authorize_actions(self):
        a = self.app
        a.active_tab = 4
        a.selected_ssid = "fixture"
        a.wifi_pass = "sample"
        self.assertFalse(self.key("1"))
        self.key("Return")
        self.key("Escape")
        self.assertEqual((a.selected_ssid, a.wifi_pass), ("", ""))
        a.ask_restart()
        self.key("Return")
        self.key("Escape")
        self.assertFalse(a.confirm_reboot)
        a.active_tab = 1
        a.bili_login_open = True
        self.key("Return")
        self.key("x")
        self.key("w", ctrl=True)
        self.key("Escape")
        self.assertEqual(self.events, [("bili_account_action", "close")])

    def test_music_typing_and_share_link_are_not_window_commands(self):
        a = self.app
        a.active_tab, a.music_open = 3, True
        self.key(" ")
        self.key(" ", repeat=True)
        a.song_typing = True
        self.key("w", ctrl=True)
        self.key(" ")
        self.key("Escape")
        self.assertEqual(self.events, [("music_action", "toggle", 0), ("music_text", " "),
                                      ("music_action", "key", -3)])
        a.music_open, a.active_tab, a.dy_input = False, 8, True
        self.assertFalse(self.key("LeftArrow", ctrl=True))
        self.assertFalse(self.key("v", ctrl=True))
        self.key("Escape")
        self.assertFalse(a.dy_input)
        self.assertEqual(len(self.events), 3)


if __name__ == "__main__":
    unittest.main()
