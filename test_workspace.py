"""Pure window-manager tests. No framebuffer, Slint, files or processes."""
import copy
import json
import unittest

from workspace import COMMANDS, FULL, LEFT, MIN_H, MIN_W, NORMAL, RIGHT, Workspace, search


class TestWindows(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace()

    def test_raise_without_duplicate_or_geometry_reset(self):
        w = self.ws
        self.assertEqual((w.active, w.visible, w.stack()), (-1, [], []))
        w.show(0)
        w.geometry(0, 124, 90, 640, 468)
        w.show(1)
        w.show(5)
        self.assertEqual(w.visible, [0, 1, 5])
        w.show(0)
        self.assertEqual(w.visible, [1, 5, 0])
        self.assertEqual(w.frame(0), (124, 90, 640, 468))
        self.assertEqual(w.active, 0)

    def test_desktop_peek_preserves_order_and_hidden_state(self):
        w = self.ws
        for k in (0, 5, 4):
            w.show(k)
        w.order[5].hidden = True
        w.desktop()
        self.assertTrue(w.peek)
        self.assertEqual((w.active, w.stack()), (-1, []))
        w.desktop()
        self.assertEqual(w.visible, [0, 4])
        w.desktop()
        w.show(5)
        self.assertFalse(w.peek)
        self.assertEqual(w.visible, [0, 4, 5])

    def test_spaces_wrap_and_existing_app_follows_its_space(self):
        w = self.ws
        w.show(1)
        w.switch(-1)
        self.assertEqual((w.space, w.active), (2, -1))
        w.show(8)
        w.switch(4)
        w.show(0)
        w.show(8)
        self.assertEqual((w.space, w.visible), (2, [8]))
        w.move(8, 1)
        self.assertEqual((w.space, w.visible), (1, [0, 8]))
        w.switch(2)
        self.assertEqual(w.visible, [])
        w.switch(3)
        self.assertEqual(w.visible, [1])

    def test_cycle_respects_space_and_can_restore_a_minimized_window(self):
        w = self.ws
        w.cycle()
        self.assertEqual(w.active, -1)
        w.show(3)
        w.switch(1)
        for k in (8, 0, 5):
            w.show(k)
        w.order[0].hidden = True
        w.cycle()
        self.assertEqual(w.active, 0)
        self.assertFalse(w.order[0].hidden)
        w.cycle(reverse=True)
        self.assertEqual(w.active, 8)
        self.assertNotIn(3, w.visible)

    def test_drag_resize_clamp_and_inactive_events(self):
        w = self.ws
        w.show(1)
        original = w.frame(1)
        w.show(2)
        w.geometry(1, 7, 8, 900, 500, snap=LEFT)
        self.assertEqual(w.frame(1), original)
        w.geometry(2, -600, -600, 1, 1)
        self.assertEqual(w.frame(2), (6, 48, MIN_W, MIN_H))
        w.geometry(2, 9999, 9999, 554.6, 444.1)
        self.assertEqual(w.frame(2), (w.width - 555 - 6, w.height - 444 - 112, 555, 444))
        w.geometry(2, -9999, -9999, 9999, 9999)
        self.assertEqual(w.frame(2), (6, 48, w.width - 12, w.height - 164))
        w.desktop()
        state = w.state()
        w.geometry(2, 100, 100, 640, 425)
        self.assertEqual(w.state(), state)

    def test_drag_size_only_changes_geometry_on_drop(self):
        w = self.ws
        w.show(5)
        for mode in (NORMAL, FULL):
            if mode == FULL:
                w.layout(5, mode)
            before = w.state()
            self.assertEqual(w.drag_size(5), (840, 548))
            self.assertEqual(w.state(), before)
        w.geometry(5, 270, 171, *w.drag_size(5))
        self.assertEqual(w.order[5].mode, NORMAL)
        self.assertEqual(w.frame(5), (270, 171, 840, 548))

    def test_drag_from_tiled_or_full_never_enlarges_saved_size(self):
        w = self.ws
        w.show(2)
        w.geometry(2, 80, 90, 600, 431)
        for mode in (LEFT, FULL):
            w.layout(2, mode)
            self.assertEqual(w.drag_size(2), (600, 431))
        w.geometry(2, 100, 100, 531, 616)
        self.assertEqual(w.drag_size(2), (531, 548))
        small = Workspace(960, 600)
        small.show(0)
        width, height = small.drag_size(0)
        self.assertTrue(MIN_W <= width < small.frame(0)[2])
        self.assertTrue(MIN_H <= height < small.frame(0)[3])

    def test_edge_drop_raises_peer_above_intervening_fullscreen(self):
        for side, other in ((LEFT, RIGHT), (RIGHT, LEFT)):
            with self.subTest(side=side):
                w = Workspace()
                w.show(8)
                w.layout(8, other)
                w.show(0)
                w.layout(0, FULL)
                w.show(1)
                for _ in range(2):  # Dropping on the same edge keeps the pair.
                    w.geometry(1, 0, 0, 1, 1, snap=side)
                    self.assertEqual(w.stack(), [8, 1])
                    self.assertEqual(w.order[1].mode, side)
                    self.assertEqual(w.active, 1)

    def test_edge_drop_ignores_hidden_and_other_desktop_peers(self):
        w = self.ws
        w.show(8)
        w.layout(8, RIGHT)
        w.order[8].hidden = True
        w.switch(1)
        w.show(0)
        w.layout(0, RIGHT)
        w.switch(0)
        w.show(1)
        w.geometry(1, 0, 0, 1, 1, snap=LEFT)
        self.assertEqual(w.stack(), [1])
        self.assertTrue(w.order[8].hidden)
        self.assertEqual(w.order[0].space, 1)

    def test_snap_fullscreen_restores_previous_side_then_floating_size(self):
        w = self.ws
        w.show(1)
        normal = w.frame(1)
        w.geometry(1, 0, 0, 1, 1, snap=RIGHT)
        right = w.frame(1)
        self.assertEqual(right, (w.width // 2 + 4, 52, w.width // 2 - 12, w.height - 168))
        w.geometry(1, 0, 0, 1, 1, snap=FULL)
        self.assertEqual(w.frame(1), (0, 44, w.width, w.height - 44))
        w.layout(1, FULL)
        self.assertEqual(w.frame(1), right)
        w.layout(1, RIGHT)
        self.assertEqual(w.order[1].mode, NORMAL)
        self.assertEqual(w.frame(1), normal)

    def test_pair_moves_both_windows_here_and_culls_the_covered_stack(self):
        w = self.ws
        w.show(1)
        w.switch(2)
        w.show(8)
        w.switch(1)
        w.show(5)
        w.pair(1, 8)
        self.assertEqual(w.space, 1)
        self.assertEqual(w.visible, [5, 8, 1])
        self.assertEqual(w.stack(), [8, 1])
        left, right = w.frame(1), w.frame(8)
        self.assertEqual(left[0], 8)
        self.assertEqual(left[1:], right[1:])
        self.assertEqual(left[0] + left[2] + 8, right[0])
        w.layout(5, LEFT)
        self.assertEqual(w.stack(), [8, 5])
        w.layout(8, FULL)
        self.assertEqual(w.stack(), [8])

    def test_partial_overlap_still_draws_both_and_full_cover_skips_back(self):
        w = self.ws
        w.show(0)
        w.geometry(0, 150, 110, 500, 400)
        w.show(5)
        w.geometry(5, 300, 90, 600, 550)
        self.assertEqual(w.stack(), [0, 5])
        w.geometry(5, 100, 90, 600, 550)
        self.assertEqual(w.stack(), [5])
        self.assertEqual(w.visible, [0, 5])

    def test_unknown_commands_are_noops(self):
        w = self.ws
        w.show(4)
        state = w.state()
        w.show(-1)
        w.show(10)
        w.pair(4, 4)
        w.pair(4, 50)
        w.move(4, -1)
        w.move(8, 2)
        w.layout(4, 9)
        w.layout(8, RIGHT)
        w.geometry(4, 90, 90, 560, 410, snap=-1)
        self.assertEqual(w.state(), state)


class TestWorkspaceState(unittest.TestCase):
    def test_roundtrip_preserves_order_spaces_hidden_and_prior_layout(self):
        w = Workspace()
        w.show(0)
        w.order[0].hidden = True
        w.switch(1)
        w.pair(1, 8)
        w.layout(1, FULL)
        w.desktop()
        state = json.loads(json.dumps(w.state()))
        restored = Workspace.restore(state)
        self.assertEqual(restored.state(), state)
        self.assertEqual(restored.active, -1)
        restored.desktop()
        self.assertEqual(restored.stack(), [1])
        restored.layout(1, FULL)
        self.assertEqual(restored.order[1].mode, LEFT)
        self.assertEqual(restored.stack(), [8, 1])
        restored.switch(0)
        self.assertEqual(restored.visible, [])
        self.assertEqual(w.state(), state)

    def test_restore_refits_geometry_inside_current_screen(self):
        w = Workspace()
        w.show(0)
        state = w.state()
        state["windows"][0].update(x=-800, y=12000, w=3000, h=0)
        result = Workspace.restore(state)
        self.assertEqual(result.frame(0), (6, result.height - MIN_H - 112, result.width - 12, MIN_H))
        self.assertEqual(state["windows"][0]["x"], -800)

    def test_corrupt_state_is_rejected_as_a_whole(self):
        w = Workspace()
        w.show(0)
        w.show(1)
        valid = w.state()
        bad_states = [None, [], {}, dict(valid, version=9), dict(valid, space=True),
                      dict(valid, space=3), dict(valid, windows=None), dict(valid, windows=[{}]),
                      dict(valid, windows=valid["windows"] * 5)]
        for key, bad in (("tab", 0), ("tab", 12), ("mode", -1), ("space", 3),
                         ("hidden", 1), ("x", 1.5), ("y", True), ("w", "800"), ("h", None)):
            state = copy.deepcopy(valid)
            state["windows"][1][key] = bad
            bad_states.append(state)
        for state in bad_states:
            with self.subTest(state=state):
                self.assertEqual(Workspace.restore(state).state(), Workspace().state())


class TestCommandSearch(unittest.TestCase):
    def test_chinese_english_aliases_and_shortcuts(self):
        for text, action in (("  BILI  ", ("go", 1)), ("抖音", ("go", 8)), ("LY", ("settings", 1)),
                             ("wifi", ("settings", 0)), ("主题", ("settings", 2)),
                             ("clock", ("go", 2)), ("分屏", ("pair", 1))):
            with self.subTest(text=text):
                self.assertIn(action, [COMMANDS[i][3:] for i in search(text)])

    def test_empty_query_limit_stable_order_and_misses(self):
        self.assertEqual(search("   "), list(range(6)))
        self.assertEqual([COMMANDS[i][1] for i in search("bz")], ["哔哩哔哩", "动态壁纸"])
        self.assertEqual(search("this-command-does-not-exist"), [])

    def test_only_builtin_destinations(self):
        for icon, title, aliases, action, arg in COMMANDS:
            self.assertIn(action, ("go","settings","pair"))
            self.assertIn(icon,range(10))
        self.assertEqual([COMMANDS[i][3:] for i in search("歌单")], [("go",3)])
        self.assertIn("音乐", [COMMANDS[i][1] for i in search("")])
        self.assertEqual(search("键盘"), [])
        self.assertEqual([COMMANDS[i][3:] for i in search("LinkPad")], [("go",9)])
        self.assertEqual(search("browser"), [])
