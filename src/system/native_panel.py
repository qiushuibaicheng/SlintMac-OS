#!/usr/bin/python3
"""Non-root, touch-friendly controls for the temporary Openbox desktop."""
import os
import signal
import subprocess
import sys
import time

import native_session as native
try:
    import native_windows as layout
except ModuleNotFoundError:  # Offline tests imported from the workspace root.
    from slint_os import native_windows as layout

Client = layout.Client


def prepare_display():
    native.prepare_profile()
    os.chdir(native.HOME / "Documents")
    # Avoid reprogramming HDMI if Xorg already chose the native timing.
    try:
        current = subprocess.check_output(["xrandr", "--current"], text=True, timeout=3)
        if "current 2048 x 1536" not in current:
            subprocess.run(["xrandr", "-s", "2048x1536"], check=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        os.environ["GDK_SCALE"] = os.environ["QT_SCALE_FACTOR"] = "1"
    subprocess.run(["xset", "s", "off", "-dpms", "s", "noblank"],
                   stderr=subprocess.DEVNULL, check=False)


if __name__ == "__main__":
    prepare_display()

from Xlib import X, Xatom, display, error, protocol
from exit_overlay import Gtk, Gdk, GLib, TouchKeyboard, xdo
from gi.repository import GdkPixbuf, Pango
import gi
gi.require_version("GdkX11", "3.0")
from gi.repository import GdkX11


NAMES = {"browser": "浏览器", "files": "文件", "editor": "文本",
         "photos": "照片", "music": "音乐", "video": "视频"}
FOLDERS = {"files": "Downloads", "editor": "Documents", "photos": "Pictures",
           "music": "Music", "video": "Videos", "browser": "Downloads"}
# A cold Celluloid or Chromium launch can take much longer than a GTK editor.
STARTUP_SECONDS = {"video": 60, "browser": 45}
ICONS = {"browser": "browser", "files": "files", "editor": "editor",
         "photos": "photos", "music": "music", "video": "movie"}
CSS = b"""
window.native {
    background-color: #182236;
    border-bottom: 1px solid #35425a;
}
.native button {
    min-height: 32px;
    min-width: 42px;
    background: #24324b;
    color: #dbe4f5;
    border: 0;
    border-radius: 9px;
    padding: 0 10px;
    font-size: 14px;
    font-weight: 600;
    text-shadow: none;
    box-shadow: none;
}
.native button.running { background: #354865; color: white; }
.native button.current, .native button.btn-kb-on { background: #2571dd; color: white; }
.native button.busy { background: #575378; color: white; }
.native button.home { background: #dceaff; color: #163766; }
.native button.force { background: #be3f4f; color: white; }
.native button:active { background: #6289d4; color: white; }
.native label.notice {
    color: #b3c7e3;
    font-size: 12px;
}
window.overview { background: #182236; border: 1px solid #455574; }
.overview label.heading { color: white; font-size: 20px; font-weight: 700; }
.overview label.guide { color: #bbcae3; font-size: 14px; }
.overview button { min-height: 44px; min-width: 48px; }
.overview button:disabled { background: #202c42; color: #8794a8; }
.overview button.window-row { min-height: 58px; padding: 5px 14px; }
.overview button.window-row label { color: white; font-size: 15px; font-weight: 600; }
.overview button.window-row label.detail { color: #afc4df; font-size: 13px; font-weight: 400; }
.overview button.current label.detail { color: #e2edff; }
.native-keys button.cand, .native-keys button.cand0 {
    padding: 2px 4px;
    min-width: 0;
}
"""


class Windows:
    """Use EWMH rather than starting xdotool processes on every polling tick."""
    def __init__(self):
        self.x = display.Display()
        self.root = self.x.screen().root
        self.atoms = {}

    def atom(self, name):
        if name not in self.atoms:
            self.atoms[name] = self.x.intern_atom(name)
        return self.atoms[name]

    def prop(self, window, name):
        prop = window.get_full_property(self.atom(name), X.AnyPropertyType)
        return prop.value if prop is not None else ()

    def message(self, xid, name, *args):
        event = protocol.event.ClientMessage(
            window=xid, client_type=self.atom(name),
            data=(32, [*args, *([0] * (5 - len(args)))]))
        self.root.send_event(event, event_mask=X.SubstructureNotifyMask | X.SubstructureRedirectMask)
        self.x.flush()

    def activate(self, xid):
        self.message(xid, "_NET_ACTIVE_WINDOW", 2, X.CurrentTime)

    def close(self, xid):
        # Openbox forwards WM_DELETE_WINDOW, preserving the application's
        # ordinary Save / Discard / Cancel flow.
        self.message(xid, "_NET_CLOSE_WINDOW", X.CurrentTime, 2)

    def title(self, client):
        # Only called when opening the overview. Restrict the property read
        # to 512 bytes even when a document or page supplies a huge title.
        fallback = NAMES.get(client.app, "对话框" if client.dialog else "应用窗口")
        window = self.x.create_resource_object("window", client.xid)
        try:
            for key in ("_NET_WM_VISIBLE_NAME", "_NET_WM_NAME", "WM_NAME"):
                prop = window.get_property(self.atom(key), X.AnyPropertyType, 0, 128)
                if prop is not None and prop.format == 8 and prop.value:
                    return layout.label(prop.value, fallback)
        except (error.BadWindow, error.BadDrawable):
            pass
        return fallback

    def maximize(self, xid, enabled=True):
        self.message(xid, "_NET_WM_STATE", int(enabled),
                     self.atom("_NET_WM_STATE_MAXIMIZED_HORZ"),
                     self.atom("_NET_WM_STATE_MAXIMIZED_VERT"), 2)

    def minimize(self, xid):
        # ICCCM IconicState. Openbox restores the client on _NET_ACTIVE_WINDOW.
        self.message(xid, "WM_CHANGE_STATE", 3)

    def arrange(self, pair, top, bottom):
        screen = self.root.get_geometry()
        desktops = self.prop(self.root, "_NET_CURRENT_DESKTOP")
        start = 4 * (int(desktops[0]) if len(desktops) else 0)
        work = self.prop(self.root, "_NET_WORKAREA")[start:start + 4]
        frames = layout.halves(screen.width, screen.height, top, bottom, work)
        if not frames:
            return False
        commands = []
        for client, frame in zip(pair, frames):
            window = self.x.create_resource_object("window", client.xid)
            extents = self.prop(window, "_NET_FRAME_EXTENTS")
            allowed = self.prop(window, "_NET_WM_ALLOWED_ACTIONS")
            if len(allowed) and self.atom("_NET_WM_ACTION_RESIZE") not in allowed:
                return False
            hints = self.prop(window, "WM_NORMAL_HINTS")
            minimum = hints[5:7] if len(hints) >= 7 and hints[0] & 16 else (1, 1)  # PMinSize
            rect = layout.client_rect(frame, extents, minimum)
            if not rect:
                return False
            commands.append((client.xid, rect))
        # Source 2 (pager), XYWH all specified, StaticGravity client coordinates.
        for xid, rect in commands:
            self.message(xid, "_NET_MOVERESIZE_WINDOW", (2 << 12) | (15 << 8) | X.StaticGravity, *rect)
        return True

    def reserve(self, widget, at_top):
        window = widget.get_window()
        if not window:
            return
        widget.get_display().sync()
        xid = GdkX11.X11Window.get_xid(window)
        target = self.x.create_resource_object("window", xid)
        height = widget.get_allocated_height() * widget.get_scale_factor()
        top, bottom = (height, 0) if at_top else (0, height)
        target.change_property(self.atom("_NET_WM_STRUT"), Xatom.CARDINAL, 32,
                               [0, 0, top, bottom])
        self.x.flush()

    def snapshot(self, previous):
        active = self.prop(self.root, "_NET_ACTIVE_WINDOW")
        clients = []
        normal = self.atom("_NET_WM_WINDOW_TYPE_NORMAL")
        dialog = self.atom("_NET_WM_WINDOW_TYPE_DIALOG")
        fullscreen = self.atom("_NET_WM_STATE_FULLSCREEN")
        hidden = self.atom("_NET_WM_STATE_HIDDEN")
        modal = self.atom("_NET_WM_STATE_MODAL")
        maximized = (self.atom("_NET_WM_STATE_MAXIMIZED_HORZ"), self.atom("_NET_WM_STATE_MAXIMIZED_VERT"))
        for xid in self.prop(self.root, "_NET_CLIENT_LIST_STACKING"):
            window = self.x.create_resource_object("window", xid)
            try:
                types = self.prop(window, "_NET_WM_WINDOW_TYPE")
                if types and normal not in types and dialog not in types:
                    continue
                pids = self.prop(window, "_NET_WM_PID")
                if os.getpid() in pids:
                    continue
                parent = self.prop(window, "WM_TRANSIENT_FOR")
                state = self.prop(window, "_NET_WM_STATE")
                child = dialog in types or modal in state or len(parent) > 0
                app = native.identify_app(window.get_wm_class())
                clients.append(Client(xid, app, child, pids[0] if len(pids) else 0,
                                      hidden in state, parent[0] if len(parent) else 0,
                                      any(atom in state for atom in maximized)))
                # A browser F11 or a double tap in a player must not cover the
                # only exit button. Maximize ordinary windows within the struts.
                if fullscreen in state:
                    self.message(xid, "_NET_WM_STATE", 0, fullscreen, 0, 2)
                if xid not in previous and not child and hidden not in state:
                    self.maximize(xid)
            except (error.BadWindow, error.BadDrawable):
                continue  # A window disappeared during enumeration.
        return clients, active[0] if len(active) else None


class NativePanel(TouchKeyboard):
    overview = None
    split = ()
    layout_revision = 0
    arranging = False
    keyboard_height = 0
    hint = ("", 0)

    def __init__(self, first_app, first_path):
        self.windows = Windows()
        self.available = native.available_apps()
        self.clients, self.children = [], []
        self.active = None
        self.launches = {}
        self.starting = {}
        self.wanted = None
        self.last_tap = (None, 0)
        self.poll_errors = 0
        self.empty_since = None
        self.seen_window = False
        self.closing = False
        self.confirming = False
        self.buttons = {}
        self.first = (first_app, first_path)
        self.wm_deadline = time.monotonic() + 5
        self.bar_height = 0
        super().__init__()
        self._build_topbar()
        self._build_keyboard()
        style = Gtk.CssProvider()
        style.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        self.topbar.connect("size-allocate", self._reserve_top)
        self.kb_win.connect("map", self._reserve_keyboard)
        self.kb_win.connect("size-allocate", self._reserve_keyboard)
        self.kb_win.connect("unmap", self._free_keyboard)
        self._arrange_keyboard()
        self.wm = subprocess.Popen(["openbox"])
        GLib.timeout_add(65, self._ready)

    def _arrange_keyboard(self):
        # At scale 2 the 2048 panel offers 1024 logical pixels. Give all six
        # candidates a separate row instead of squeezing out the shortcut keys.
        self.kb_win.get_style_context().add_class("native-keys")
        rows = self.kb_win.get_child()
        shortcuts = rows.get_children()[0]
        self.candidate_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        self.candidate_row.set_homogeneous(True)
        self.candidate_row.set_no_show_all(True)
        rows.pack_start(self.candidate_row, True, True, 0)
        rows.reorder_child(self.candidate_row, 1)
        for button in self.cand_btns:
            shortcuts.remove(button)
            self.candidate_row.pack_start(button, True, True, 0)
            label = button.get_child()
            label.set_ellipsize(Pango.EllipsizeMode.END)
            label.set_max_width_chars(9)
        self.py_label.set_max_width_chars(18)
        self.py_label.set_ellipsize(Pango.EllipsizeMode.START)
        # Keep common editor actions available without a physical Ctrl key.
        for name, key in (("粘贴", "ctrl+v"), ("保存", "ctrl+s")):
            btn = Gtk.Button(label=name)
            btn.get_style_context().add_class("key-fn")
            btn.connect("clicked", lambda _, k=key: xdo(["key", "--clearmodifiers", k]))
            shortcuts.pack_start(btn, False, False, 0)
            shortcuts.reorder_child(btn, len(shortcuts.get_children()) - 2)

    def _refresh_cands(self):
        super()._refresh_cands()
        self.candidate_row.set_visible(any(button.get_visible() for button in self.cand_btns))
        if not self.zh_mode:
            self.py_label.set_text("英文输入")

    def _reserve_top(self, widget, _allocation):
        if widget.get_realized() and self.bar_height != widget.get_allocated_height():
            self.bar_height = widget.get_allocated_height()
            self.windows.reserve(widget, True)
            self._schedule_layout()

    def _reserve_keyboard(self, widget, *_args):
        if not widget.get_mapped() or self.keyboard_height == widget.get_allocated_height():
            return
        self._dismiss_overview()
        self.keyboard_height = widget.get_allocated_height()
        widget.move(0, max(self.bar_height, self.sh - self.keyboard_height))
        self.windows.reserve(widget, False)
        self._schedule_layout()

    def _free_keyboard(self, _widget):
        self._dismiss_overview()
        self.keyboard_height = 0
        self._schedule_layout()

    def _build_topbar(self):
        win = Gtk.Window()
        win.set_title("SlintMac Native Controls")
        win.set_type_hint(Gdk.WindowTypeHint.DOCK)
        win.set_decorated(False)
        win.set_accept_focus(False)
        win.set_keep_above(True)
        win.set_skip_taskbar_hint(True)
        win.set_skip_pager_hint(True)
        win.set_size_request(self.sw, 48)
        win.move(0, 0)
        win.get_style_context().add_class("native")
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row.set_margin_start(10)
        row.set_margin_end(10)
        row.set_margin_top(6)
        row.set_margin_bottom(6)

        def button(text, callback, style=None):
            item = Gtk.Button(label=text)
            item.set_can_focus(False)
            if style:
                item.get_style_context().add_class(style)
            item.connect("clicked", callback)
            row.pack_start(item, False, False, 0)
            return item

        for app in self.available:
            self.buttons[app] = button(NAMES[app], lambda _, a=app: self.open_or_focus(a))
        self.notice = Gtk.Label(label="正在启动")
        self.notice.set_ellipsize(Pango.EllipsizeMode.END)
        self.notice.get_style_context().add_class("notice")
        row.pack_start(self.notice, True, True, 2)
        self.cycle_btn = button("窗口总览", self.toggle_overview)
        self.kb_btn = button("⌨ 触控键盘", self.toggle_kb, "btn-kb")
        self.close_btn = button("关闭窗口", self.close_current)
        self.home_btn = button("回到桌面", self.on_exit, "home")
        win.add(row)
        win.show_all()
        self.topbar = win

    def _ready(self):
        if self.closing or self.wm.poll() is not None or time.monotonic() >= self.wm_deadline:
            Gtk.main_quit()
            return False
        try:
            if not len(self.windows.prop(self.windows.root, "_NET_SUPPORTING_WM_CHECK")):
                return True
            self.windows.reserve(self.topbar, True)
            self.open_or_focus(*self.first)
            GLib.timeout_add(300, self.poll)
        except Exception:
            Gtk.main_quit()
            raise
        return False

    def _set_closing(self, value):
        self.closing = value
        self.home_btn.set_label("强制退出" if value else "回到桌面")
        self.close_btn.set_label("继续使用" if value else "关闭窗口")
        css = self.home_btn.get_style_context()
        if value:
            css.add_class("force")
        else:
            css.remove_class("force")

    def open_or_focus(self, app_id, path=None):
        self._dismiss_overview()
        now = time.monotonic()
        previous, when = self.last_tap
        if previous == app_id and now - when < 0.32:
            return
        self.last_tap = (app_id, now)
        self.wanted = app_id
        self._set_closing(False)
        matches = [win for win in self.clients if win.app == app_id]
        if matches:
            target = matches[-1]
            if target.xid == self.active and len(matches) > 1 and not target.dialog:
                target = matches[0]
            self.windows.activate(layout.focus_target(self.clients, target).xid)
            return
        if app_id in self.launches or app_id in self.starting:
            return
        try:
            command = native.app_command(app_id, path)
            proc = subprocess.Popen(command, cwd=native.HOME / FOLDERS[app_id])
            self.children.append(proc)
            self.starting[app_id] = proc
            self.launches[app_id] = now + STARTUP_SECONDS.get(app_id, 30)
            self.notice.set_text(f"正在打开{NAMES[app_id]}")
        except (ValueError, OSError):
            self.notice.set_text("无法打开应用")

    def _hint(self, text):
        self.hint = (text, time.monotonic() + 2.5)
        self.notice.set_text(text)

    def _dismiss_overview(self):
        if self.overview is not None:
            overlay, self.overview = self.overview, None
            overlay.destroy()
            self.cycle_btn.get_style_context().remove_class("current")

    def _snapshot(self):
        previous = {w.xid: w for w in self.clients}
        clients, active = self.windows.snapshot(set(previous))
        for win in clients:
            old = previous.get(win.xid)
            if old and not win.app and old.pid == win.pid:
                win.app = old.app
        return clients, active

    def toggle_overview(self, _btn):
        if self.overview is not None:
            self._dismiss_overview()
            return
        try:
            self.clients, self.active = self._snapshot()
            if not self.clients:
                self._hint("尚无可切换的窗口")
                return
            self._build_overview()
        except Exception:
            self._dismiss_overview()
            self._hint("窗口列表已变化，请再试一次")

    def _build_overview(self):
        # A non-focusing popup avoids becoming the active client or starting
        # another WM session. It holds neither a screenshot nor a live preview.
        win = Gtk.Window(type=Gtk.WindowType.POPUP)
        self.overview = win
        win.set_accept_focus(False)
        win.set_decorated(False)
        win.set_keep_above(True)
        win.set_skip_taskbar_hint(True)
        win.set_skip_pager_hint(True)
        for cls in ("native", "overview"):
            win.get_style_context().add_class(cls)
        width = min(self.sw - 30, 944)
        space = self.sh - self.bar_height - self.keyboard_height - 22
        height = min(space, 90 + 76 * len(self.clients))
        win.set_size_request(width, height)
        win.move((self.sw - width) // 2, self.bar_height + 10)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body.set_border_width(14)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        heading = Gtk.Label(label="窗口总览")
        heading.get_style_context().add_class("heading")
        header.pack_start(heading, False, False, 0)
        blocked = self.closing or layout.dialog_open(self.clients)
        can_split = not blocked and sum(not w.hidden and not w.dialog for w in self.clients) >= 2
        guide = ("请先处理对话框，再调整窗口" if blocked else
                 "轻点标题切换，选择左侧或右侧与当前或上一个窗口并排" if can_split else
                 "轻点标题切换或恢复，打开两个窗口后可以左右并排")
        detail = Gtk.Label(label=guide)
        detail.set_ellipsize(Pango.EllipsizeMode.END)
        detail.get_style_context().add_class("guide")
        header.pack_start(detail, True, True, 0)
        done = Gtk.Button(label="收起")
        done.set_can_focus(False)
        done.connect("clicked", self.toggle_overview)
        header.pack_end(done, False, False, 0)
        body.pack_start(header, False, False, 0)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_kinetic_scrolling(True)
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        icons = {}
        positions = {w.xid: side for w, side in zip(self.split, ("左侧", "右侧"))}
        for client in sorted(reversed(self.clients), key=lambda w: (w.xid != self.active, w.hidden)):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            select = Gtk.Button()
            select.set_can_focus(False)
            select.connect("clicked", self._window_action, client, "focus")
            select.get_style_context().add_class("window-row")
            if client.xid == self.active:
                select.get_style_context().add_class("current")
            info = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            icon = ICONS.get(client.app, "apps")
            if icon not in icons:
                try:
                    icons[icon] = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                        str(native.ROOT / "assets" / (icon + ".png")), 42, 42, True)
                except GLib.Error:
                    icons[icon] = None
            if icons[icon]:
                info.pack_start(Gtk.Image.new_from_pixbuf(icons[icon]), False, False, 0)
            labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            name = Gtk.Label(label=self.windows.title(client), xalign=0)
            name.set_ellipsize(Pango.EllipsizeMode.END)
            labels.pack_start(name, True, True, 0)
            tags = [NAMES.get(client.app, "应用")]
            if client.dialog:
                tags.append("对话框")
            if client.hidden:
                tags.append("已最小化")
            elif client.xid in positions:
                tags.append(positions[client.xid])
            if client.xid == self.active:
                tags.append("当前窗口")
            sub = Gtk.Label(label="  ·  ".join(tags), xalign=0)
            sub.get_style_context().add_class("detail")
            labels.pack_start(sub, True, True, 0)
            info.pack_start(labels, True, True, 0)
            select.add(info)
            row.pack_start(select, True, True, 0)
            if not blocked and not client.dialog and not client.hidden:
                for text, action in (("左侧", "left"), ("右侧", "right"),
                                     ("最大化", "max"), ("最小化", "min")):
                    button = Gtk.Button(label=text)
                    button.set_can_focus(False)
                    button.set_sensitive(can_split or action in ("max", "min"))
                    button.connect("clicked", self._window_action, client, action)
                    row.pack_start(button, False, False, 0)
            rows.pack_start(row, False, False, 0)
        scroll.add(rows)
        body.pack_start(scroll, True, True, 0)
        win.add(body)
        win.show_all()
        self.cycle_btn.get_style_context().add_class("current")

    def _window_action(self, _button, selected, action):
        self._dismiss_overview()
        try:
            clients, active = self._snapshot()
            target = layout.current(clients, selected)
            if not target:
                self._hint("该窗口已关闭")
                return
            if action == "focus":
                self.windows.activate(layout.focus_target(clients, target).xid)
                return
            if self.closing or layout.dialog_open(clients) or target.dialog or target.hidden:
                self._hint("请先处理对话框或恢复窗口")
                return
            if action in ("left", "right"):
                pair = layout.split_pair(clients, active, target, action)
                if not pair:
                    self._hint("请先打开两个窗口")
                    return
                self._end_split(clients, keep=pair)
                self.split = pair
                for client in pair:
                    self.windows.activate(client.xid)
                    self.windows.maximize(client.xid, False)
                self.windows.activate(target.xid)
                self._schedule_layout()
            elif action in ("max", "min"):
                if any(w.xid == target.xid for w in self.split):
                    self._end_split(clients, keep=(target,))
                if action == "min":
                    self.windows.minimize(target.xid)
                else:
                    self.windows.maximize(target.xid)
                    self.windows.activate(target.xid)
        except Exception:
            self._hint("无法调整该窗口")

    def _end_split(self, clients, keep=()):
        previous, self.split = self.split, ()
        self.layout_revision += 1
        self.arranging = False
        for ref in previous:
            win = layout.current(clients, ref)
            if win and win not in keep and not win.hidden and not win.maximized:
                self.windows.maximize(win.xid)

    def _schedule_layout(self):
        if self.split and not self.closing:
            # Openbox applies state changes and recalculates its struts
            # asynchronously. Coalesce keyboard sizing and visibility signals.
            self.layout_revision += 1
            self.arranging = True
            GLib.timeout_add(90, self._place_split, self.layout_revision, 0)

    def _place_split(self, revision, attempt):
        if revision != self.layout_revision or not self.split or self.closing:
            return False
        self.arranging = False
        try:
            clients, _active = self._snapshot()
            pair = tuple(layout.current(clients, w) for w in self.split)
            if layout.dialog_open(clients):
                self._end_split(clients, keep=clients)
                return False
            if any(not w or w.hidden for w in pair):
                self._end_split(clients)
                return False
            if any(w.maximized for w in pair):
                if attempt < 2:
                    self.arranging = True
                    GLib.timeout_add(90, self._place_split, revision, attempt + 1)
                    return False
            else:
                scale = self.topbar.get_scale_factor()
                if self.windows.arrange(pair, self.bar_height * scale, self.keyboard_height * scale):
                    return False
            self._end_split(clients)
            self._hint("窗口无法缩到半屏，已恢复最大化")
        except Exception:
            self._end_split(self.clients)
            self._hint("窗口已变化，请重新分屏")
        return False

    def close_current(self, _btn):
        if self.closing:
            self._set_closing(False)
            return
        if self.overview is not None:
            self._dismiss_overview()
            return
        # Never close the last item in the old stacking list when the active
        # client has disappeared or another application's dialog took focus.
        selected = next((w for w in self.clients if w.xid == self.active), None)
        if not selected:
            return
        try:
            clients, active = self._snapshot()
            target = layout.current(clients, selected)
            if not target or active != target.xid or target.hidden:
                self._hint("请先选择要关闭的窗口")
            elif target.dialog or layout.focus_target(clients, target) != target:
                self.windows.activate(layout.focus_target(clients, target).xid)
                self._hint("请先处理对话框")
            else:
                self.windows.close(target.xid)
        except Exception:
            self._hint("无法确认当前窗口，请重试")

    def on_exit(self, _btn):
        self._dismiss_overview()
        if self.closing:
            self.confirm_force()
            return
        if self.kb_visible:
            self.toggle_kb()
        if self.split:
            self._end_split(self.clients, keep=self.clients)
        self._set_closing(True)
        self.launches.clear()
        for win in self.clients:
            if not win.dialog and layout.focus_target(self.clients, win) == win:
                self.windows.close(win.xid)
        dialog = next((w for w in reversed(self.clients) if w.dialog), None)
        if dialog:
            self.windows.activate(dialog.xid)

    def confirm_force(self):
        if self.confirming:
            return
        self.confirming = True
        dialog = Gtk.MessageDialog(
            transient_for=self.topbar, modal=True, message_type=Gtk.MessageType.WARNING,
            text="强制退出所有应用？")
        dialog.format_secondary_text("未保存的内容将丢失。可以取消，先回到应用保存文件。")
        dialog.add_button("取消", Gtk.ResponseType.CANCEL)
        dialog.add_button("强制退出", Gtk.ResponseType.ACCEPT)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        dialog.set_keep_above(True)
        answer = dialog.run()
        dialog.destroy()
        self.confirming = False
        if answer == Gtk.ResponseType.ACCEPT:
            Gtk.main_quit()

    def poll(self):
        try:
            keep_polling = self._tick()
            self.poll_errors = 0
            return keep_polling
        except Exception as exc:
            # Keep the last good snapshot and the user's unsaved documents.
            # Never let a transient X query error disable the GLib timer.
            self.poll_errors += 1
            if self.poll_errors in (1, 5):
                print(f"X11 query retry: {type(exc).__name__}", flush=True)
            if self.poll_errors == 5:
                self.notice.set_text("正在恢复窗口列表")
            return True

    def _check_launches(self, now, clients):
        for win in clients:
            if not win.app and win.pid:
                win.app = next((app for app, proc in self.starting.items()
                                if proc.pid == win.pid), None)
        running = {w.app for w in clients}
        just_opened = self.launches.keys() & running
        if just_opened and self.wanted and self.wanted not in just_opened and not self.closing:
            # A slow earlier launch must not reclaim focus from a later tap.
            target = next((w for w in reversed(clients) if w.app == self.wanted), None)
            if target and any(w.xid == self.active and w.app in just_opened for w in clients):
                self.windows.activate(target.xid)
        for app, proc in list(self.starting.items()):
            if app in running or proc.poll() is not None:
                self.starting.pop(app)
                # A D-Bus activation can leave the child before a window maps.
                if proc.returncode and app in self.launches:
                    self.launches[app] = min(self.launches[app], now + 2)
        self.launches = {app: end for app, end in self.launches.items()
                         if app not in running and now < end}
        if not self.launches:
            self.wanted = None
        return running

    def _tick(self):
        if self.wm.poll() is not None or not self.topbar.get_visible():
            Gtk.main_quit()
            return False
        if self.confirming:
            return True
        now = time.monotonic()
        self.children = [p for p in self.children if p.poll() is None]
        clients, active_id = self._snapshot()
        if self.overview is not None and (clients != self.clients or active_id != self.active):
            self._dismiss_overview()
        self.clients, self.active = clients, active_id
        if self.split and not self.arranging:
            pair = [layout.current(clients, w) for w in self.split]
            if any(not w or w.hidden or w.maximized for w in pair):
                self._end_split(clients, keep=clients if layout.dialog_open(clients) else ())
        running = self._check_launches(now, self.clients)
        active = next((w.app for w in self.clients if w.xid == self.active), None)
        if self.clients:
            self.empty_since = None
            self.seen_window = True
        elif self.empty_since is None:
            self.empty_since = now
        if native.session_finished(now, self.empty_since, self.launches, self.seen_window):
            Gtk.main_quit()
            return False
        if self.closing:
            text = "请确认保存"
        elif self.launches:
            pending = self.wanted if self.wanted in self.launches else next(iter(self.launches))
            elapsed = STARTUP_SECONDS.get(pending, 30) - (self.launches[pending] - now)
            text = "正在打开" + NAMES[pending] + (f" · {int(elapsed)} 秒" if elapsed >= 3 else "")
        elif now < self.hint[1]:
            text = self.hint[0]
        elif self.clients:
            hidden = sum(w.hidden for w in self.clients)
            text = f"{len(self.clients)} 个窗口" + (f"  ·  {hidden} 已最小化" if hidden else "")
        else:
            text = "正在返回"
        if self.notice.get_text() != text:
            self.notice.set_text(text)
        for app, item in self.buttons.items():
            current = ("current" if app == active else "running" if app in running
                       else "busy" if app in self.launches else None)
            ctx = item.get_style_context()
            for style in ("current", "running", "busy"):
                if current == style and not ctx.has_class(style):
                    ctx.add_class(style)
                elif current != style and ctx.has_class(style):
                    ctx.remove_class(style)
        return True

    def finish(self):
        self._dismiss_overview()
        # The last visible window has closed (or force-exit was confirmed).
        # Players that minimize to a system tray can still have a running process.
        children = [*self.children, self.wm]
        for child in children:
            if child.poll() is None:
                child.terminate()
        deadline = time.monotonic() + 1.5
        for child in children:
            try:
                child.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                child.kill()
        self.windows.x.close()


def main():
    panel = NativePanel(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, Gtk.main_quit)
    try:
        Gtk.main()
    finally:
        panel.finish()


if __name__ == "__main__":
    main()
