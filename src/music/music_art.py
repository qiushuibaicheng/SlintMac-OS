"""Optional metadata for the pinned, currently playing file. No path or URL API."""
from dataclasses import dataclass, field, replace
from itertools import product
import json
import os
import re
import select
import stat
import subprocess
import time
import unicodedata


SIZE = 768
_RGB = SIZE * SIZE * 3
_TAGS = 256 << 10
_FORMATS = dict(mp3="mp3", m4a="mov", aac="aac", wav="wav", flac="flac", ogg="ogg", opus="ogg")
_PICTURES = {"jpg": "mjpeg", "jpeg": "mjpeg", "png": "png", "webp": "webp"}
_MAX_PICTURE = 8 << 20
_PREVIEW_LIMIT = 2 << 20
_STAMP = re.compile(r"\[(\d{1,3}):([0-5]\d)(?:[.:](\d{1,3}))?\]")
_OFFSET = re.compile(r"\[offset:\s*([+-]?\d{1,6})\s*\]", re.I)
_WORD = re.compile(r"<(\d{1,3}):([0-5]\d)(?:[.:](\d{1,3}))?>")
_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": "/nonexistent",
        "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}


@dataclass(frozen=True)
class Art:
    title: str = ""
    artist: str = ""
    cover: bytes = field(default=b"", repr=False)  # SIZE x SIZE x RGB24, or empty
    lyrics: tuple = field(default=(), repr=False)  # (seconds, plain text)
    genre: str = ""
    plain: tuple = field(default=(), repr=False)


def _text(value, limit=160):
    if not isinstance(value, str):
        return ""
    text = "".join(c for c in " ".join(value.split())
                   if not unicodedata.category(c).startswith("C")).strip()
    if "://" in text or text.lower().startswith(("data:", "file:")):
        return ""
    return text[:limit]


def merge(primary, fallback):
    """Fill blanks only. A conflicting recording must not inherit another's art."""
    from music_catalog import key
    if any(a and b and key(a) != key(b) for a, b in
           ((primary.title, fallback.title), (primary.artist, fallback.artist))):
        return primary
    return Art(primary.title or fallback.title, primary.artist or fallback.artist,
               primary.cover or fallback.cover, primary.lyrics or fallback.lyrics,
               primary.genre or fallback.genre, primary.plain or fallback.plain)


def describe(art, track):
    """Use structured fields from this selection, never re-split a display label."""
    details = getattr(track, "details", ())
    if isinstance(details, tuple) and len(details) == 4:
        artist, title = map(_text, details[:2])
        if title:
            return merge(art, Art(title, artist))
    return art


class TimedLine(str):
    """Ordinary display text plus (codepoint index, absolute milliseconds)."""
    __slots__ = ("marks",)

    def __new__(cls, text, marks=()):
        value = super().__new__(cls, text)
        value.marks = tuple(marks)
        return value


def _stamp_ms(match):
    return (int(match[1])*60 + int(match[2]))*1000 + int((match[3] or "").ljust(3, "0"))


def _lrc_words(value, origin):
    """Keep relative timings until all repeated stamps and offsets are known."""
    if not isinstance(value, str) or len(value) > 4096:
        return None
    # Catalogue rows can contain a second line timestamp inside the text.
    # A conflicting copy must not replace the provider's line time.
    prefix = _STAMP.match(value)
    if prefix:
        value = value[prefix.end():]
    raw = _WORD.sub("", value)
    text = _text(raw, 241)
    if not text:
        return None
    if (raw == value or len(text) > 240 or "<" in raw or ">" in raw
            or prefix and _stamp_ms(prefix) != origin):
        return text[:240], ()
    # _text collapses spaces and removes controls. Count non-space codepoints
    # in each input segment once, and map into the final displayed string.
    positions = [i for i, char in enumerate(text) if not char.isspace()] + [len(text)]
    marks = []
    start = visible = 0
    for match in _WORD.finditer(value):
        visible += sum(not c.isspace() and not unicodedata.category(c).startswith("C")
                       for c in value[start:match.start()])
        start = match.end()
        index, delta = positions[visible], _stamp_ms(match) - origin
        if not 0 <= delta <= 120_000 or (marks and (index <= marks[-1][0] or delta <= marks[-1][1])):
            return text, ()
        marks.append((index, delta))
    return text, tuple(marks)


