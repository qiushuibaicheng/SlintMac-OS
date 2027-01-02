"""Optional cover from a completed catalogue search. No search or media API.

The volatile index is private to the two catalogue readers and the art worker.
Search rows, scripts, favorites and player snapshots never carry these locations.
"""
from collections import OrderedDict
from dataclasses import replace
import os
import re
import threading
import time
import unicodedata

import music_library as lib


_MAX_ENTRIES = 256
_TTL = 600
_MAX_IMAGE = 1 << 20
_index = OrderedDict()
_lock = threading.Lock()
_slot = threading.BoundedSemaphore(1)
_AGENT = "SlintMacMusic/1.0 (album artwork)"
# Entire URLs must match. No host suffix matching, ports, escapes, query,
# fragments, relative names, image-size rewrites or constructed locations.
_IMAGES = {
    "apple": re.compile(r"https://is[1-5]-ssl\.mzstatic\.com/image/thumb/Music[0-9]{0,3}/"
                        r"(?:[a-zA-Z0-9_-]{1,128}(?:\.(?:jpe?g|png))?/){1,10}100x100bb\.(?:jpg|png)"),
    "wy": re.compile(r"https://p[1-4]\.music\.126\.net/[a-zA-Z0-9_-]{4,96}={0,2}/"
                     r"[0-9]{1,24}\.(?:jpg|png)"),
    "kw": re.compile(r"https://img1\.(?:kwcdn\.)?kuwo\.cn/star/albumcover/[1-9][0-9]{1,3}/"
                     r"(?:[a-zA-Z0-9_-]{1,32}/){0,6}[a-zA-Z0-9_-]{1,128}\.(?:jpg|png)"),
}


def _text(value):
    if (not isinstance(value, str) or not value.isprintable() or len(value) > 160
            or "://" in value or value.startswith("//")):
        return ""
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _key(details):
    if not isinstance(details, tuple) or len(details) != 4:
        return None
    duration = details[3]
    if type(duration) is not int or not 0 < duration <= 86400:
        return None
    labels = tuple(map(_text, details[:3]))
    if all(labels):
        return labels + (duration,)


def remember(source, details, url):
    """Called only on the catalogue worker. Collisions disable this key."""
    if (not isinstance(url, str) or len(url) > 768 or source not in _IMAGES
            or not _IMAGES[source].fullmatch(url)):
        return
    key = _key(details)
    if not key:
        return
    with _lock:
        now = time.monotonic()
        old = _index.pop(key, None)
        if old and old[0] > now and old[1] != url:
            url = None  # retain an ambiguity marker until this entry expires
        _index[key] = now + _TTL, url
        while _index and (len(_index) > _MAX_ENTRIES or next(iter(_index.values()))[0] <= now):
            _index.popitem(last=False)


def _lookup(key):
    with _lock:
        entry = _index.get(key)
        if entry and entry[0] > time.monotonic():
            return entry[1]
        _index.pop(key, None)


def _download(url, cancelled, deadline, *, album=False):
    if not isinstance(url, str) or len(url) > 768 or not any(p.fullmatch(url) for p in _IMAGES.values()):
        return
    # Only the exact NetEase album CDN, after validation. A full poster can
    # be many MiB. Never accept arbitrary arguments from a response or script.
    sized = album and bool(_IMAGES["wy"].fullmatch(url))
    target = lib.web_url(url + ("?param=600y600" if sized else ""))
    ips = lib._resolve(target, cancelled, deadline)
    if not ips or any(lib._address(ip, True) != "public" for ip in ips):
        return
    ip = min(ips, key=lambda a: a.version)
    lib._check(cancelled, deadline)
    png = target.path.endswith(".png")
    mime = "image/png" if png else "image/jpeg"
    magic = b"\x89PNG\r\n\x1a\n" if png else b"\xff\xd8\xff"
    end = b"IEND\xaeB\x60\x82" if png else b"\xff\xd9"
    with lib._response(target, str(ip), cancelled, deadline, timeout=.9,
                       user_agent=_AGENT, headers={"Accept": mime}) as (r, _):
        actual = r.getheader("Content-Type", "").split(";")[0].strip().lower()
        if (r.status != 200 or r.getheader("Content-Range") is not None
                or actual not in (("image/jpeg","image/jpg","image/png") if album else (mime,))
                or r.getheader("Content-Encoding", "identity").lower() != "identity"):
            return
        length = r.getheader("Content-Length")
        transfer = r.getheader("Transfer-Encoding", "").lower()
        if transfer not in ("", "chunked") or length is not None and (
                transfer or not re.fullmatch("[1-9][0-9]{0,7}", length) or int(length) > _MAX_IMAGE):
            return
        data = bytearray()
        if album:
            # Some album images are PNG with a .jpg suffix and image/jpg
            # MIME. Only allow the two safe picture signatures here.
            while len(data)<3:
                lib._check(cancelled,deadline)
                chunk=r.read1(3-len(data))
                if not chunk:
                    return
                data.extend(chunk)
            if data==b"\x89PN":
                png=True
                magic,end=b"\x89PNG\r\n\x1a\n",b"IEND\xaeB\x60\x82"
            elif data==b"\xff\xd8\xff":
                png=False
                magic,end=b"\xff\xd8\xff",b"\xff\xd9"
            else:
                return
        while len(data) <= _MAX_IMAGE:
            lib._check(cancelled, deadline)
            # Reject mislabeled sound/video after a few bytes, before reading a body.
            count = len(magic) - len(data) if len(data) < len(magic) else 65536
            block = r.read1(min(count, _MAX_IMAGE + 1 - len(data)))
            if not block:
                if ((length is None or int(length) == len(data))
                        and data.startswith(magic) and data.endswith(end)):
                    return data, "png" if png else "jpg"
                return
            data.extend(block)
            if len(data) <= len(magic) and not magic.startswith(data):
                return


def _decode(data, ext, cancelled):
    import music_art
    with os.fdopen(os.memfd_create("album-cover", os.MFD_CLOEXEC), "wb") as mem:
        mem.write(data)
        mem.flush()
        with open(f"/proc/self/fd/{mem.fileno()}", "rb", buffering=0) as image:
            return music_art.picture(image.fileno(), ext, cancelled)


def supplement(art, track, cancelled):
    """Run on the existing single art worker, only after audio has started."""
    if art.cover or not isinstance(track, lib.RemoteTrack) or cancelled():
        return art
    key = _key(track.details)
    if (not key or art.artist and _text(art.artist) != key[0]
            or art.title and _text(art.title) != key[1]):
        return art
    url = _lookup(key)
    if not url or not _slot.acquire(blocking=False):
        return art
    deadline = time.monotonic() + 4

    def stale():
        return cancelled() or time.monotonic() >= deadline or _lookup(key) != url
    try:
        if stale():
            return art
        picture = _download(url, stale, deadline - 1)
        if picture and not stale():
            cover = _decode(*picture, stale)
            if cover and not stale():
                return replace(art, cover=cover)
    except Exception:
        pass  # Do not relay locations, diagnostics or network errors to the UI.
    finally:
        _slot.release()
    return art
