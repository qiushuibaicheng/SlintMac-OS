#!/usr/bin/env python3
"""
Always-on-top 48px control bar + non-focus-stealing Chinese/English touch keyboard
for LinkPad WebRTC Chromium session on RK3528.
"""
import glob
import signal
import subprocess
import sys
import gi

sys.path.insert(0, "/opt/slint_os")
for sp in glob.glob("/opt/slint_os/.venv/lib/python*/site-packages"):
    sys.path.append(sp)
try:
    import pinyin_ime
except Exception:
    pinyin_ime = None

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk, GLib

CSS = b"""
window.topbar {
    background-color: #0f172a;
    border-bottom: 2px solid #334155;
}
window.kbwin {
    background-color: #0b1120;
    border-top: 2px solid #38bdf8;
}
label.title {
    color: #e2e8f0;
    font-family: "Noto Sans CJK SC", sans-serif;
    font-size: 14px;
    font-weight: bold;
}
label.pybuf {
    color: #38bdf8;
    font-family: "Noto Sans CJK SC", sans-serif;
    font-size: 14px;
    font-weight: bold;
}
button {
    background-image: none;
    font-family: "Noto Sans CJK SC", sans-serif;
    border-radius: 8px;
    border: 1px solid #475569;
    padding: 4px 8px;
}
button.btn-kb {
    background-color: #2563eb;
    color: #ffffff;
    font-size: 14px;
    font-weight: bold;
    border-color: #60a5fa;
    padding: 4px 16px;
}
button.btn-kb-on {
    background-color: #16a34a;
    color: #ffffff;
    font-size: 14px;
    font-weight: bold;
    border-color: #4ade80;
    padding: 4px 16px;
}
button.btn-exit {
    background-color: #ef4444;
    color: #ffffff;
    font-size: 14px;
    font-weight: bold;
    border-color: #fca5a5;
    padding: 4px 16px;
}
button.key {
    background-color: #1e293b;
    color: #f8fafc;
    font-size: 16px;
    font-weight: bold;
}
button.key:active {
    background-color: #38bdf8;
    color: #0f172a;
}
button.key-fn {
    background-color: #334155;
    color: #e2e8f0;
    font-size: 13px;
    font-weight: bold;
}
button.key-accent {
    background-color: #007aff;
    color: #ffffff;
    font-size: 14px;
    font-weight: bold;
    border-color: #60a5fa;
}
button.cand {
    background-color: #1e293b;
    color: #f8fafc;
    font-size: 15px;
    font-weight: bold;
    border-color: #38bdf8;
    padding: 2px 12px;
}
button.cand0 {
    background-color: #2563eb;
    color: #ffffff;
    font-size: 15px;
    font-weight: bold;
    border-color: #93c5fd;
    padding: 2px 12px;
}
"""


