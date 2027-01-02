"""Event-driven bridge. No window polling, hidden processes or full-frame copies."""
import json
import os
from pathlib import Path
import re
from window_preview import summary

from workspace import Workspace, COMMANDS, NAMES, SESSION, FULL, search


def _tv_size():
    # Slint may report physical pixels until the first show. The launcher
    # supplies *logical* dimensions only for its television profile.
    match = re.fullmatch(r"([0-9]{3,4})x([0-9]{3,4})", os.environ.get("SLINT_TV_SIZE", ""))
    if match:
        width, height = map(int, match.groups())
        if 960 <= width <= 4096 and 600 <= height <= 2160 and width > height:
            return width, height
    return ()


class Controller:
    def __init__(self, app, slint, mod, start, file=SESSION):
        self.ui, self.slint, self.mod = app, slint, mod
        self.path = Path(file)
        data = {}
        try:
            if self.path.stat().st_size < 131072:
                data = json.loads(self.path.read_bytes())
                if not isinstance(data, dict):
                    data = {}
        except (OSError, ValueError):
            pass
        finally:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass
        self._tv_size = _tv_size()
        if self._tv_size:
            app.tv_mode = True
        self.ws = Workspace.restore(data, size=self._tv_size)
        if start in range(10) and self.ws.active != start:
            self._show(start)
        elif start == -1 and self.ws.active != -1:
            self.ws.peek = True
        self._pane_model = None
        self._run_state = None
        self.apply()
        if start != 4 and data.get("section") in range(4):
            app.settings_subtab = int(data["section"])
        try:
            self._resume(data)
        except (KeyError, ValueError, TypeError, AttributeError, OSError):
            print("Restoring layout without feed", flush=True)

    def save(self, write):
        # One-shot across launcher handoffs only. No form text, QR, user identities,
        # playback URLs, access cookies or screenshots in the workspace file.
        a = self.ui
        state = dict(self.ws.state(), section=int(a.settings_subtab))
        if 1 in self.ws.order and a._current_bili_raw and not a.bili_loading and a.bili_mode != 2:
            state["bili"] = dict(page=int(a.bili_page), mode=int(a.bili_mode),
                                 more=bool(a.bili_has_next), rows=[
                {k: r[k] for k in ("bvid", "cid", "title", "author", "meta", "cover_path") if k in r}
                for r in a._current_bili_raw[:6]])
        if 8 in self.ws.order and a._dy and a._dy.items and not a.dy_loading:
            state["dy"] = dict(page=a._dy.page, mode=a._dy.mode, items=[
                {k: r[k] for k in ("id","title","author","meta") if k in r}
                for r in a._dy.items[:4]])
        write(str(self.path), json.dumps(state, ensure_ascii=False).encode())

    def _resume(self, data):
        a = self.ui
        if "bili" in data and 1 in self.ws.order and not a._bili_requested:
            b = data["bili"]
            rows = b["rows"]
            if b["mode"] == 1:
                # The page count and selected entries come from the live favourites.
                a._show_favs_page(int(b["page"]))
            elif b["mode"] in (0,3) and rows and all(r.get("bvid") for r in rows):
                for row in rows:
                    path = row.get("cover_path")
                    if path and (Path(path).resolve().parent != Path("/run/slint-os/bili_covers")
                                 or not Path(path).is_file()):
                        row.pop("cover_path",None)
                a.bili_page, a.bili_mode, a.bili_has_next = int(b["page"]), int(b["mode"]), bool(b["more"])
                rows[-1]["has_more"] = a.bili_has_next
                if a.bili_mode == 3:
                    a._recommendations[a.bili_page] = rows
                a._render_bili_slots(rows)
                a._bili_requested = True
                a.bili_status = "已回到上次浏览的位置"
        if "dy" in data and 8 in self.ws.order and a._dy and not a._dy.started:
            a._dy.restore(a, data["dy"])

    def apply(self, offer=False):
        a, ws = self.ui, self.ws
        # Before the first show LinuxFB can report physical pixels. Keep the
        # board's logical size until the first interaction, including on resume.
        if self._pane_model is not None and a.screen_w >= 960 and a.screen_h >= 600:
            ws.width, ws.height = int(a.screen_w), int(a.screen_h)
            for v in ws.order.values():
                ws.fit(v)
        top = ws.order.get(ws.active)
        has_peer = top and any(ws.order[k].mode == 3 - top.mode for k in ws.visible if k != ws.active)
        a.partner = top.mode if offer and top and top.mode in (1,2) and not has_peer else 0
        panes = []
        exposed = set()
        for k in ([ws.active] if a.partner else ws.stack()):
            x,y,w,h = ws.frame(k)
            if k != ws.active:
                fx,fy,fw,fh = ws.frame(ws.active)
                overlap = max(0,min(x+w,fx+fw)-max(x,fx)) * max(0,min(y+h,fy+fh)-max(y,fy))
                if overlap > .89*w*h:
                    continue
            exposed.add(k)
            panes.append(self.mod.Pane(tab=k,x=x,y=y,w=w,h=h,mode=ws.order[k].mode))
        a.front = panes[-1] if panes else self.mod.Pane()
        if panes:
            a.float_w, a.float_h = ws.drag_size(ws.active)
        if self._pane_model is not None and self._pane_model.row_count() == len(panes):
            for i,pane in enumerate(panes):
                self._pane_model.set_row_data(i,pane)
        else:
            self._pane_model = self.slint.ListModel(panes)
            a.panes = self._pane_model
        a.active_tab, a.space, a.peeking = ws.active, ws.space, ws.peek
        a.zoomed = bool(panes and ws.order[ws.active].mode == FULL)
        states = [1 + int(ws.order[k].hidden) if k in ws.order else 0 for k in range(10)]
        if states != self._run_state:
            a.running = self.slint.ListModel(states)
            self._run_state = states
        self.visible = exposed
        # Focus can also change through Mission Control, layout, space,
        # minimization or closing a different window. Synchronize only here.
        if hasattr(a, "_music_window"):
            a._music_window(ws.active == 3, 3 in ws.order)

    def overview(self):
        a, ws = self.ui, self.ws
        tiles, counts = [], [0,0,0]
        for k, v in reversed(ws.order.items()):
            counts[v.space] += 1
            detail, image = summary(a,k,a.settings_subtab)
            tiles.append(self.mod.Tile(tab=k, name=NAMES[k], space=v.space, hidden=v.hidden,
                         detail=detail, ready=image is not None, preview=image or self.slint.Image()))
        a.counts = self.slint.ListModel(counts)
        a.tiles = self.slint.ListModel(tiles)
        a.mission_open = True

    def results(self, q):
        rows = []
        for key in search(q):
            tab, name, _, action, _ = COMMANDS[key]
            v = self.ws.order.get(tab)
            detail = "一键分屏" if action == "pair" else "系统设置" if action == "settings" else "打开"
            if v and action == "go":
                detail = f"桌面 {v.space+1}" + (" · 已最小化" if v.hidden else " · 已打开")
            rows.append(self.mod.Tile(tab=tab,name=name,key=key,detail=detail))
        self.ui.hits = self.slint.ListModel(rows)

    def move(self, tab, space):
        self.ws.move(tab,space)
        self.apply()
        self.overview()

    def geometry(self, *args):
        self.ws.geometry(*args)
        self.apply(offer=args[-1] in (1,2))

    def _show(self, tab):
        # On a 720/768-line TV the Dock leaves too little room for the
        # complete view. Maximize only newly opened windows, so an explicit
        # restore, drag or split survives switching apps and player handoffs.
        ws = self.ws
        new = tab not in ws.order
        ws.show(tab)
        if (self._tv_size and new and tab in ws.order and not self.is_wide(tab)
                and self._fits(tab, ws.width, ws.height - 44)):
            ws.layout(tab, FULL)

    def command(self, op, arg):
        a, ws = self.ui, self.ws
        if a.look_open or a.bili_login_open:
            return
        was_overview, was_find, was_quick = a.mission_open, a.finder_open, a.quick_open
        if op == "keyboard" and not was_find:
            return
        previous_menu = getattr(a,"popover",0)
        a.popover = 0
        if op == "result" and arg in range(len(COMMANDS)):
            _,_,_,op,arg = COMMANDS[arg]
        a.quick_open = a.ambient = a.cinema = a.wall_busy = False
        if was_find:
            # The keyboard belongs to Spotlight. Keep its live query and the
            # underlying window stack intact while showing or hiding the keys.
            if op == "keyboard" or (op == "dismiss" and a.finder_keys):
                if a.finder_keys and op == "keyboard" and a.pinyin_buf:
                    a._type_key("finder_text", "space")
                else:
                    a._clear_ime()
                a.finder_keys = not a.finder_keys
                return
            a.finder_open = False
            a._delete_text("finder_text", clear=True)
            a.finder_keys = False
        if not (op == "close" and was_overview):
            a.mission_open = False
            if was_overview:
                a.tiles = self.slint.ListModel([])
        if op == "menu":
            if arg == 3:
                a.counts = self.slint.ListModel([sum(w.space == n for w in ws.order.values()) for n in range(3)])
            a.popover = 0 if previous_menu == arg else arg
            return
        if op == "overview":
            if not was_overview:
                self.overview()
            return
        if op == "quick":
            a.quick_open = not was_quick
            return
        if op == "search":
            if not was_find:
                self.results("")
                a.finder_open = True
            return
        if op == "dismiss":
            return
        if op == "cinema":
            if ws.active >= 0:
                ws.peek = True
            a.ambient = True
        elif op == "settings":
            a.settings_subtab = arg
            ws.show(4)
            if ws.order[4].mode != FULL and not self.is_wide(4):
                ws.layout(4,FULL)
        elif op == "go":
            if arg == -1:
                ws.desktop()
            else:
                self._show(arg)
        elif op == "home":
            if ws.active >= 0:
                ws.peek = True
        elif op == "min" and arg in ws.order:
            ws.order[arg].hidden = True
        elif op == "close":
            ws.order.pop(arg,None)
            if arg == 4:
                a.wifi_pass = a.selected_ssid = ""
            elif arg == 1:
                a.bili_search_open = False
            elif arg == 8:
                a.dy_input = False
                a.dy_link = ""
        elif op == "space":
            ws.switch(arg)
        elif op == "cycle":
            ws.cycle(bool(arg))
        elif op == "pair":
            ws.pair(1,8) if arg else ws.pair(0,4)
        elif op == "partner":
            if a.partner and ws.active >= 0 and arg in range(10) and arg != ws.active:
                anchor = ws.active
                if a.partner == 1:
                    ws.pair(anchor,arg)
                else:
                    ws.pair(arg,anchor)
                ws.show(arg)
        elif op == "layout":
            ws.layout(ws.active,arg)
        else:
            return
        self.apply(offer=op == "layout" and arg in (1,2))
        if was_overview and op == "close":
            self.overview()
        if op in ("settings","go") and ws.active == 4 and a.settings_subtab == 0 and not a.selected_ssid and self.is_wide(4):
            a.scan_wifi()

    def is_wide(self, tab):
        _,_,w,h = self.ws.frame(tab)
        return self._fits(tab, w, h)

    @staticmethod
    def _fits(tab, w, h):
        if tab == 3:
            return w >= 958 and h >= 670
        return w >= 1040 and h >= 655

    def phone(self, data):
        a = self.ui
        key = data.get("key","")
        if data.get("action") == "type":
            a.finder_text = (a.finder_text + str(data.get("text","")))[:60]
        elif key == "space":
            if a.finder_keys and a.pinyin_buf:
                a._type_key("finder_text", "space")
            else:
                a.finder_text = (a.finder_text + " ")[:60]
        elif key in ("clear","BackSpace"):
            a._delete_text("finder_text", clear=key == "clear")
        elif key == "Escape":
            self.command("dismiss",0)
            return
        if (data.get("enter") or key == "Return") and a.finder_text.strip():
            matches = search(a.finder_text)
            if matches:
                self.command("result",matches[0])

    def compact(self, tab, op, arg):
        a = self.ui
        if tab != self.ws.active:
            return
        n = int(arg) if arg.lstrip("-").isdigit() else 0
        if op == "zoom":
            self.command("layout",FULL)
        elif op in ("go","settings","pair","cinema"):
            self.command(op,n)
        elif op == "desk":
            a.desktop_action(arg)
        elif op == "brightness":
            a.set_brightness(n)
        elif op == "volume":
            a.set_volume(n,False)
        elif op == "flip" and n in (-1,1):
            if tab == 8:
                a.dy_action("next" if n == 1 else "prev","")
            elif tab == 1:
                a.turn_bili_page(n)
        elif op in ("play","fav") and n >= 0:
            if tab == 8 and n < len(a._dy.items):
                a.dy_action(op,a._dy.items[n]["id"])
            elif tab == 1 and n < len(a._current_bili_raw):
                r = a._current_bili_raw[n]
                fields = [r.get(s,"") for s in ("bvid","cid","title","author","meta")]
                if op == "play":
                    a.play_bili(*fields[:3])
                else:
                    a.toggle_bili_fav(*fields)

