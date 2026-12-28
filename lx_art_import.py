"""Read LX's local library tags, timed text and already cached artwork only."""
import base64
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import stat
import struct
from urllib.parse import urlsplit
import zlib


_MAX_IMAGE = 1 << 20
_INDEX = 368
_BLOCK = 8192
_MASK = 0xffffffff
_HOSTS = {"img1.kuwo.cn", "img1.kwcdn.kuwo.cn"}


def _local(path, folder=False):
    info = path.lstat()
    # In particular, do not follow a Windows junction into another profile.
    if (getattr(info, "st_file_attributes", 0) & 0x400
            or not (stat.S_ISDIR if folder else stat.S_ISREG)(info.st_mode)):
        raise ValueError
    return path


def _key(value):
    if (not isinstance(value, str) or not value.isascii() or len(value) > 912
            or re.search(r"[\x00-\x20\x7f\\#]", value)):
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if (parts.scheme in ("http", "https") and parts.netloc in _HOSTS
            and parts.path.lower().endswith((".jpg", ".png"))):
        return b"1/0/" + value.encode("ascii")
    return None


def _bucket_hash(key):
    """Chromium blockfile PersistentHash for ASCII cache keys."""
    h = len(key)
    end = len(key) & ~3
    for a, b in struct.iter_unpack("<HH", key[:end]):
        h = (h + a) & _MASK
        h = ((h << 16) ^ (b << 11) ^ h) & _MASK
        h = (h + (h >> 11)) & _MASK
    tail = key[end:]
    if tail:
        h = (h + int.from_bytes(tail[:2], "little")) & _MASK
        if len(tail) == 3:
            h = (h ^ (h << 16) ^ (tail[2] << 18)) & _MASK
            h = (h + (h >> 11)) & _MASK
        elif len(tail) == 2:
            h = (h ^ (h << 11)) & _MASK
            h = (h + (h >> 17)) & _MASK
        else:
            h = (h ^ (h << 10)) & _MASK
            h = (h + (h >> 1)) & _MASK
    for left, right in ((3, 5), (4, 17), (25, 6)):
        h = (h ^ (h << left)) & _MASK
        h = (h + (h >> right)) & _MASK
    return h


def _block(cache, address, size):
    kind = (address >> 28) & 7
    if not address & 0x80000000 or address & 0x0c000000 or kind not in (2, 3, 4):
        raise ValueError
    unit = {2: 256, 3: 1024, 4: 4096}[kind]
    blocks = 1 + ((address >> 24) & 3)
    number, start = (address >> 16) & 255, address & 65535
    if not 0 < size <= blocks * unit:
        raise ValueError
    with _local(cache / f"data_{number}").open("rb") as f:
        magic, version, ident, _, width, _, capacity = struct.unpack("<IIHHIII", f.read(24))
        if ((magic, version, ident, width) != (0xc104cac3, 0x20000, number, unit)
                or start + blocks > capacity):
            raise ValueError
        f.seek(_BLOCK + start*unit)
        data = f.read(size)
        if len(data) != size:
            raise ValueError
        return data


