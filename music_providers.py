"""Fixed, read-only Chinese catalogue searches. Call search on a worker.

Retain display fields and an optional numeric catalogue identifier.
Neither the UI nor an imported script can supply a host, headers or a path.
"""
from collections import OrderedDict, deque
import hashlib
import html
import json
import re
import threading
import time
import unicodedata
from urllib.parse import urlencode

import music_library as lib
import music_search_art


SOURCES = (("kw", "酷我"), ("wy", "网易云"))
_LIMIT = 24
_MAX = 256 << 10
_AGENT = "SlintMacMusic/1.0 (personal music metadata search)"
_KW_ART = ("ALBUMPIC", "albumPic", "albumpic", "web_albumpic", "web_albumpic_short", "pic", "picUrl")
_FIELDS = frozenset(("abslist", "TOTAL", "SONGNAME", "ALBUM", "ARTIST", "DURATION","MUSICRID","id",
                     "N_MINFO","lMusic","mMusic","hMusic","bMusic","sqMusic",
                     "result", "songs", "artists", "album", "name", "duration", "songCount", "code",
                     *_KW_ART))
_FAIL = "无法读取曲目资料，请切换平台或重试"
_BUSY = "曲目搜索繁忙，请稍后再试"
_locks = {code: threading.Lock() for code, _ in SOURCES}
_calls = {code: deque() for code, _ in SOURCES}
_after = {code: 0. for code, _ in SOURCES}
_cache = OrderedDict()
_cache_lock = threading.Lock()


def _target(source, query):
    if source == "kw":
        host = "https://search.kuwo.cn/r.s"
        params = dict(all=query, ft="music", pn=0, rn=_LIMIT, encoding="utf8", rformat="json", mobi=1)
    elif source == "wy":
        host = "https://music.163.com/api/search/get"
        params = dict(s=query, type=1, offset=0, limit=_LIMIT)
    else:
        raise ValueError
    return lib.web_url(host + "?" + urlencode(params))


def _label(value):
    if not isinstance(value, str) or len(value) > 512:
        return ""
    value = html.unescape(re.sub(r"</?(?:em|b)>", "", value, flags=re.I))
    value = " ".join("".join(c for c in value if c.isprintable()).split())
    if re.search(r"(?i)://|www\.|data:|^//", value):
        return ""
    return value[:160]


def _seconds(value, scale):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,8}", value):
        value = int(value)
    return value // scale if type(value) is int and 0 < value <= 86400 * scale else 0


def _fields(obj):
    return {k: v for k, v in obj.items() if k in _FIELDS}


def _number(source,row):
    value = row.get("MUSICRID" if source=="kw" else "id")
    if type(value) not in (str,int):
        return None
    text = str(value)
    if source=="kw":
        text = text.removeprefix("MUSIC_")
    return int(text) if re.fullmatch(r"[1-9][0-9]{0,14}",text) else None


class Rows(tuple):
    """Preserve the four-field interface and keep IDs out of the UI/logs."""
    def __new__(cls,items):
        rows = super().__new__(cls,items)
        rows.numbers = tuple(items.values())
        rows.qualities = ()
        return rows


def _qualities(source,row):
    # These are catalog hints only. The active plugin gets the final say
    # over which qualities its own musicUrl handler supports.
    if source=="kw":
        data = row.get("N_MINFO")
        if not isinstance(data,str) or len(data)>2048:
            return ()
        rates = set(re.findall(r"bitrate:([0-9]+),",data))
        values = (("128k","128"),("320k","320"),("flac","2000"),("flac24bit","4000"))
        return tuple((q,None,None) for q,k in values if k in rates)
    values = (("128k","lMusic"),("320k","hMusic"),("flac","sqMusic"))
    return tuple((q,None,None) for q,k in values if isinstance(row.get(k),dict))