def xdo(args):
    subprocess.Popen(["xdotool"] + args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class LinkPadOverlay:
    def __init__(self):
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        display = Gdk.Display.get_default()
        mon = display.get_primary_monitor() or display.get_monitor(0)
        geo = mon.get_geometry() if mon else None
        self.sw = geo.width if geo else 1280
        self.sh = geo.height if geo else 960
        self.clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)

        self.zh_mode = False  # Default English/Command mode for PC commands; 1-tap to switch to Chinese
        self.shift_on = False
        self.py_buf = ""
        self.cands = []
        self.kb_visible = False

        self._build_topbar()
        self._build_keyboard()

    def _build_topbar(self):
        win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        win.set_title("SlintMac LinkPad Controls")
        win.get_style_context().add_class("topbar")
        win.set_decorated(False)
        win.set_keep_above(True)
        win.set_accept_focus(False)
        win.set_skip_taskbar_hint(True)
        win.set_skip_pager_hint(True)
        win.set_type_hint(Gdk.WindowTypeHint.DOCK)
        win.set_size_request(self.sw, 48)
        win.resize(self.sw, 48)
        win.move(0, 0)

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_margin_start(16)
        box.set_margin_end(16)
        box.set_margin_top(6)
        box.set_margin_bottom(6)

        title = Gtk.Label(label="LinkPad 跨网远程控制 PC")
        title.get_style_context().add_class("title")
        title.set_xalign(0.0)
        box.pack_start(title, True, True, 0)

        self.kb_btn = Gtk.Button(label="⌨ 触控键盘")
        self.kb_btn.get_style_context().add_class("btn-kb")
        self.kb_btn.connect("clicked", self.toggle_kb)
        box.pack_end(self.kb_btn, False, False, 0)

        exit_btn = Gtk.Button(label="✕ 退出远控 · 返回桌面")
        exit_btn.get_style_context().add_class("btn-exit")
        exit_btn.connect("clicked", self.on_exit)
        box.pack_end(exit_btn, False, False, 0)

        win.add(box)
        win.show_all()
        self.topbar = win

    def _build_keyboard(self):
        kh = 320
        win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        win.get_style_context().add_class("kbwin")
        win.set_decorated(False)
        win.set_keep_above(True)
        win.set_accept_focus(False)
        win.set_skip_taskbar_hint(True)
        win.set_skip_pager_hint(True)
        win.set_type_hint(Gdk.WindowTypeHint.DOCK)
        win.set_size_request(self.sw, kh)
        win.resize(self.sw, kh)
        win.move(0, max(48, self.sh - kh))

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        root.set_margin_start(10)
        root.set_margin_end(10)
        root.set_margin_top(8)
        root.set_margin_bottom(8)

        # Row 0: IME toggle + Pinyin candidates + Command shortcuts
        r0 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.ime_btn = Gtk.Button(label="EN 英")
        self.ime_btn.get_style_context().add_class("key-accent")
        self.ime_btn.connect("clicked", self.toggle_ime)
        r0.pack_start(self.ime_btn, False, False, 0)

        self.py_label = Gtk.Label(label="英文/命令直输")
        self.py_label.get_style_context().add_class("pybuf")
        r0.pack_start(self.py_label, False, False, 4)

        self.cand_btns = []
        for i in range(6):
            b = Gtk.Button(label="")
            b.get_style_context().add_class("cand0" if i == 0 else "cand")
            b.connect("clicked", self.on_pick_cand, i)
            b.set_no_show_all(True)
            b.hide()
            r0.pack_start(b, False, False, 0)
            self.cand_btns.append(b)

        spacer = Gtk.Box()
        r0.pack_start(spacer, True, True, 0)

        for lbl, keyspec in [("Tab", "Tab"), ("Esc", "Escape"), ("Ctrl+C", "ctrl+c"), ("收起", "__HIDE__")]:
            b = Gtk.Button(label=lbl)
            b.get_style_context().add_class("key-fn")
            if keyspec == "__HIDE__":
                b.connect("clicked", self.toggle_kb)
            else:
                b.connect("clicked", lambda _w, ks=keyspec: xdo(["key", "--clearmodifiers", ks]))
            r0.pack_start(b, False, False, 0)
        root.pack_start(r0, False, False, 0)

        # Keyboard rows
        rows = [
            ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "-", "=", ("退格", "__BS__", "key-fn")],
            ["q", "w", "e", "r", "t", "y", "u", "i", "o", "p", "/", "\\"],
            [("大小写", "__SHIFT__", "key-fn"), "a", "s", "d", "f", "g", "h", "j", "k", "l", ":", ("回车发送", "__ENTER__", "key-accent")],
            [("清空拼音", "__CLR__", "key-fn"), "z", "x", "c", "v", "b", "n", "m", ".", "_", "@", ("空 格", "__SPACE__", "key-fn")],
        ]

        self.alpha_btns = []
        for row in rows:
            hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
            for item in row:
                if isinstance(item, tuple):
                    lbl, code, cls = item
                    b = Gtk.Button(label=lbl)
                    b.get_style_context().add_class(cls)
                    b.connect("clicked", self.on_special, code)
                    if code == "__SHIFT__":
                        self.shift_btn = b
                    hb.pack_start(b, True, True, 0)
                else:
                    b = Gtk.Button(label=item)
                    b.get_style_context().add_class("key")
                    b.connect("clicked", self.on_char, item)
                    if item.isalpha():
                        self.alpha_btns.append((b, item))
                    hb.pack_start(b, True, True, 0)
            root.pack_start(hb, True, True, 0)

        win.add(root)
        self.kb_win = win

    def toggle_kb(self, _btn=None):
        self.kb_visible = not self.kb_visible
        ctx = self.kb_btn.get_style_context()
        if self.kb_visible:
            self.kb_win.show_all()
            self._refresh_cands()
            ctx.remove_class("btn-kb")
            ctx.add_class("btn-kb-on")
            self.kb_btn.set_label("⌨ 收起键盘")
        else:
            self.kb_win.hide()
            ctx.remove_class("btn-kb-on")
            ctx.add_class("btn-kb")
            self.kb_btn.set_label("⌨ 触控键盘")

    def toggle_ime(self, _btn=None):
        self.zh_mode = not self.zh_mode
        self.py_buf = ""
        self.cands = []
        self.ime_btn.set_label("中 拼" if self.zh_mode else "EN 英")
        self._refresh_cands()

    def _refresh_cands(self):
        if not self.zh_mode:
            self.py_label.set_text("英文/命令直输")
            for b in self.cand_btns:
                b.hide()
            return
        if not self.py_buf:
            self.py_label.set_text("中文拼音...")
            for b in self.cand_btns:
                b.hide()
            return
        self.py_label.set_text(self.py_buf + " ›")
        self.cands = pinyin_ime.get_candidates(self.py_buf, limit=6) if pinyin_ime else []
        for i, b in enumerate(self.cand_btns):
            if i < len(self.cands):
                b.set_label(f"{i+1}.{self.cands[i]}")
                b.show()
            else:
                b.hide()

    def _paste_text(self, text):
        self.clipboard.set_text(text, -1)
        self.clipboard.store()
        GLib.timeout_add(40, lambda: (xdo(["key", "--clearmodifiers", "ctrl+v"]), False)[1])

    def on_pick_cand(self, _btn, idx):
        if idx < len(self.cands):
            self._paste_text(self.cands[idx])
        self.py_buf = ""
        self.cands = []
        self._refresh_cands()

    def on_char(self, _btn, ch):
        if self.zh_mode and ch.isalpha():
            self.py_buf += ch.lower()
            self._refresh_cands()
            return
        out = ch.upper() if (self.shift_on and ch.isalpha()) else ch
        xdo(["type", "--delay", "0", "--clearmodifiers", out])

    def on_special(self, _btn, code):
        if code == "__BS__":
            if self.zh_mode and self.py_buf:
                self.py_buf = self.py_buf[:-1]
                self._refresh_cands()
            else:
                xdo(["key", "--clearmodifiers", "BackSpace"])
        elif code == "__ENTER__":
            if self.zh_mode and self.py_buf:
                self._paste_text(self.cands[0] if self.cands else self.py_buf)
                self.py_buf = ""
                self.cands = []
                self._refresh_cands()
            else:
                xdo(["key", "--clearmodifiers", "Return"])
        elif code == "__SPACE__":
            if self.zh_mode and self.py_buf:
                self._paste_text(self.cands[0] if self.cands else self.py_buf)
                self.py_buf = ""
                self.cands = []
                self._refresh_cands()
            else:
                xdo(["key", "--clearmodifiers", "space"])
        elif code == "__SHIFT__":
            self.shift_on = not self.shift_on
            self.shift_btn.set_label("大写 ON" if self.shift_on else "大小写")
            for b, ch in self.alpha_btns:
                b.set_label(ch.upper() if self.shift_on else ch)
        elif code == "__CLR__":
            self.py_buf = ""
            self.cands = []
            self._refresh_cands()

    def on_exit(self, _btn=None):
        # xinit's session script waits for this process and closes its own clients.
        Gtk.main_quit()


def main():
    LinkPadOverlay()
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, Gtk.main_quit)
    Gtk.main()


if __name__ == "__main__":
    main()