def _image(cache, entry):
    # Stream 0 contains HTTP response information. Only follow stream 1 after
    # the cache key, successful status, image MIME and byte count all agree.
    hlen, length = struct.unpack_from("<II", entry, 40)
    head, body = struct.unpack_from("<II", entry, 56)
    if not 12 <= length <= _MAX_IMAGE:
        return ""
    header = _block(cache, head, hlen).lower()
    mime = re.search(rb"\0content-type:[ \t]*image/(jpeg|png)[ \t]*\0", header)
    if not mime or not re.search(rb"http/[12][.0-9]* 200(?: |\0)", header):
        return ""
    counts = re.findall(rb"\0content-length:[ \t]*([^\0]*)", header)
    if counts and counts != [str(length).encode("ascii")]:
        return ""
    if body >> 28 == 8:
        path = _local(cache / f"f_{body & 0xfffffff:06x}")
        if path.stat().st_size != length:
            return ""
        with path.open("rb") as f:
            data = f.read(length+1)
    else:
        data = _block(cache, body, length)
    if len(data) != length:
        return ""
    encodings = re.findall(rb"\0content-encoding:[ \t]*([^\0]*)", header)
    if encodings == [b"gzip"]:
        # Chromium keeps the compressed HTTP entity. Cap inflated data too
        # and require a complete, checksummed single member.
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        data = decoder.decompress(data, _MAX_IMAGE+1)
        if not decoder.eof or decoder.unused_data or len(data) > _MAX_IMAGE:
            return ""
    elif encodings not in ([], [b"identity"]):
        return ""
    if mime[1] == b"jpeg":
        valid = data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9")
    else:
        valid = (data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
                 and data.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82"))
    return base64.b64encode(data).decode("ascii") if valid else ""


def _cached(cache, key):
    # Use just the indexed chain for this particular image. Never enumerate
    # external bodies, scan free blocks, or infer a match from a path suffix.
    hashed = _bucket_hash(key)
    with _local(cache / "index").open("rb") as f:
        header = f.read(32)
        if struct.unpack_from("<II", header) != (0xc103cac3, 0x30000):
            return ""
        slots, = struct.unpack_from("<I", header, 28)
        if not 0 < slots <= 1 << 24 or slots & (slots-1):
            return ""
        if f.seek(0, 2) != _INDEX + 4*slots:
            return ""
        f.seek(_INDEX + 4*(hashed % slots))
        address, = struct.unpack("<I", f.read(4))
    seen = set()
    while address and address not in seen and len(seen) < 64 and address >> 28 == 10:
        seen.add(address)
        entry = _block(cache, address, 96)
        stored, following = struct.unpack_from("<II", entry)
        state, = struct.unpack_from("<I", entry, 20)
        keylen, external = struct.unpack_from("<II", entry, 32)
        if stored == hashed and not state and not external and keylen == len(key):
            record = _block(cache, address, 96+keylen)
            if record[:96] == entry and record[96:] == key:
                return _image(cache, entry)
        address = following
    return ""


def _caches(root):
    try:
        for part in _local(root / "Partitions", True).iterdir():
            try:
                parent = _local(_local(part, True) / "Cache", True)
                yield _local(parent / "Cache_Data", True)
            except (OSError, ValueError):
                continue
    except (OSError, ValueError):
        return


def _cover(caches, key):
    if key:
        for cache in caches:
            try:
                data = _cached(cache, key)
                if data:
                    return data
            except (OSError, ValueError, struct.error, zlib.error):
                continue
    return ""


def _lyrics(text):
    if not isinstance(text, (str, bytes)) or len(text) > 256 << 10:
        return ""
    try:
        return base64.b64decode(text, validate=True).decode("utf-8-sig")
    except (ValueError, UnicodeError):
        return ""


def read_library(root: Path) -> list[dict]:
    """Read local rows only. All cache misses produce an empty cover string."""
    root = _local(Path(root).absolute(), True)
    db = _local(_local(root / "LxDatas", True) / "lx.data.db")
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro", uri=True, timeout=2)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        rows = conn.execute("""
            SELECT m.id, m.name, m.singer,
                   CASE WHEN json_valid(m.meta) THEN json_extract(m.meta, '$.picUrl') END,
                   l.text
              FROM my_list_music_info AS m
              LEFT JOIN lyric AS l ON l.id=m.id AND l.type='lyric'
             ORDER BY m.rowid
        """).fetchall()
    caches = tuple(_caches(root))
    pictures, result = {}, []
    for _, title, artist, url, text in rows:
        key = _key(url)
        if key not in pictures:
            pictures[key] = _cover(caches, key)
        result.append(dict(title=title if isinstance(title, str) else "",
                           artist=artist if isinstance(artist, str) else "",
                           lrc=_lyrics(text), cover=pictures[key]))
    return result