def _rows(source, body):
    data = json.loads(body.decode("utf-8-sig"), object_hook=_fields)
    if not isinstance(data, dict):
        raise ValueError
    if source == "kw":
        rows = data.get("abslist")
        total = data.get("TOTAL")
    else:
        if data.get("code") != 200 or not isinstance(data.get("result"), dict):
            raise ValueError
        rows = data["result"].get("songs")
        total = data["result"].get("songCount")
    if rows is None and total in (0, "0"):
        return ()
    if not isinstance(rows, list):
        raise ValueError
    result = {}
    quality = {}
    for row in rows[:_LIMIT]:
        if not isinstance(row, dict):
            continue
        if source == "kw":
            artist = _label(row.get("ARTIST"))
            title = _label(row.get("SONGNAME"))
            album = _label(row.get("ALBUM"))
            seconds = _seconds(row.get("DURATION"), 1)
        else:
            people = row.get("artists")
            if not isinstance(people, list):
                continue
            names = [_label(x.get("name")) for x in people[:8] if isinstance(x, dict)]
            artist = " / ".join(name for name in names if name)[:160]
            title = _label(row.get("name"))
            record = row.get("album")
            album = _label(record.get("name")) if isinstance(record, dict) else ""
            seconds = _seconds(row.get("duration"), 1000)
        if artist and title:
            key = artist,title,album,seconds
            number = _number(source,row)
            result[key] = number if result.get(key,number)==number else None
            quality[key] = _qualities(source,row)
            if source == "kw":
                for field in _KW_ART:
                    if field in row:
                        music_search_art.remember(source, key, row[field])
            elif isinstance(record, dict):
                music_search_art.remember(source, key, record.get("picUrl"))
    if rows and not result:
        raise ValueError
    out = Rows(result)
    out.qualities = tuple(quality[key] for key in out)
    return out


def _fetch(source, query, cancelled, deadline):
    target = _target(source, query)
    ips = lib._resolve(target, cancelled, deadline)
    if not ips or any(lib._address(ip, True) != "public" for ip in ips):
        raise ValueError
    ip = min(ips, key=lambda addr: addr.version)
    with lib._response(target, str(ip), cancelled, deadline, user_agent=_AGENT) as (r, _):
        if r.status in (429, 503):
            retry = r.getheader("Retry-After", "")
            seconds = int(retry) if re.fullmatch("[0-9]{1,6}", retry) else 5
            _after[source] = time.monotonic() + min(3600, max(1, seconds))
            return None
        mime = r.getheader("Content-Type", "").split(";")[0].strip().lower()
        if (r.status != 200 or mime not in ("text/plain", "application/json", "text/json")
                or r.getheader("Content-Encoding", "identity").lower() != "identity"):
            raise ValueError
        length = r.getheader("Content-Length")
        transfer = r.getheader("Transfer-Encoding", "").lower()
        if (transfer not in ("", "chunked") or length is not None and
                (transfer or not re.fullmatch("[0-9]{1,8}", length) or int(length) > _MAX)):
            raise ValueError
        buf = bytearray()
        while len(buf) <= _MAX:
            lib._check(cancelled, deadline)
            part = r.read1(min(65536, _MAX + 1 - len(buf)))
            if not part:
                if length is not None and len(buf) != int(length):
                    raise ValueError
                return _rows(source, buf)
            buf.extend(part)
        raise ValueError


def _cached(key):
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] > time.monotonic():
            _cache.move_to_end(key)
            return hit[1]


def search(source, query, cancelled=lambda: False) -> tuple[tuple[str, str, str, int], ...]:
    """Return ordered metadata only. Per-provider gates let both searches run in parallel."""
    if cancelled():
        raise lib.LibraryError("已取消")
    if not isinstance(source, str) or source not in _locks:
        raise lib.LibraryError("请选择搜索平台")
    if not isinstance(query, str) or len(query) > 128:
        raise lib.LibraryError("请输入歌名或歌手")
    query = " ".join(unicodedata.normalize("NFKC", query).split())
    if not query:
        return ()
    if (len(query) > 64 or "://" in query or "\\" in query or not query.isprintable()
            or not any(c.isalnum() for c in query)):
        raise lib.LibraryError("请输入 64 字以内的歌名或歌手")
    key = (source, hashlib.sha256(query.casefold().encode()).digest())
    rows = _cached(key)
    if rows is not None:
        return rows
    deadline = time.monotonic() + 5
    gate = _locks[source]
    while not gate.acquire(timeout=.05):
        lib._check(cancelled, deadline)
    try:
        lib._check(cancelled, deadline)
        rows = _cached(key)
        if rows is not None:
            return rows
        calls = _calls[source]
        now = time.monotonic()
        while calls and calls[0] <= now - 60:
            calls.popleft()
        if now >= _after[source] and len(calls) < 20:
            calls.append(now)
            rows = _fetch(source, query, cancelled, deadline)
            lib._check(cancelled, deadline)
            if rows is not None:
                with _cache_lock:
                    _cache[key] = (time.monotonic() + (600 if rows else 60), rows)
                    _cache.move_to_end(key)
                    if len(_cache) > 32:
                        _cache.popitem(last=False)
                return rows
        message = _BUSY
    except Exception:
        message = "已取消" if cancelled() else _FAIL
    finally:
        gate.release()
    raise lib.LibraryError(message)
