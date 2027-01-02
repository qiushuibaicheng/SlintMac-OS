"""Independent CCTV library. Slint objects stay on the desktop thread."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import subprocess
import tempfile
import threading

import bt_audio
import cinema_source as source

_lookup = ThreadPoolExecutor(2, thread_name_prefix="cinema")
_posters = ThreadPoolExecutor(2, thread_name_prefix="posters")


def _load(out, token, request):
    if token.is_set():
        return
    kind, value, page = request
    try:
        if kind == "play":
            if bt_audio.playback_device(recover=True) == "null":
                raise ValueError("耳机未就绪，请在控制中心切回扬声器")
            url = source.play_url(value)
            if not url or not source.valid_stream(url):
                raise ValueError("此节目暂不能直接播放，可扫码查看央视网原页")
            result = url
        elif kind == "qr":
            if not source.valid_page(value):
                raise ValueError("官网地址不可用")
            result = subprocess.run(["/usr/bin/qrencode", "-o", "-", "-m", "4", "-s", "8"],
                                    input=value.encode("utf-8"), capture_output=True,
                                    check=True, timeout=3).stdout
        elif kind == "episodes":
            result = source.episodes(value, page)
        else:
            result = source.search(value, page, kind)
    except Exception as exc:
        message = ("暂时无法加载，请重试" if kind not in ("play", "qr") else
                   "暂时无法生成二维码" if kind == "qr" else "播放请求失败，可扫码查看央视网原页")
        # Show only our own messages, not transport errors or private URLs.
        if type(exc) is ValueError and str(exc).startswith(("耳机未就绪，", "此节目暂不能")):
            message = str(exc)
        if not token.is_set():
            out.put(("cinema", token, "error", message))
        return
    if not token.is_set():
        out.put(("cinema", token, "result", result))


def _poster(out, token, url):
    if token.is_set() or not source.valid_picture(url):
        return
    try:
        from douyin_app import _thumbnail
        data = _thumbnail(url, token, allowed=source.valid_picture)
        if data and not token.is_set():
            out.put(("cinema", token, "poster", (url, data)))
    except Exception:
        pass  # Artwork is optional.


class Hall:
    def __init__(self, out, slint, module):
        self.out, self.slint, self.module = out, slint, module
        self.stop = threading.Event()
        self.pictures = threading.Event()
        self.rows, self.images, self.pending = [], {}, []
        self.request = self.parent = None
        self.shelf = ("tv", "", 1)
        self.page = 1

    def start(self, ui, request):
        self.stop.set()
        self.stop = threading.Event()
        self.request = request
        ui.film_busy = True
        ui.film_status = {"play": "正在准备播放…", "episodes": "正在加载选集…",
                          "qr": "正在生成二维码…"}.get(request[0], "正在加载片库…")
        _lookup.submit(_load, self.out, self.stop, request)

    def _render(self, ui):
        cards = []
        for row in self.rows:
            cover = self.images.get(row.get("pic"))
            title = row["title"]
            if self.parent:
                # Long series names otherwise hide the only distinguishing
                # information on a TV card. Preserve original playlist metadata.
                marker = re.search(r"第\s*[0-9零一二三四五六七八九十百]+\s*[集期部回]", title)
                if marker:
                    title = title[marker.start():]
            cards.append(self.module.Film(
                title=title, author=row.get("author", ""), meta=row.get("meta", ""),
                blocked=row.get("blocked") or "", ready=cover is not None,
                cover=cover if cover is not None else self.slint.Image()))
        ui.films = self.slint.ListModel(cards)

    def show(self, ui, rows, page):
        self.pictures.set()
        self.pictures = threading.Event()
        self.rows, self.page = rows[:6], page
        ui.film_open = True
        ui.film_cursor = 0 if self.rows else -1
        ui.film_page = page
        ui.film_genre, ui.film_keyword, _ = self.shelf
        ui.film_album = self.parent["title"] if self.parent else ""
        ui.film_more = bool(rows and rows[-1].get("has_more", len(rows) == 6))
        ui.film_status = ("" if self.rows else "暂无可选分集，可返回片库扫码查看官网" if self.parent
                          else "没有找到相关节目，请换个片名")
        pics = {r["pic"] for r in self.rows if r.get("pic")}
        self.pending.clear()
        self.images = {k: v for k, v in self.images.items() if k in pics}
        self._render(ui)
        for url in pics - self.images.keys():
            _posters.submit(_poster, self.out, self.pictures, url)

    def restore(self, ui, data):
        self.shelf, self.parent = tuple(data["shelf"]), data["album"]
        self.show(ui, data["items"], data["page"])
        index = data.get("index", 0)
        if isinstance(index, int) and 0 <= index < len(self.rows):
            ui.film_cursor = index
        ui.film_status = data.get("error") or "已返回选集"

    def _image(self, data):
        with tempfile.NamedTemporaryFile(dir="/run/slint-os", suffix=".png" if data.startswith(b"\x89PNG") else ".jpg") as f:
            f.write(data)
            f.flush()
            return self.slint.Image.load_from_path(f.name)

    def decode_one(self, ui):
        if self.pending:
            url, data = self.pending.pop(0)
            try:
                self.images[url] = self._image(data)
            except Exception:
                return
            self._render(ui)

    def event(self, ui, ev):
        _, token, action, result = ev
        if not ui.film_open or token.is_set():
            return
        if action == "poster" and token is self.pictures:
            self.pending.append(result)
            return
        if token is not self.stop:
            return
        ui.film_busy = False
        kind, value, page = self.request
        if action == "error":
            ui.film_status = result
        elif kind == "play":
            if not self.parent or self.rows[page] is not value:
                return
            ui._launch_feed(dict(source="cinema", mode="cinema", album=self.parent,
                                 shelf=self.shelf, items=self.rows, index=page,
                                 page=self.page, url=result))
        elif kind == "qr":
            try:
                ui.film_qr = self._image(result)
                ui.film_scan = True
                ui.film_status = ""
            except Exception:
                ui.film_status = "二维码不可用"
        else:
            self.parent = value if kind == "episodes" else None
            if self.parent is None:
                self.shelf = self.request
            self.show(ui, result, page)

    def action(self, ui, action, index):
        if action == "enter":
            ui.film_open = True
            self.start(ui, self.shelf)
        elif action == "back":
            if ui.film_scan:
                ui.film_scan = False
            elif ui.film_busy:
                self.stop.set()
                ui.film_status, ui.film_busy = "已取消", False
            elif self.parent:
                self.start(ui, self.shelf)
            else:
                self.stop.set()
                self.pictures.set()
                self.pending.clear()
                ui.film_open = False
                self.rows, self.images = [], {}
                self._render(ui)
        elif ui.film_scan:
            return
        elif action in source.KINDS:
            self.start(ui, (action, "", 1))
        elif action == "search":
            self.stop.set()
            ui.film_busy = False
            ui._delete_text("film_query", clear=True)
            ui.film_query = ui.film_keyword
            ui.film_typing = True
            ui._warm_ime()
        elif action == "retry" and self.request and not ui.film_busy:
            self.start(ui, self.request)
        elif ui.film_busy:
            return
        elif action == "page" and ((index == -1 and self.page > 1) or (index == 1 and ui.film_more)):
            route = ("episodes", self.parent) if self.parent else self.shelf[:2]
            self.start(ui, (*route, self.page + index))
        elif action == "move" and self.rows:
            ui.film_cursor = max(0, min(ui.film_cursor + index, len(self.rows) - 1))
        elif 0 <= index < len(self.rows):
            ui.film_cursor = index
            row = self.rows[index]
            if action == "qr":
                self.start(ui, ("qr", row["url"], index))
            elif action == "open":
                if not self.parent:
                    self.start(ui, ("episodes", row, 1))
                elif row.get("blocked"):
                    ui.film_status = row["blocked"]
                else:
                    self.start(ui, ("play", row, index))