def _timed_rows(rows, offset=0):
    stamps = sorted(rows)
    result = []
    budget = 16_384  # Repeated line stamps must not multiply memory without bound.
    for i, stamp in enumerate(stamps):
        text, marks = rows[stamp]
        base = stamp - offset
        if marks and len(marks) <= budget:
            index, delta = marks[-1]
            # A closing mark can coincide with the next line, a new word cannot.
            end = stamp + delta
            fits = (i + 1 == len(stamps) or end < stamps[i+1]
                    or end == stamps[i+1] and index == len(text))
            # A positive offset can clamp several distinct timestamps to zero.
            collapsed = len(marks) > 1 and base + marks[1][1] <= 0
            if fits and not collapsed:
                text = TimedLine(text, ((pos, max(0, base + dt)) for pos, dt in marks))
                budget -= len(marks)
        result.append((max(0, base)/1000, text))
    return tuple(result)


def parse_lrc(text):
    """Return time-ordered LRC lines. A positive LRC offset advances the words."""
    if not isinstance(text, str) or not text or len(text) > 128 << 10:
        return ()
    rows, offset = {}, 0
    for line in text.lstrip("\ufeff").splitlines():
        line = line.strip()
        if not line.startswith("[") or len(line) > 4096:
            continue
        if tag := _OFFSET.fullmatch(line):
            offset = int(tag[1])
            continue
        pos, stamps = 0, []
        while (m := _STAMP.match(line, pos)):
            stamps.append(_stamp_ms(m))
            pos = m.end()
            while pos < len(line) and line[pos].isspace():
                pos += 1
        if not stamps:
            continue
        words = _lrc_words(line[pos:], min(stamps))
        if not words:
            continue
        for stamp in stamps:
            if len(rows) >= 1500:
                break
            rows.setdefault(stamp, words)
    return _timed_rows(rows, offset)


def _command(ext, picture=None):
    if ext in _PICTURES:
        fmt, picture = "image2pipe", 0
    else:
        fmt = _FORMATS[ext]
    cmd = [
        "/usr/bin/unshare", "--net", "--",
        "/usr/bin/setpriv", "--reuid=mac", "--regid=mac", "--clear-groups",
        "--no-new-privs", "--bounding-set=-all", "--pdeathsig", "KILL",
        "/usr/bin/prlimit", "--as=1073741824", "--cpu=3", "--core=0", "--nofile=64", "--",
        "/usr/bin/ffprobe" if picture is None else "/usr/bin/ffmpeg",
        "-v", "error", "-max_alloc", "67108864", "-threads", "1",
        "-protocol_whitelist", "pipe", "-probesize", "1048576", "-analyzeduration", "250000",
        "-f", fmt,
    ]
    if fmt == "mov":
        cmd += ["-enable_drefs", "0", "-use_absolute_path", "0"]
    elif fmt == "image2pipe":
        cmd += ["-c:v", _PICTURES[ext]]
    if picture is None:
        return cmd + [
            "-show_entries", "format_tags:stream=index,codec_name,codec_type,width,height:"
            "stream_disposition=attached_pic:stream_tags", "-of", "json", "-i", "pipe:0",
        ]
    return cmd + [
        "-nostdin", "-max_pixels", "16000000", "-i", "pipe:0", "-map", f"0:{picture}",
        "-an", "-sn", "-dn", "-frames:v", "1", "-filter_threads", "1", "-threads", "1",
        "-vf", f"crop='min(iw,ih)':'min(iw,ih)',scale={SIZE}:{SIZE}:flags=bicubic,setsar=1",
        "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
    ]


