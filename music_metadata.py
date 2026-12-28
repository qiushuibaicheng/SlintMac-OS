"""iTunes Search API client. Run on a worker after explicit submission.

https://performance-partners.apple.com/search-api
"""
from collections import OrderedDict, deque
import hashlib
import json
import re
import threading
import time
import unicodedata
from urllib.parse import urlencode

import music_library as lib
import music_search_art
from music_search import _VARIANTS


_SERVICE = "https://itunes.apple.com/search"
_AGENT = "SlintMacMusic/1.0 (personal music metadata search)"
_MAX_BODY = 256 << 10
_LIMIT = 24
_BUSY = "曲目资料服务繁忙，请稍后再试"
_FAIL = "未能获取在线曲目资料，请稍后重试"
_SIMP = str.maketrans(_VARIANTS)
_cache = OrderedDict()
_cache_lock = threading.Lock()
_gate = threading.Lock()
_calls = deque()
_after = 0.


def _label(value):
    if not isinstance(value, str) or len(value) > 512 or "://" in value:
        return ""
    return " ".join("".join(c for c in value if c.isprintable()).split())


def _fields(obj):
    # The last field is transient. Never pass raw records to the player,
    # the search cache, imported scripts or the UI.
    if "results" in obj:
        return {"results": obj["results"]}
    if obj.get("kind") == "song":
        ms = obj.get("trackTimeMillis")
        seconds = round(ms/1000) if type(ms) is int and 0<ms<86400000 else 0
        return (_label(obj.get("artistName"))[:128], _label(obj.get("trackName"))[:160],
                _label(obj.get("collectionName"))[:128], seconds, obj.get("artworkUrl100"))


def _rows(raw):
    obj = json.loads(raw.decode("utf-8"), object_hook=_fields)
    if not isinstance(obj, dict) or not isinstance(obj["results"], list):
        raise ValueError
    rows, seen = [], set()
    for item in obj["results"][:_LIMIT]:
        if not isinstance(item, tuple) or not all(item[:2]):
            continue
        pair = item[:4]
        music_search_art.remember("apple", pair, item[4])
        key = tuple(s.casefold().translate(_SIMP) for s in pair[:3]) + (pair[3],)
        if key not in seen:
            seen.add(key)
            rows.append(pair)
    return tuple(rows)


def _request(text, cancelled, deadline):
    global _after
    # The Hong Kong catalogue supports both Chinese and international names.
    params = urlencode(dict(term=text, country="HK", media="music", entity="song", limit=_LIMIT))
    target = lib.web_url(_SERVICE + "?" + params)
    ips = lib._resolve(target, cancelled, deadline)
    if not ips or any(lib._address(ip, True) != "public" for ip in ips):
        raise ValueError
    ip = min(ips, key=lambda addr: addr.version)
    # Resolve once. The library transport keeps hostname verification, bounded
    # reads and cooperative cancellation, without a proxy or redirect handler.
    with lib._response(target, str(ip), cancelled, deadline, user_agent=_AGENT) as (r, _):
        if r.status in (429, 503):
            retry = r.getheader("Retry-After", "")
            seconds = int(retry) if re.fullmatch("[0-9]{1,6}", retry) else 5
            _after = time.monotonic() + min(600, max(1, seconds))
            return None
        # Apple labels JSON as text/javascript. Never evaluate it as script.
        mime = r.getheader("Content-Type", "").split(";")[0].strip().lower()
        if (r.status != 200 or mime not in ("application/json", "text/javascript")
                or r.getheader("Content-Encoding", "identity") != "identity"):
            raise ValueError
        length = r.getheader("Content-Length")
        if length is not None and (not re.fullmatch("[0-9]{1,8}", length)
                                   or int(length) > _MAX_BODY or r.getheader("Transfer-Encoding")):
            raise ValueError
        data = bytearray()
        while len(data) <= _MAX_BODY:
            lib._check(cancelled, deadline)
            chunk = r.read1(min(65536, _MAX_BODY + 1 - len(data)))
            if not chunk:
                if length is not None and len(data) != int(length):
                    raise ValueError
                return _rows(data)
            data.extend(chunk)
        raise ValueError


def _cached(key):
    with _cache_lock:
        entry = _cache.get(key)
        if entry and entry[0] > time.monotonic():
            _cache.move_to_end(key)
            return entry[1]


def search(text: str, cancelled=lambda: False, *, details=False):
    """Return names plus optional album and duration, never media locations."""
    deadline = time.monotonic() + 7
    if cancelled():
        raise lib.LibraryError("已取消")
    if not isinstance(text, str) or len(text) > 128:
        raise lib.LibraryError("请输入歌名或歌手")
    text = " ".join(unicodedata.normalize("NFKC", text).split())
    if not text:
        return ()
    if (len(text) > 64 or "://" in text or "\\" in text or not text.isprintable()
            or not any(c.isalnum() for c in text)):
        raise lib.LibraryError("请输入 64 字以内的歌名或歌手")
    key = hashlib.sha256(text.casefold().encode()).digest()
    rows = _cached(key)
    if rows is not None:
        return rows[int(details)]
    while not _gate.acquire(timeout=.05):
        lib._check(cancelled, deadline)
    try:
        lib._check(cancelled, deadline)
        rows = _cached(key)
        if rows is not None:
            return rows[int(details)]
        now = time.monotonic()
        while _calls and _calls[0] <= now - 60:
            _calls.popleft()
        if len(_calls) < 20 and now >= _after:
            _calls.append(now)
            rows = _request(text, cancelled, deadline)
            lib._check(cancelled, deadline)
            if rows is not None:
                groups = (tuple(dict.fromkeys(r[:2] for r in rows)),rows)
                with _cache_lock:
                    _cache[key] = (time.monotonic() + (600 if rows else 60), groups)
                    if len(_cache) > 32:
                        _cache.popitem(last=False)
                return groups[int(details)]
        error = _BUSY
    except Exception:
        error = "已取消" if cancelled() else _FAIL
    finally:
        _gate.release()
    raise lib.LibraryError(error)
