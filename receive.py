"""Slint-side coordinator for the optional, time-limited phone inbox."""
import contextlib
import heapq
import math
import os
import queue
import socket
import stat
import subprocess
import threading
import time
import unicodedata

import inbox
import native_session


_APPS = {ext: app for app, extensions in (
    ("photos", "jpg jpeg png gif webp heic heif avif"),
    ("music", "mp3 m4a aac wav flac ogg opus"),
    ("video", "mp4 mov m4v webm mkv avi"),
    ("editor", "txt"),
) for ext in extensions.split()}


def _size(length):
    if length < 1024:
        return f"{length} B"
    if length < 1024 * 1024:
        return f"{length / 1024:.1f} KB"
    return f"{length / (1024 * 1024):.1f} MB"


@contextlib.contextmanager
def _folder():
    # Slint runs as root. Never follow a user-controlled directory symlink
    # or create any missing directories as root.
    path = native_session.INBOX
    if os.name == "nt":  # Offline development on Windows
        if path.resolve(strict=True) != path:
            raise PermissionError()
        yield path
        return
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            nxt = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = nxt
        yield fd
    finally:
        os.close(fd)


def _rows(entries):
    for entry in entries:
        name = entry.name
        if name.startswith(".") or any(unicodedata.category(c).startswith("C") for c in name):
            continue
        try:
            # Windows DirEntry.stat always reports inode 0.
            info = os.lstat(entry.path) if os.name == "nt" else entry.stat(follow_symlinks=False)
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode):
            ext = name.rpartition(".")[2].lower() if "." in name else ""
            # Source scripts are opaque uploads. Never pass one to a preview or app.
            if ext == "js":
                detail = "JS 音源脚本   ·   请在「音乐」中手动导入"
            else:
                detail = _size(info.st_size) + ("   ·   同名歌曲自动匹配歌词" if ext == "lrc" else "")
            yield info.st_mtime_ns, name, detail, _APPS.get(ext, "files"), info.st_ino


def _scan(events, serial):
    rows = []
    try:
        with _folder() as folder, os.scandir(folder) as entries:
            rows = heapq.nlargest(5, _rows(entries))
    except FileNotFoundError:
        pass  # Created by the unprivileged worker on first receive.
    except OSError:
        rows = None
    events.put((serial, "rows", rows))