def _checked_fd(fd, limit):
    import fcntl
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    info = os.fstat(fd)
    if (flags & (os.O_ACCMODE | os.O_PATH) != os.O_RDONLY or not stat.S_ISREG(info.st_mode)
            or not 0 < info.st_size <= limit):
        raise ValueError
    return info


def _reader(fd):
    info = _checked_fd(fd, 200 << 20)
    # dup() alone shares the mpv file offset. Reopen the already pinned inode
    # for each helper, before dropping privileges, and inherit it as stdin only.
    reader = open(f"/proc/self/fd/{fd}", "rb", buffering=0)
    if not os.path.samestat(info, os.fstat(reader.fileno())):
        reader.close()
        raise ValueError
    return reader


def _run(fd, command, limit, cancelled):
    """Bound both output and wall time, including a stalled demuxer."""
    if cancelled():
        return b""
    deadline = time.monotonic() + 4
    with _reader(fd) as reader, subprocess.Popen(
            command, stdin=reader, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            bufsize=0, cwd="/", env=_ENV, close_fds=True) as proc:
        try:
            data = bytearray()
            pipe = proc.stdout.fileno()
            while not cancelled() and time.monotonic() < deadline:
                if not select.select([pipe], [], [], .05)[0]:
                    continue
                chunk = os.read(pipe, min(65536, limit+1-len(data)))
                if not chunk:
                    return bytes(data) if proc.wait(timeout=.2) == 0 else b""
                data.extend(chunk)
                if len(data) > limit:
                    break
            return b""
        finally:
            if proc.poll() is None:
                proc.kill()


def _cover_score(stream, width, height):
    # APIC/PICTURE order is arbitrary. FFmpeg reports the picture type as a
    # comment, whereas some taggers only provide a free-form title.
    tags = stream.get("tags")
    labels = ({k.casefold(): _text(v).casefold() for k, v in tags.items()
               if k.casefold() in ("comment", "title")} if isinstance(tags, dict) else {})
    rank = 1
    for key in ("comment", "title"):
        label = labels.get(key, "")
        if re.search(r"\b(back|icon|artist|leaflet|logo|booklet|media)\b|封底|背面|图标", label):
            rank = 0
            break
        if re.search(r"\bfront\b|封面|正面", label):
            rank = 2
            break
    return rank, min(width, height, SIZE)


def _metadata(data):
    probe = json.loads(data)
    tags = {}
    picture, score = None, (-1, 0)

    def add_tags(source):
        for key, value in source.get("tags", {}).items():
            if isinstance(value, str) and value.strip():
                tags.setdefault(key.casefold().replace(" ", "").replace("_", ""), value)

    add_tags(probe.get("format", {}))
    for stream in probe.get("streams", []):
        if stream.get("codec_type") == "audio":
            add_tags(stream)
        elif (stream.get("codec_type") == "video"
              and stream.get("disposition", {}).get("attached_pic") == 1
              and stream.get("codec_name") in ("mjpeg", "png", "webp")):
            index, w, h = (stream.get(key) for key in ("index", "width", "height"))
            if (all(type(n) is int for n in (index, w, h)) and 0 <= index < 128
                    and 8 <= w <= 8192 and 8 <= h <= 8192 and w*h <= 16000000):
                candidate = _cover_score(stream, w, h)
                if candidate > score:
                    picture, score = index, candidate
    lyrics = ()
    for key, value in tags.items():
        # FFmpeg and tag editors use different names for the same text field.
        # Never invent timings for plain text, including USLT and lyrics tags.
        if (key in ("lrc", "lyrics", "syncedlyrics", "unsyncedlyrics", "uslt", "sylt")
                or key.startswith(("lyrics-", "lyrics:", "uslt:", "sylt:", "unsyncedlyrics-"))):
            lyrics = parse_lrc(value)
            if lyrics:
                break
    artist = _text(tags.get("artist")) or _text(tags.get("albumartist"))
    genre = _text(tags.get("genre"), 80) or _text(tags.get("style"), 80)
    return Art(_text(tags.get("title")), artist, lyrics=lyrics, genre=genre), picture


