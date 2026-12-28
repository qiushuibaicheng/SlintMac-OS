"""Read a small, offline LX metadata catalog. Contains no script or playback URL."""
from dataclasses import dataclass, field, replace
import base64
import functools
import hashlib
import json
import os
import stat
import unicodedata

CATALOG = "/var/lib/slint-music/lx.json"
MAX_CATALOG = 24 << 20
THUMB = 64
_THUMB_BYTES = THUMB * THUMB * 3


def key(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def _text(value):
    if not isinstance(value, str) or "://" in value or len(value) > 180:
        return ""
    return " ".join("".join(c for c in value if not unicodedata.category(c).startswith("C")).split())


@dataclass(frozen=True)
class Entry:
    title: str
    artist: str
    lrc: str = field(default="", repr=False)
    cover: str = field(default="", repr=False)

    @property
    def label(self):
        return self.artist + " - " + self.title

    @functools.cached_property
    def _path(self):
        digest = hashlib.sha256(self.cover.encode("utf8", "surrogatepass")).hexdigest()
        return os.path.join(os.path.dirname(CATALOG), digest + ".rgb")

    def _cached(self, small):
        if not self.cover:
            return b""
        from music_art import SIZE
        full = SIZE * SIZE * 3
        try:
            fd = os.open(self._path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb", buffering=0) as f:
                st = os.fstat(fd)
                if (stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_nlink == 1
                        and not st.st_mode & 0o077 and st.st_size == full + _THUMB_BYTES):
                    length = _THUMB_BYTES if small else full
                    data = os.pread(fd, length, 0 if small else _THUMB_BYTES)
                    if len(data) == length:
                        return data
        except (OSError, AttributeError):
            pass
        return b""

    def artwork(self, cancelled):
        if cancelled():
            return b""
        return self._cached(False) or self._decode(cancelled)

    def _decode(self, cancelled):
        if not self.cover or cancelled() or not hasattr(os, "memfd_create"):
            return b""
        import music_art
        try:
            raw = base64.b64decode(self.cover, validate=True)
            ext = "jpg" if raw.startswith(b"\xff\xd8\xff") else "png" if raw.startswith(b"\x89PNG\r\n\x1a\n") else ""
            if ext and len(raw) <= 1 << 20:
                with os.fdopen(os.memfd_create("album", os.MFD_CLOEXEC), "wb") as mem:
                    mem.write(raw)
                    mem.flush()
                    with open(f"/proc/self/fd/{mem.fileno()}", "rb") as image:
                        return music_art.picture(image.fileno(), ext, cancelled)
        except (OSError, ValueError):
            pass
        return b""


def entries(rows):
    if not isinstance(rows, list):
        return ()
    result = []
    for item in rows[:1000]:
        if not isinstance(item, dict):
            continue
        title, artist = _text(item.get("title")), _text(item.get("artist"))
        if not title or not artist:
            continue
        lrc, cover = item.get("lrc"), item.get("cover")
        result.append(Entry(title, artist,
                            lrc if isinstance(lrc,str) and len(lrc) <= 131072 else "",
                            cover if isinstance(cover,str) and len(cover) <= 1398104 else ""))
    return tuple(result)


@functools.lru_cache(maxsize=1)
def saved():
    try:
        fd = os.open(CATALOG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as f:
            st = os.fstat(f.fileno())
            if (not stat.S_ISREG(st.st_mode) or st.st_uid or st.st_nlink != 1
                    or st.st_mode & 0o077 or not 0 < st.st_size <= MAX_CATALOG):
                return ()
            return entries(json.loads(f.read(MAX_CATALOG+1)))
    except (OSError,ValueError,AttributeError,RecursionError):
        return ()


def _unique(mapping, label, i):
    k = key(label)
    if mapping.setdefault(k, i) != i:
        mapping[k] = -1  # repeated or ambiguous names never select an arbitrary song


class Directory:
    def __init__(self, tracks, data=None):
        from music_search import Index
        self.entries = saved() if data is None else data
        self.titles = tuple(e.label for e in self.entries)
        # Only tiny, ready-to-display tiles are kept in memory. Never run
        # decoders while searching, paging or painting rows on the UI thread.
        self.thumbs = tuple(e._cached(True) if i < 32 else b""
                            for i,e in enumerate(self.entries))
        self.pairs, self.names = {}, {}
        for i, e in enumerate(self.entries):
            _unique(self.pairs, e.label, i)
            _unique(self.pairs, e.title + "-" + e.artist, i)
            _unique(self.names, e.title, i)
        self.matches = tuple(self.find(t) for t in tracks)
        back = [-1]*len(self.entries)
        for i,r in enumerate(self.matches):
            if r >= 0 and back[r] == -1:
                back[r] = i
        self.audio = tuple(back)
        aliases = tuple(self.titles[i] if i >= 0 else "" for i in self.matches)
        self.local = Index(tracks, aliases)
        self.lx = Index(self.titles)

    def find(self, filename, title="", artist=""):
        if title and artist:
            return self.pairs.get(key(artist+"-"+title),-1)
        name = key(filename)
        i = self.pairs.get(name, self.names.get(name,-1))
        if i < 0 and title:
            i = self.names.get(key(title),-1)
        if i >= 0:
            e = self.entries[i]
            if (title and key(title) != key(e.title)) or (artist and key(artist) != key(e.artist)):
                return -1
        return i

    def supplement(self, art, name, cancelled):
        import music_art
        i = self.find(name,art.title,art.artist)
        if i < 0 or cancelled():
            return art
        e = self.entries[i]
        return replace(art, title=art.title or e.title, artist=art.artist or e.artist,
                       lyrics=art.lyrics or music_art.parse_lrc(e.lrc),
                       cover=art.cover or e.artwork(cancelled))


def prepare_covers():
    """Explicit install step, not a scheduled task. Never decode in the root process."""
    import tempfile
    from music_art import SIZE
    assert SIZE % THUMB == 0
    # Bound this optional derivative cache to 32 pictures even in larger libraries.
    done = 0
    for e in saved()[:32]:
        if e._cached(True):
            continue
        rgb = e._decode(lambda: False)
        if len(rgb) != SIZE * SIZE * 3:
            continue
        step = SIZE // THUMB
        small = bytearray(_THUMB_BYTES)
        for i, y in enumerate(range(step//2, SIZE, step)):
            start = 3 * (y * SIZE + step//2)
            for c in range(3):
                small[i*3*THUMB+c:(i+1)*3*THUMB:3] = rgb[start+c:start+c+SIZE*3:step*3]
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(CATALOG))
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(small)
                f.write(rgb)
            os.replace(tmp, e._path)
            done += 1
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    return done


if __name__ == "__main__":
    print("New covers", prepare_covers())