def _qr(url, *, compact=False):
    # Inbox tokens use v5. Short music links usually fit v2. At scale 1.8
    # the 220px music view maps each of its 33 cells to exactly 12 pixels.
    version = 2 if compact else 5
    result = subprocess.run(
        ["/usr/bin/qrencode", "-t", "ASCII", "-v", str(version), "-l", "M", "-s", "1", "-m", "4", "-o", "-"],
        input=url.encode("ascii"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        check=True, timeout=3)
    lines = result.stdout.splitlines()
    side = len(lines)
    # qrencode may raise the version for longer IPs. Never accept arbitrary sizes.
    if side not in ((33,37,41,45) if compact else (45,)) or any(len(line) != side * 2 for line in lines):
        raise ValueError("Invalid QR dimensions")
    scale = 12 if compact else 8
    pixels = bytearray()
    for line in lines:
        row = bytearray()
        for i in range(0, len(line), 2):
            cell = line[i:i + 2]
            if cell not in (b"  ", b"##", b"XX"):
                raise ValueError("Invalid QR data")
            # RK3528 uses pure black as the transparent key over live wallpaper.
            # Keep QR modules opaque even when fb0 itself looks correct.
            row.extend((b"\xff" if cell == b"  " else b"\x10") * (scale * 3))
        pixels.extend(row * scale)
    return memoryview(pixels).cast("B", shape=[side * scale, side * scale, 3])


def _prepare(ip, url, cancel, notify):
    # No Slint objects here. Probe only the same local interface we bind to.
    # Never send the token to a potentially unrelated process on the port.
    try:
        image = _qr(url)
    except (OSError, ValueError, subprocess.SubprocessError):
        notify("error", "无法生成二维码，请检查 qrencode")
        return
    for _ in range(30):
        if cancel.is_set():
            return
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(.15)
                sock.bind((ip, 0))
                sock.connect((ip, inbox.PORT))
        except OSError:
            cancel.wait(.08)
        else:
            notify("ready", image)
            return
    notify("error", "收件服务启动超时，请重新开启")


def _address(w, mode):
    # The worker verifies these UI snapshots against the live interface before bind.
    if mode not in ("lan", "wg") or w.ip_text == w.wg_ip_text:
        return ""
    try:
        return inbox._address(w.wg_ip_text if mode == "wg" else w.ip_text)
    except (TypeError, ValueError):
        return ""


class Receive:
    """Calls touching the window, including poll() and tick(), run on the UI thread."""

    def __init__(self, slint_module):
        self._slint = slint_module
        self._events = queue.SimpleQueue()
        self._session = self._request = None
        self._cancel = threading.Event()
        self._visible = self._scanning = self._rescan = False
        self._generation = self._scan_id = 0
        self._next_start = self._next_scan = self._deadline = 0
        self._items = []

    def _refresh(self):
        if self._scanning:
            self._rescan = True
            return
        self._scan_id += 1
        self._scanning = True
        self._next_scan = time.monotonic() + 5
        threading.Thread(target=_scan, args=(self._events, self._scan_id), daemon=True).start()

    def _reset(self, w=None, hint=""):
        self._generation += 1
        self._cancel.set()
        if self._session is not None:
            self._session.close()
            # close() is asynchronous. Avoid racing the outgoing worker.
            self._next_start = time.monotonic() + .25
        self._session = self._request = None
        self._deadline = 0
        if w is not None:
            w.receive_live = w.receive_pending = False
            w.receive_seconds = 0
            w.receive_qr = self._slint.Image()
            w.receive_hint = hint

    def close(self):
        self._reset()
        self._visible = False
        self._scan_id += 1
        self._scanning = self._rescan = False
        self._items = []

    def _on_page(self, w):
        visible = w.active_tab == 6
        if self._visible != visible:
            if not visible:
                self.close()
            self._visible = visible
            self._reset(w)
            w.receive_names, w.receive_sizes, w.receive_ids = (self._slint.ListModel([]) for _ in range(3))
            if visible:
                self._refresh()
        return visible

    def action(self, w, act):
        if not self._on_page(w):
            return
        if act == "refresh":
            self._refresh()
        elif act == "stop":
            self._reset(w)
        elif act in ("lan", "wg"):
            ip = _address(w, act)
            if not ip:
                self._reset(w, "请先连接 WireGuard" if act == "wg" else "请先连接局域网")
            elif self._request != (act, ip):
                self._reset(w)
                self._request = act, ip
                w.receive_pending = True
                self._begin(w)

    def _begin(self, w):
        if time.monotonic() < self._next_start:
            return
        mode, ip = self._request
        if ip != _address(w, mode):
            return self._reset(w, "网络已切换，请重新开启接收")
        events, generation = self._events, self._generation

        def notify(kind, value):
            events.put((generation, kind, value))

        self._deadline = time.monotonic() + inbox.DURATION
        self._cancel = threading.Event()
        try:
            self._session = inbox.start(ip, notify, mode=mode)
            threading.Thread(target=_prepare, args=(ip, self._session.url, self._cancel, notify),
                             daemon=True).start()
        except (OSError, RuntimeError, ValueError):
            self._reset(w, "收件服务不可用，请检查网络")

    def _show_rows(self, w, rows):
        self._scanning = False
        if rows is None:
            w.receive_hint = "收件箱不可用，请检查目录权限"
            rows = []
        if rows != self._items:
            self._items = rows
            w.receive_sizes = self._slint.ListModel([r[2] for r in rows])
            w.receive_ids = self._slint.ListModel([r[3] for r in rows])
            w.receive_names = self._slint.ListModel([r[1] for r in rows])
        if self._rescan:
            self._rescan = False
            self._refresh()

    def poll(self, w):
        if not self._on_page(w):
            return
        if self._request and not self._session:
            self._begin(w)
        for _ in range(32):
            try:
                serial, kind, value = self._events.get_nowait()
            except queue.Empty:
                break
            if kind == "rows":
                if serial == self._scan_id:
                    self._show_rows(w, value)
            elif serial != self._generation:
                continue
            elif kind == "received":
                self._refresh()  # Re-scan trusted directory, ignore untrusted event path.
            elif kind == "ready":
                self.tick(w)
                if self._session:
                    try:
                        w.receive_qr = self._slint.Image.load_from_array(value)
                    except Exception:
                        self._reset(w, "无法显示二维码")
                        continue
                    w.receive_pending = False
                    w.receive_live = True
            elif kind in ("expired", "error"):
                self._reset(w, value if kind == "error" else "")
                self._refresh()

    def tick(self, w):
        if not self._on_page(w):
            return
        if time.monotonic() >= self._next_scan:
            self._refresh()
        if self._session:
            mode, ip = self._request
            left = math.ceil(self._deadline - time.monotonic())
            if left <= 0:
                self._reset(w)
            elif ip != _address(w, mode):
                self._reset(w, "网络已切换，请重新开启接收")
            else:
                w.receive_seconds = left

    def select(self, i):
        fallback = ("files", None)
        if not isinstance(i, int) or not 0 <= i < len(self._items):
            return fallback
        stamp, name, _, app, inode = self._items[i]
        if app != "files":
            try:
                path = native_session.validate_path(app, native_session.INBOX / name)
                info = path.lstat()
                if stat.S_ISREG(info.st_mode) and (stamp, inode) == (info.st_mtime_ns, info.st_ino):
                    return app, str(path)
            except (OSError, ValueError):
                pass
        return fallback