def _bare_wave(fd):
    # Canonical PCM with exactly a format chunk and a data chunk has no
    # metadata. Do not start ffprobe for this case. Tagged/extended files
    # (including any trailing bytes) still go through the isolated probe.
    size = _checked_fd(fd, 200 << 20).st_size
    head = os.pread(fd,44,0)
    return (len(head)==44 and head[:4]==b"RIFF" and head[8:16]==b"WAVEfmt "
            and head[16:22]==b"\x10\0\0\0\x01\0" and head[36:40]==b"data"
            and int.from_bytes(head[4:8],"little")+8==size
            and int.from_bytes(head[40:44],"little")+44==size)


def extract(fd, ext, cancelled=lambda: False, *, include_cover=True):
    """Borrow a verified read-only audio fd. Optional art never gates playback."""
    if type(fd) is not int or fd < 3 or not isinstance(ext, str) or ext not in _FORMATS:
        return Art()
    try:
        if cancelled() or (ext == "wav" and _bare_wave(fd)):
            return Art()
        meta = _run(fd, _command(ext), _TAGS, cancelled)
        if not meta or cancelled():
            return Art()
        art, picture = _metadata(meta)
    except (OSError, ValueError, TypeError, AttributeError, RecursionError, subprocess.SubprocessError):
        return Art()
    cover = b""
    if include_cover and picture is not None:
        try:
            frame = _run(fd, _command(ext, picture), _RGB, cancelled)
            if len(frame) == _RGB:
                cover = frame
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    if cancelled():
        return Art()
    return replace(art, cover=cover) if cover else art


def _prefix_size(fd, ext, available):
    """Only sample complete front tags, plus a short audio probe for the demuxer."""
    available = min(available, _PREVIEW_LIMIT)
    if ext in ("mp3", "aac"):
        head = os.pread(fd, 10, 0)
        if (len(head) != 10 or not head.startswith(b"ID3") or head[3] not in (2, 3, 4)
                or any(n > 127 for n in head[6:])):
            return 0
        from music_stream import _tag_offset
        end = _tag_offset(head)
    elif ext == "flac" and os.pread(fd, 4, 0) == b"fLaC":
        end = 4
        for _ in range(64):
            header = os.pread(fd, 4, end)
            if len(header) < 4:
                return 0
            end += 4 + int.from_bytes(header[1:], "big")
            if end > available:
                return 0
            if header[0] & 128:
                break
        else:
            return 0
    else:
        return 0  # Other containers may store tags at EOF.
    return min(available, end + 65536) if end + 4096 <= available else 0


def preview(fd, ext, cancelled):
    """Snapshot a tiny fixed prefix. Neither the live pipe nor a growing writer
    is ever handed to the isolated probe or image decoder.
    """
    if type(fd) is not int or fd < 3 or cancelled() or ext not in ("mp3", "aac", "flac"):
        return Art()
    try:
        from music_library import MAX_BYTES
        size = _prefix_size(fd, ext, _checked_fd(fd, MAX_BYTES).st_size)
        if not size or cancelled():
            return Art()
        with os.fdopen(os.memfd_create("music-tags", os.MFD_CLOEXEC), "wb", buffering=0) as tmp:
            offset = 0
            while offset < size:
                if cancelled():
                    return Art()
                chunk = os.pread(fd, min(65536, size - offset), offset)
                if not chunk or tmp.write(chunk) != len(chunk):
                    return Art()
                offset += len(chunk)
            with open(f"/proc/self/fd/{tmp.fileno()}", "rb", buffering=0) as pinned:
                return extract(pinned.fileno(), ext, cancelled)
    except (OSError, AttributeError, ImportError, ValueError):
        return Art()


