"""Offline Openbox and touch-overview tests. Never starts GTK, X or an application."""
import unittest
from unittest.mock import Mock, call, patch

if __package__:
    from .test_native_session import load_panel
else:
    from test_native_session import load_panel


panel = load_panel()
layout = panel.layout
Client = layout.Client


class WindowRules(unittest.TestCase):
    def test_choose_an_explicit_partner_and_ignore_minimized_windows(self):
        a, b, c = (Client(i, "editor", False) for i in range(1, 4))
        hidden = Client(4, "files", False, hidden=True)
        clients = [a, b, c, hidden]
        self.assertEqual(layout.split_pair(clients, a.xid, c, "left"), (c, a))
        self.assertEqual(layout.split_pair(clients, c.xid, c, "right"), (b, c))
        self.assertFalse(layout.split_pair(clients, c.xid, hidden, "right"))
        self.assertFalse(layout.split_pair([a, hidden], a.xid, a, "left"))
        self.assertFalse(layout.split_pair(clients, a.xid, b, "invalid"))

    def test_nested_transients_take_priority_and_block_layout(self):
        parent = Client(1, "editor", False, 50)
        save = Client(2, "editor", True, 50, parent=1)
        replace = Client(3, "editor", True, 50, parent=2)
        other = Client(4, "files", False, 60)
        clients = [parent, save, replace, other]
        self.assertEqual(layout.focus_target(clients, parent), replace)
        self.assertEqual(layout.focus_target(clients, other), other)
        self.assertFalse(layout.split_pair(clients, parent.xid, other, "left"))
        self.assertIsNone(layout.current(clients, Client(1, "editor", False, 99)))

    def test_logical_docks_are_intersected_with_physical_workarea(self):
        self.assertEqual(layout.halves(2048, 1536, 96, 640, (0, 96, 2048, 1440)),
                         ((0, 96, 1024, 800), (1024, 96, 1024, 800)))
        self.assertEqual(layout.halves(2048, 1536, 96, 0, (3, 110, 2039, 1380)),
                         ((3, 110, 1019, 1380), (1022, 110, 1020, 1380)))
        self.assertEqual(layout.halves(1365, 768, 46, 0, ())[1], (682, 46, 683, 722))
        self.assertFalse(layout.halves(640, 360, 50, 320, ()))
        self.assertIsNone(layout.client_rect((0, 0, 700, 500), (4, 4, 28, 2), (700, 200)))

    def test_titles_are_bounded_plain_text(self):
        self.assertEqual(layout.label("  草稿\n\t甲\u202e".encode(), "文件"), "草稿 甲")
        self.assertEqual(layout.label(b"\0", "应用窗口"), "应用窗口")
        self.assertLessEqual(len(layout.label("x" * 2048, "")), 120)
        wm = panel.Windows.__new__(panel.Windows)
        wm.atom = lambda name: name
        wm.x = Mock()
        resource = wm.x.create_resource_object.return_value
        resource.get_property.side_effect = [None, Mock(format=8, value=b"<b>draft</b>")]
        self.assertEqual(wm.title(Client(1, "browser", False)), "<b>draft</b>")
        self.assertTrue(all(c.args[2:] == (0, 128) for c in resource.get_property.call_args_list))


class OpenboxMessages(unittest.TestCase):
    def setUp(self):
        self.wm = panel.Windows.__new__(panel.Windows)
        self.wm.x, self.wm.root, self.wm.message = Mock(), Mock(), Mock()
        self.wm.root.get_geometry.return_value = Mock(width=2048, height=1536)
        self.wm.x.create_resource_object.side_effect = lambda _kind, xid: xid
        self.wm.atom = lambda name: name
        self.props = {
            (self.wm.root, "_NET_CURRENT_DESKTOP"): [0],
            (self.wm.root, "_NET_WORKAREA"): [0, 96, 2048, 1440],
            (1, "_NET_FRAME_EXTENTS"): [4, 4, 28, 2],
        }
        self.wm.prop = lambda window, name: self.props.get((window, name), ())
        self.pair = Client(1, "files", False), Client(2, "editor", False)
        self.enterContext(patch.object(panel.X, "StaticGravity", 10))

    def test_position_accounts_for_openbox_frames_and_keyboard(self):
        self.assertTrue(self.wm.arrange(self.pair, 96, 640))
        self.assertEqual(self.wm.message.call_args_list, [
            call(1, "_NET_MOVERESIZE_WINDOW", 0x2F0A, 4, 124, 1016, 770),
            call(2, "_NET_MOVERESIZE_WINDOW", 0x2F0A, 1024, 96, 1024, 800),
        ])

    def test_fixed_or_too_large_second_client_does_not_move_the_first(self):
        self.props[2, "_NET_WM_ALLOWED_ACTIONS"] = ["_NET_WM_ACTION_CLOSE"]
        self.assertFalse(self.wm.arrange(self.pair, 96, 0))
        self.props[2, "_NET_WM_ALLOWED_ACTIONS"] = ["_NET_WM_ACTION_RESIZE"]
        self.props[2, "WM_NORMAL_HINTS"] = [16, 0, 0, 0, 0, 1280, 200]
        self.assertFalse(self.wm.arrange(self.pair, 96, 0))
        self.wm.message.assert_not_called()

    def test_minimize_restore_and_normal_close_are_distinct_messages(self):
        self.wm.minimize(3)
        self.wm.activate(3)
        self.wm.close(3)
        self.assertEqual(self.wm.message.call_args_list, [
            call(3, "WM_CHANGE_STATE", 3),
            call(3, "_NET_ACTIVE_WINDOW", 2, panel.X.CurrentTime),
            call(3, "_NET_CLOSE_WINDOW", panel.X.CurrentTime, 2),
        ])


