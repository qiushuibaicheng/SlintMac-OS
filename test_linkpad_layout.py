"""Check the Computer tab across the Slint shell and Python window model."""
import importlib.util
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import patch

from linkpad_bridge import TAB
from test_window_controller import Model, app
from window_controller import Controller
from window_motion import DOCK
from window_preview import summary
from workspace import NAMES, Workspace, LEFT, RIGHT


@unittest.skipUnless(importlib.util.find_spec("PIL"), "Pillow is needed to generate layouts")
class InstalledLayoutTests(unittest.TestCase):
    def test_cache_matches_render_and_invalid_layout_falls_back(self):
        import linkpad_bar as bar
        import linkpad_layout as layout
        root = Path(self.enterContext(TemporaryDirectory()))
        layout.build(root)
        self.assertEqual(len(list(root.glob("*.bar"))), 15)
        self.assertEqual(len(list(root.glob("*.hdr"))), 10)
        h = layout.editor_rows(layout.KEYBOARD_HEIGHT, True)
        for night in (False, True):
            for flags in ((False,False,False), (True,False,False), (True,True,True)):
                original = bar.render_editor(h, *flags, night)
                with patch.object(bar, "render_editor", side_effect=AssertionError("unexpected repaint")):
                    self.assertEqual(layout.load_editor(h, *flags, night, directory=root), original)
        for args in ((192, "pad", "balanced", False, True, False),
                     (192, "direct", "fast", False, False, False),
                     (layout.KEYBOARD_HEIGHT, "direct", "fast", True, True, True),
                     (layout.KEYBOARD_HEIGHT, "direct", "fast", True, True, False, True, True),
                     (layout.KEYBOARD_HEIGHT, "direct", "fast", True, True, False, True)):
            original, keys = bar.render_bar(*args)
            with patch.object(bar, "render_bar", side_effect=AssertionError("unexpected repaint")):
                data, cached = layout.load_layout(*args, directory=root)
            self.assertEqual((data, cached), (original, tuple(keys)))
            file = root / (layout.name(*args) + ".bar")
            file.write_bytes(file.read_bytes()[:-1])
            self.assertEqual(layout.load_layout(*args, directory=root), (original, keys))


def items(file, name):
    source = Path(__file__).with_name(file).read_text("utf8")
    match = re.search(rf"\b{name}\s*:\s*\[(.*?)\]\s*;", source, re.S)
    if not match:
        raise AssertionError(f"Missing {file} {name} list")
    return match.group(1)


class LinkPadLayoutTests(unittest.TestCase):
    def test_dock_and_desktop_pick_the_same_icon(self):
        self.assertEqual(NAMES[TAB], "电脑")
        for file, images, direct in (("shell.slint", "icons", False),
                                     ("extras.slint", "icons", False),
                                     ("mission.slint", "art", True),
                                     ("chrome.slint", "icons", True)):
            with self.subTest(file=file):
                tabs = tuple(range(len(NAMES))) if direct else tuple(
                    map(int, items(file, "tabs").split(",")))
                if file == "shell.slint":
                    self.assertEqual(tabs, DOCK)
                icons = re.findall(r'@image-url\("([^"]+)"\)', items(file, images))
                self.assertEqual(len(tabs), len(icons))
                self.assertEqual(tabs.count(TAB), 1)
                self.assertEqual(icons[tabs.index(TAB)], "assets/remote.png")

    def test_restore_ten_windows_and_split_computer(self):
        w = Workspace()
        for tab in range(len(NAMES)):
            w.show(tab)
        w.pair(TAB, 4)
        restored = Workspace.restore(w.state())
        self.assertEqual(len(restored.order), len(NAMES))
        self.assertEqual(restored.stack(), [4, TAB])
        self.assertEqual((restored.order[TAB].mode, restored.order[4].mode), (LEFT, RIGHT))

    def test_lease_and_device_identity_do_not_appear_in_window_metadata(self):
        ui = app()
        ui.link_name = "private-host"
        ui.link_code = "988776"
        ui.link_status = "private-status"
        path = Path(self.enterContext(TemporaryDirectory())) / "state"
        c = Controller(ui, Obj(ListModel=Model, Image=object), Obj(Pane=Obj, Tile=Obj), TAB, path)
        self.assertEqual((ui.active_tab, ui.running[TAB]), (TAB, 1))
        c.command("min", TAB)
        self.assertEqual(ui.running[TAB], 2)
        c.command("go", TAB)
        self.assertEqual(ui.active_tab, TAB)
        c.save(lambda p, data: Path(p).write_bytes(data))
        state = path.read_text("utf8")
        self.assertEqual(json.loads(state)["windows"][0]["tab"], TAB)
        title, image = summary(ui, TAB)
        self.assertIsNone(image)
        for secret in (ui.link_name, ui.link_code, ui.link_status):
            self.assertNotIn(secret, title + state)
