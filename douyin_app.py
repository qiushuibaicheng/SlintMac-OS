"""Four-card Slint Douyin controller. Network and disk jobs never touch Slint."""
from collections import OrderedDict
import json
from pathlib import Path
import queue
import re
import subprocess
import threading
import time
from urllib.request import Request, build_opener

import douyin_source as source


FAVS = Path("/opt/slint_os/douyin_favs.json")
COVERS = Path("/run/slint-os/douyin_covers")
PAGE = 4
MAX_IMAGE = 2 * 1024 * 1024
MAX_THUMB = 256 * 1024


def _metadata(row):
    """Only these fields may enter the favorites file. Never store CDN URLs."""
    def clean(key, limit):
        text = " ".join(str(row.get(key) or "").split())
        return re.sub(r"https?://\S+", "", text, flags=re.I).strip()[:limit]

    return {"id": row["id"], "title": clean("title", 160) or "抖音短视频",
            "author": clean("author", 50), "meta": clean("meta", 64)}


def _rows(items):
    rows = {}
    for row in items:
        vid = row.get("id") if isinstance(row, dict) else None
        if not isinstance(vid, str) or not source.ID.fullmatch(vid) or vid in rows:
            continue
        rows[vid] = _metadata(row)
        for key, allowed in (("pic", source.IMAGES), ("url", source.CDNS)):
            if source._cdn(row.get(key), allowed):
                rows[vid][key] = row[key]
        if "url" in rows[vid]:
            rows[vid]["_expires"] = time.monotonic() + 180
        if len(rows) == PAGE:
            break
    return list(rows.values())


def _session_row(row):
    result = dict(row)
    if result.pop("_expires", 0) <= time.monotonic():
        result.pop("url", None)
    return result


def _play_url(row):
    return _session_row(row).get("url") or source.resolve(row["id"])