class TouchOverview(unittest.TestCase):
    def setUp(self):
        panel.GLib.reset_mock()
        panel.Gtk.reset_mock()
        bar = self.bar = panel.NativePanel.__new__(panel.NativePanel)
        self.left, self.right = Client(41, "editor", False, 501), Client(42, "files", False, 502)
        bar.windows, bar.wm, bar.topbar, bar.notice, bar.cycle_btn = (Mock() for _ in range(5))
        bar.topbar.get_scale_factor.return_value = 2
        bar.wm.poll.return_value = None
        bar.windows.title.side_effect = lambda w: f"草稿 {w.xid}"
        bar.clients, bar.active = [self.left, self.right], 42
        bar.windows.snapshot.return_value = (bar.clients, bar.active)
        bar.sw, bar.sh, bar.bar_height = 1024, 768, 48
        bar.closing = bar.confirming = bar.kb_visible = False
        bar.children, bar.launches, bar.starting, bar.buttons = [], {}, {}, {}
        bar.wanted = bar.empty_since = None
        bar.seen_window = True

    def test_titles_only_loaded_on_demand_and_sheet_stays_above_keyboard(self):
        bar = self.bar
        bar.keyboard_height = 320
        self.assertTrue(bar._tick())
        bar.windows.title.assert_not_called()
        bar.toggle_overview(None)
        self.assertIsNotNone(bar.overview)
        self.assertEqual(bar.windows.title.call_count, 2)
        self.assertLessEqual(bar.overview.set_size_request.call_args.args[1], 768 - 48 - 320)
        bar._tick()
        self.assertEqual(bar.windows.title.call_count, 2)
        bar.close_current(None)
        self.assertIsNone(bar.overview)
        bar.windows.close.assert_not_called()

    def test_split_is_deferred_and_keyboard_updates_are_coalesced(self):
        bar = self.bar
        bar._window_action(None, self.left, "left")
        bar.windows.arrange.assert_not_called()
        self.assertEqual(bar.windows.maximize.call_args_list, [call(41, False), call(42, False)])
        initial = bar.layout_revision
        keyboard = Mock()
        keyboard.get_allocated_height.return_value = 320
        bar._reserve_keyboard(keyboard)
        bar._place_split(initial, 0)
        bar.windows.arrange.assert_not_called()
        bar._place_split(bar.layout_revision, 0)
        bar.windows.arrange.assert_called_once_with((self.left, self.right), 96, 640)
        bar._free_keyboard(keyboard)
        bar._place_split(bar.layout_revision, 0)
        bar.windows.arrange.assert_called_with((self.left, self.right), 96, 0)
        bar._window_action(None, self.right, "max")
        self.assertFalse(bar.split)
        bar.windows.maximize.assert_called_with(42)
        bar.windows.activate.assert_called_with(42)

    def test_rejected_layout_restores_both_windows(self):
        bar = self.bar
        bar._window_action(None, self.left, "right")
        bar.windows.arrange.return_value = False
        bar.windows.maximize.reset_mock()
        bar._place_split(bar.layout_revision, 0)
        self.assertFalse(bar.split)
        self.assertEqual(bar.windows.maximize.call_args_list, [call(42), call(41)])
        bar.windows.close.assert_not_called()

    def test_all_minimized_clients_survive_and_can_be_restored(self):
        bar = self.bar
        bar._window_action(None, self.left, "min")
        bar.windows.minimize.assert_called_once_with(41)
        self.left.hidden = self.right.hidden = True
        bar.windows.snapshot.return_value = (bar.clients, None)
        self.assertTrue(bar._tick())
        panel.Gtk.main_quit.assert_not_called()
        bar._window_action(None, self.left, "focus")
        bar.windows.activate.assert_called_once_with(41)
        bar.close_current(None)
        bar.windows.close.assert_not_called()

    def test_new_dialog_redirects_focus_and_protects_owner_from_close(self):
        bar = self.bar
        child = Client(43, "files", True, 502, parent=42)
        bar.windows.snapshot.return_value = ([self.left, self.right, child], 42)
        bar._window_action(None, self.right, "left")
        bar._window_action(None, self.right, "min")
        bar.windows.maximize.assert_not_called()
        bar.windows.minimize.assert_not_called()
        bar._window_action(None, self.right, "focus")
        bar.windows.activate.assert_called_once_with(43)
        bar.close_current(None)
        bar.windows.close.assert_not_called()

    def test_no_close_when_focus_changed_or_xid_was_reused(self):
        bar = self.bar
        bar.windows.snapshot.return_value = (bar.clients, 41)
        bar.close_current(None)
        bar.windows.snapshot.return_value = ([self.left, Client(42, "editor", False, 900)], 42)
        bar.close_current(None)
        bar._window_action(None, self.right, "max")
        bar.windows.maximize.assert_not_called()
        bar.windows.close.assert_not_called()
        bar.windows.snapshot.return_value = (bar.clients, 42)
        bar.close_current(None)
        bar.windows.close.assert_called_once_with(42)


if __name__ == "__main__":
    unittest.main()