def picture(fd, ext, cancelled=lambda: False) -> bytes:
    """Borrow a read-only JPEG/PNG/WebP fd, including a pinned anonymous file."""
    if type(fd) is not int or fd < 3 or not isinstance(ext, str) or cancelled():
        return b""
    ext = ext.removeprefix(".").lower()
    if ext not in _PICTURES:
        return b""
    import inbox
    try:
        _checked_fd(fd, _MAX_PICTURE)
        if inbox._matches(ext, os.pread(fd, 12, 0)):
            frame = _run(fd, _command(ext), _RGB, cancelled)
            if len(frame) == _RGB and not cancelled():
                return frame
    except (OSError, ValueError, ImportError, AttributeError, subprocess.SubprocessError):
        pass
    return b""


def _companion(folder, uid, name, ext, cancelled):
    import inbox
    from music_player import _pinned
    if len(name.encode()) + 1 + len(ext) > 240:
        return
    limit = inbox.MAX_LRC_BYTES if ext == "lrc" else _MAX_PICTURE
    # Probe only the exact stem. Mixed-case suffixes need at most 16 openat
    # calls per extension, without enumerating any unrelated filenames.
    for suffix in product(*zip(ext, ext.upper())):
        if cancelled():
            return
        try:
            with _pinned(folder, uid, name + "." + "".join(suffix), limit) as fd:
                if ext != "lrc":
                    # Skip a malformed lower-case sibling before incurring a
                    # decode. Still run at most one decoder per extension.
                    if not inbox._matches(ext, os.pread(fd, 12, 0)):
                        continue
                    return picture(fd, ext, cancelled)
                raw = os.pread(fd, limit + 1, 0)
                if len(raw) <= limit and b"\x00" not in raw:
                    return parse_lrc(raw.decode("utf-8-sig"))
                return
        except (OSError, ValueError):
            continue  # A rejected file must not shadow a safe mixed-case sibling.


def enrich(art: Art, name: str, cancelled=lambda: False) -> Art:
    """Fill missing fields from same-stem Inbox files on the existing art worker."""
    if (not isinstance(name, str) or not name or len(name) > 236 or name != name.strip()
            or (art.cover and art.lyrics) or cancelled()):
        return art
    import inbox
    from music_player import _folder
    from urllib.parse import quote

    cover, lyrics = art.cover, art.lyrics
    try:
        # Apply the upload rules without normalizing a title into a different
        # file or interpreting literal '%' sequences as URL escapes.
        candidate = name + ".lrc"
        if inbox._name(quote(candidate, safe="")) != candidate:
            return art
        with _folder() as (folder, uid):
            if not lyrics:
                lyrics = _companion(folder, uid, name, "lrc", cancelled) or lyrics
            for ext in _PICTURES:
                if cover or cancelled():
                    break
                cover = _companion(folder, uid, name, ext, cancelled) or cover
    except (OSError, ValueError, KeyError, ImportError, AttributeError):
        pass  # A missing or untrusted Inbox must not discard embedded metadata.
    if cancelled() or (cover is art.cover and lyrics is art.lyrics):
        return art
    return replace(art, cover=cover, lyrics=lyrics)


def companions(art, track, labels, directory, cancelled):
    """Local files keep their exact stem. A remote song needs both components
    of a unique Artist - Title match before looking inside the user's Inbox.
    """
    from music_player import _Track
    if isinstance(track, _Track):
        return enrich(art, track.title, cancelled)
    details = getattr(track, "details", ())
    if isinstance(details, tuple) and len(details) == 4:
        artist, title = details[:2]
    else:
        artist, _, title = track.title.partition(" - ")
    if any(not s or _text(s) != s or " - " in s for s in (artist, title)):
        return art
    from music_catalog import key
    if ((art.artist and key(artist) != key(art.artist))
            or (art.title and key(title) != key(art.title))):
        return art
    name = artist + " - " + title
    if (labels.count(name) > int(track.title == name)
            or getattr(directory, "pairs", {}).get(key(name)) == -1):
        return art
    return enrich(art, name, cancelled)