def _read_favs():
    try:
        data = json.loads(FAVS.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    if not isinstance(data, list):
        raise ValueError("invalid favorites")
    clean = {}
    for row in data:
        if not isinstance(row, dict) or not source.ID.fullmatch(str(row.get("id", ""))):
            raise ValueError("invalid favorite")
        item = _metadata(row)
        item["id"] = str(item["id"])
        clean.setdefault(item["id"], item)
    return list(clean.values())


def _thumbnail(url, cancel, *, allowed=None):
    if not (allowed(url) if allowed else source._cdn(url, source.IMAGES)):
        return None
    request = Request(url, headers={"User-Agent": source.UA, "Accept": "image/jpeg,image/png,image/webp"})
    with build_opener(source._NoRedirect()).open(request, timeout=4) as response:
        mime = response.headers.get_content_type()
        if mime not in ("image/jpeg", "image/png", "image/webp"):
            return None
        data = response.read(MAX_IMAGE + 1)
    if cancel.is_set() or len(data) > MAX_IMAGE:
        return None
    if mime == "image/jpeg" and data.startswith(b"\xff\xd8\xff"):
        decoder = "mjpeg"
    elif mime == "image/png" and data.startswith(b"\x89PNG\r\n\x1a\n"):
        decoder = "png"
    elif mime == "image/webp" and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        decoder = "webp"
    else:
        return None
    # A fixed decoder and pipe-only input prevent playlist / secondary file reads.
    # Crop before scaling so an extreme aspect ratio cannot expand the intermediate.
    command = [
        "/usr/bin/setpriv", "--reuid=mac", "--regid=mac", "--clear-groups", "--no-new-privs",
        "--pdeathsig", "KILL", "/usr/bin/ffmpeg", "-nostdin", "-loglevel", "error",
        "-max_alloc", "50331648", "-max_pixels", "12000000", "-threads", "1",
        "-protocol_whitelist", "pipe", "-f", "image2pipe", "-c:v", decoder, "-i", "pipe:0",
        "-an", "-sn", "-dn", "-frames:v", "1", "-filter_threads", "1",
        "-vf", "crop='min(iw,ih*2/3)':'min(ih,iw*3/2)',scale=360:540:flags=fast_bilinear,setsar=1",
        "-threads", "1", "-c:v", "mjpeg", "-q:v", "4", "-f", "image2pipe", "pipe:1",
    ]
    result = subprocess.run(command, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=5, check=True, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
    jpeg = result.stdout
    if len(jpeg) <= MAX_THUMB and jpeg.startswith(b"\xff\xd8\xff") and jpeg.endswith(b"\xff\xd9"):
        return jpeg
    return None


def _cover(row, cancel, atomic_write):
    vid = row["id"]
    if not source.ID.fullmatch(vid) or cancel.is_set():
        return None
    path = COVERS / (vid + ".jpg")
    if path.is_file() and 0 < path.stat().st_size <= MAX_THUMB:
        return str(path)
    # A favorite or a resumed session may have no live image URL after a restart.
    url = row.get("pic") if "pic" in row else source.resolve_item(vid).get("pic")
    if not url or cancel.is_set():
        return None
    jpeg = _thumbnail(url, cancel)
    if not jpeg or cancel.is_set():
        return None
    COVERS.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(str(path), jpeg)
    try:
        files = [p for p in COVERS.glob("*.jpg") if source.ID.fullmatch(p.stem)]
        if len(files) > 48:
            for old in sorted(files, key=lambda p: p.stat().st_mtime_ns)[:-48]:
                old.unlink(missing_ok=True)
    except OSError:
        pass  # Another thumbnail worker may have pruned this entry first.
    return str(path)


def _cover_worker(jobs, output, atomic_write):
    while True:
        token, row = jobs.get()
        try:
            path = _cover(row, token, atomic_write)
            if path and not token.is_set():
                output.put(("dy", token, "cover", row["id"], path))
        except Exception:
            pass  # A thumbnail failure must not disable playback.


def _share(text):
    vid = source.parse_share(text)
    return source.resolve_item(vid)


class Douyin:
    def __init__(self, ui_queue, slint_module, slint_mod, atomic_write):
        self.output, self.slint, self.types = ui_queue, slint_module, slint_mod
        self.write = atomic_write
        self.started = self.visible = False
        self.task = self.token = self.resume = None
        self.share_draft = self.deferred_share = None
        self.favorites = None
        self.liked = set()
        self.items = []
        self.mode, self.page = "feed", 1
        self.history, self.media = OrderedDict(), OrderedDict()
        self.images, self.pending = {}, {}
        self.jobs = self.cover_token = None

    def _request(self, app, kind, message, fn, *args, first=False):
        self.task = "first" if first else kind
        self.token = token = threading.Event()
        output = self.output
        app.dy_loading, app.dy_status = True, message

        def work():
            if first:
                if token.is_set():
                    return
                # Start discovery without a round trip through the first Slint
                # paint. A share can still take over as soon as likes are read.
                try:
                    likes = _read_favs()
                except Exception:
                    likes = None  # Keep a damaged file read-only.
                output.put(("dy", token, "likes", likes, ""))
                if token.is_set():
                    return
            try:
                value, error = fn(*args), ""
            except source.SourceError as exc:
                value, error = None, str(exc)
            except Exception:
                value, error = None, "操作未完成，请稍后重试"
            output.put(("dy", token, kind, value, error))

        threading.Thread(target=work, name="douyin-" + kind, daemon=True).start()

    def begin(self, app):
        if not self.started:
            self.started = True
            self.request_page, self.refresh = 1, False
            self._request(app, "load", "正在加载推荐…", source.discover, 1, set(), first=True)

    def poll(self, app, visible, *, decode=True):
        self.visible = visible
        if self.task == "share" and self._share_changed(app):
            self.task = self.token = self.share_draft = None
            app.dy_loading, app.dy_status = False, "已取消打开分享链接"
        if not visible:
            self.deferred_share = None
            if self.cover_token is not None:
                self.cover_token.set()
                self.cover_token = None
            if self.task in ("play", "share", "load", "first"):
                self.token.set()
                self.task = self.token = None
                self.started = bool(self.items)
                app.dy_loading, app.dy_status = False, "已取消加载"
            return
        self.begin(app)
        if self.items and self.cover_token is None:
            self._covers()
        if decode:
            self.decode_one_cover()

    def decode_one_cover(self):
        if self.visible and self.pending:
            vid, path = self.pending.popitem()
            for i, row in enumerate(self.items):
                if row["id"] == vid:
                    try:
                        self.images[vid] = self.slint.Image.load_from_path(path)
                    except Exception:
                        return
                    self.model.set_row_data(i, self._card(row))
                    break

    def _card(self, row):
        vid = row["id"]
        image = self.images.get(vid)
        return self.types.DouyinItem(id_text=vid, title=row["title"], author=row["author"],
                                     meta=row["meta"], fav=vid in self.liked,
                                     cover=image if image is not None else self.slint.Image(),
                                     has_cover=image is not None)

    def _covers(self):
        if self.cover_token is not None:
            self.cover_token.set()
        self.cover_token = threading.Event()
        if self.jobs is None and self.items:
            self.jobs = queue.SimpleQueue()
            for _ in range(2):
                threading.Thread(target=_cover_worker, args=(self.jobs, self.output, self.write),
                                 name="douyin-cover", daemon=True).start()
        for row in self.items:
            if row["id"] not in self.images and row["id"] not in self.pending:
                self.jobs.put((self.cover_token, row))

    def _show(self, app, items, page, mode, message=""):
        # Only the in-memory session keeps signed media addresses. This also
        # lets a just-liked item start instantly from the favorites page.
        for row in items:
            self.media[row["id"]] = row
            self.media.move_to_end(row["id"])
        while len(self.media) > 48:
            self.media.popitem(last=False)
        self.items, self.page, self.mode = items, page, mode
        if mode == "feed" and items:
            self.history[page] = items
            self.history.move_to_end(page)
            while len(self.history) > 12:
                self.history.popitem(last=False)
        self.pending.clear()
        self.images = {r["id"]: self.images[r["id"]] for r in items if r["id"] in self.images}
        app.dy_favs, app.dy_page = mode == "favs", page
        self.model = self.slint.ListModel([self._card(row) for row in items])
        app.dy_list = self.model
        app.dy_status = message or ("仅保存在这台设备，最近喜欢的排在前面" if mode == "favs" else "轻点封面全屏播放")
        self._covers()

    def _favs_page(self, app, page, message=""):
        if self.favorites is None:
            app.dy_status = "本机喜欢读取失败，已保留原文件"
            return
        page = max(1, min(page, (len(self.favorites) + PAGE - 1) // PAGE))
        rows = self.favorites[(page - 1) * PAGE:page * PAGE]
        self._show(app, [self.media.get(row["id"], row) for row in rows], page, "favs", message)

    def _load(self, app, page, refresh=False):
        if not refresh and page in self.history:
            self._show(app, self.history[page], page, "feed")
            return
        self.request_page, self.refresh = page, refresh
        seen = {row["id"] for batch in self.history.values() for row in batch}
        self._request(app, "load", "正在加载推荐…", source.discover, page, seen)

    def _save(self, items):
        self.write(str(FAVS), json.dumps(items, ensure_ascii=False).encode("utf-8"))
        return items

    def _share_changed(self, app):
        return self.share_draft is not None and (not app.dy_input or self.share_draft != app.dy_link)

    def action(self, app, action, value):
        # Phone input can submit before the first feed request finishes.
        if action == "share" and self.task in ("init", "first"):
            self.deferred_share = value
            return
        if action == "share" and self.task == "load":
            self.token.set()
            self.task = self.token = None
        if self.task:
            return
        if action == "load":
            self._load(app, 1, refresh=True)
        elif action == "favs":
            self._favs_page(app, 1)
        elif action in ("next", "prev"):
            page = self.page + (1 if action == "next" else -1)
            if page < 1:
                return
            if self.mode == "favs":
                if (page - 1) * PAGE >= len(self.favorites):
                    app.dy_status = "已经是最后一页"
                else:
                    self._favs_page(app, page)
            else:
                self._load(app, page)
        elif action == "share":
            self.share_draft = app.dy_link if app.dy_input else None
            self._request(app, "share", "正在打开分享视频…", _share, value)
        elif action in ("play", "fav"):
            row = next((r for r in self.items if r["id"] == value), None)
            if not row:
                return
            if action == "play":
                self.play_id = value
                self._request(app, "play", "正在准备播放…", _play_url, row)
            elif self.favorites is None:
                app.dy_status = "本机喜欢读取失败，已保留原文件"
            else:
                self.adding = value not in self.liked
                items = [r for r in self.favorites if r["id"] != value]
                if self.adding:
                    items.insert(0, _metadata(row))
                self._request(app, "save", "正在保存…", self._save, items)

    def restore(self, app, resume):
        self.resume = resume
        self.started = True
        self._request(app, "init", "正在恢复视频列表…", _read_favs)

    def _initialized(self, app):
        resume, self.resume = self.resume, None
        if not resume:
            if self.visible:
                self._load(app, 1)
            else:
                self.started = False
            return
        page = resume.get("page")
        if not isinstance(page, int) or page < 1:
            page = 1
        message = resume.get("error") or ""
        items = _rows(resume["items"]) if isinstance(resume.get("items"), list) else []
        if resume.get("mode") == "favs" and self.favorites is not None:
            self.media.update((row["id"], row) for row in items)
            self._favs_page(app, page, message)
        elif items or message:
            self._show(app, items, page, "feed", message)
        else:
            self._load(app, 1)

    def event(self, app, ev):
        _, token, kind, value, detail = ev
        if kind == "cover":
            if token is self.cover_token:
                self.pending[value] = detail
            return
        if token is not self.token:
            return
        if kind == "likes":
            self.task = "load"  # Keep the original token for the queued result.
        else:
            self.task = self.token = None
            app.dy_loading = False
        if kind in ("init", "likes"):
            self.favorites = value
            self.liked = {row["id"] for row in value or []}
            if kind == "init":
                self._initialized(app)
            draft, self.deferred_share = self.deferred_share, None
            if draft and app.dy_input and draft == app.dy_link:
                self.action(app, "share", draft)
        elif detail:
            app.dy_status = "保存失败，原有喜欢未改动" if kind == "save" else detail
        elif kind == "load":
            items = _rows(value or [])
            if not items:
                app.dy_status = "没有更多推荐，可打开分享链接"
                return
            if self.refresh:
                self.history.clear()
            self._show(app, items, self.request_page, "feed")
        elif kind == "save":
            self.favorites, self.liked = value, {row["id"] for row in value}
            message = "已加入本机喜欢" if self.adding else "已取消喜欢"
            if self.mode == "favs":
                self._favs_page(app, self.page, message)
            else:
                for i, row in enumerate(self.items):
                    self.model.set_row_data(i, self._card(row))
                app.dy_status = message
        elif kind in ("share", "play"):
            if (not self.visible or getattr(app, "active_tab", 8) != 8
                    or (kind == "share" and self._share_changed(app))):
                app.dy_status = "已取消播放"
                return
            if kind == "share" and (not isinstance(value, dict) or not _rows([value])):
                app.dy_status = "无法读取此分享视频"
                return
            url = value.get("url") if kind == "share" else value
            if not source._cdn(url, source.CDNS):
                app.dy_status = "视频地址不可用，请重试"
                return
            if kind == "share":
                base = next(reversed(self.history.values()), [])
                items = _rows([value] + base)
                self.share_draft = None
                app.dy_input, app.dy_link = False, ""
                self.history.clear()
                self._show(app, items, 1, "feed")
                index = 0
            else:
                index = next(i for i, row in enumerate(self.items) if row["id"] == self.play_id)
            app.dy_status = "正在打开播放器…"
            session = [_session_row(row) for row in self.items]
            session[index]["url"] = url
            app._start_feed("douyin", session, index, url, self.page, self.mode)
