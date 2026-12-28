"""Text-only timing and album images for a specific catalogue recording.

The network workers only see (platform, numeric recording ID). They cannot
see media URLs, search strings, user credentials, file names or script code.
"""
from collections import OrderedDict
from dataclasses import replace
import json
import math
import re
import threading
import time

import music_art as art
import music_library as lib
import music_search_art as images

_MAX = 192 * 1024
_AGENT = "SlintMacMusic/1.0 (recording metadata)"
_NUMBER = re.compile(r"[1-9][0-9]{0,14}")
_SITES = {"m.kuwo.cn", "artistpicserver.kuwo.cn", "music.163.com"}


def identity(track):
    if isinstance(track, lib.RemoteTrack):
        record = track
    elif hasattr(track,"record"):
        from lx_dispatch import Choice
        if not isinstance(track,Choice):
            return None
        record = track.record
    else:
        return None
    n = record.song_id
    if (record.platform in ("kw", "wy") and type(n) in (int, str)
            and _NUMBER.fullmatch(str(n))):
        return record.platform, str(n)


def _fetch(url, cancelled, deadline, *, picture=False):
    """Fixed HTTPS text resources. Reject audio and redirects before reading."""
    p = lib.web_url(url)
    if p.scheme != "https" or p.hostname not in _SITES or p.port or p.username:
        return None
    ips = lib._resolve(p, cancelled, deadline)
    if not ips or any(lib._address(ip, True) != "public" for ip in ips):
        return None
    addr = str(min(ips, key=lambda ip: ip.version))
    lib._check(cancelled, deadline)
    limit = 1024 if picture else _MAX
    with lib._response(p, addr, cancelled, deadline, user_agent=_AGENT,
                       headers={"Accept": "application/json, text/plain"}, timeout=1.7) as (r, _):
        mime = r.getheader("Content-Type", "").split(";")[0].strip().lower()
        # Both Kuwo text endpoints label their responses as text/html.
        if (r.status != 200 or r.getheader("Content-Range") is not None
                or r.getheader("Content-Encoding", "identity").lower() != "identity"
                or mime not in ("text/plain","application/json","text/json","text/html")):
            return None
        length = r.getheader("Content-Length")
        transfer = r.getheader("Transfer-Encoding","").lower()
        if transfer not in ("","chunked") or length is not None and (
                transfer or not re.fullmatch(r"[1-9][0-9]{0,6}",length) or int(length)>limit):
            return None
        data = bytearray()
        while len(data) <= limit:
            lib._check(cancelled,deadline)
            block = r.read1(min(16384 if data else 16,limit+1-len(data)))
            if not block:
                if length is not None and len(data) != int(length):
                    return None
                text = data.decode("utf-8-sig").strip()
                if picture:
                    return text
                if not text.startswith("{"):
                    return None
                return json.loads(text)
            data.extend(block)
            if len(data) >= 16 and not data.lstrip().startswith((b"{", b"\xef\xbb\xbf", b"http")):
                return None


def _kw_lines(obj, number):
    if not isinstance(obj,dict) or str(obj.get("status")) != "200":
        return ()
    data = obj.get("data")
    if not isinstance(data,dict):
        return ()
    info, rows = data.get("songinfo"), data.get("lrclist")
    if not isinstance(info,dict) or str(info.get("id")) != number or not isinstance(rows,list):
        return ()
    by_ms = {}
    for row in rows[:1500]:
        if not isinstance(row,dict):
            continue
        stamp = row.get("time")
        if type(stamp) not in (str,float,int) or not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,8})?",str(stamp)):
            continue
        seconds = float(stamp)
        if not math.isfinite(seconds) or seconds>86400:
            continue
        ms = round(seconds * 1000)
        line = art._lrc_words(row.get("lineLyric"), ms)
        if line:
            by_ms.setdefault(ms, line)
    return art._timed_rows(by_ms)


def _wy_lines(obj):
    if not isinstance(obj,dict) or obj.get("code") != 200 or obj.get("nolyric") or obj.get("uncollected"):
        return ()
    value = obj.get("lrc")
    text = value.get("lyric") if isinstance(value,dict) else None
    if not isinstance(text,str) or len(text)>128<<10:
        return ()
    synced = art.parse_lrc(text)
    if synced:
        return synced
    # Do not turn prose into a fake timeline or show API metadata as words.
    return tuple(line for row in text.splitlines()[:800]
                 if not row.lstrip().startswith(("[","{","<"))
                 and (line:=art._text(row,240)))


def _picture_url(site, number, obj):
    if site == "kw":
        if not isinstance(obj, str):
            return
        url = obj
    else:
        if not isinstance(obj,dict) or obj.get("code")!=200:
            return
        songs = obj.get("songs")
        if not isinstance(songs,list) or len(songs)!=1 or not isinstance(songs[0],dict):
            return
        record = songs[0]
        album = record.get("album") or record.get("al")
        if str(record.get("id"))!=number or not isinstance(album,dict):
            return
        url = album.get("picUrl")
    if not isinstance(url,str) or len(url)>768:
        return
    # Accept a legacy spelling only as an identifier. No insecure request.
    if url.startswith("http://"):
        url = "https://" + url[7:]
    if not images._IMAGES[site].fullmatch(url):
        return
    if site=="kw":
        url = url.replace("https://img1.kwcdn.kuwo.cn/","https://img1.kuwo.cn/",1)
    return url


def read(key, field, cancelled):
    site, number = key
    if not _NUMBER.fullmatch(number) or site not in ("kw","wy") or cancelled():
        return None
    deadline = time.monotonic()+5.5
    def stale():
        return cancelled() or time.monotonic() >= deadline
    if field=="lyrics":
        if site=="kw":
            url = "https://m.kuwo.cn/newh5/singles/songinfoandlrc?musicId="+number+"&httpsStatus=1"
            lines = _kw_lines(_fetch(url,stale,deadline),number)
        else:
            url = "https://music.163.com/api/song/lyric?os=pc&id="+number+"&lv=-1&tv=-1"
            lines = _wy_lines(_fetch(url,stale,deadline))
        return lines if lines and not stale() else None
    if field!="cover":
        return None
    if site=="kw":
        url = "https://artistpicserver.kuwo.cn/pic.web?corp=kuwo&type=rid_pic&pictype=500&size=500&rid="+number
    else:
        url = "https://music.163.com/api/song/detail/?id="+number+"&ids=%5B"+number+"%5D"
    address = _picture_url(site,number,_fetch(url,stale,deadline-1.5,picture=site=="kw"))
    if not address or stale():
        return None
    picture = images._download(address,stale,deadline-1,album=True)
    if not picture or stale():
        return None
    rgb = images._decode(*picture,stale)
    if rgb and len(rgb)==art.SIZE*art.SIZE*3 and not stale():
        return rgb


class _Lane:
    """One live request and one latest target. A hit for the next ID is
    immediately promoted if it becomes current while the request is running."""
    def __init__(self, field):
        self.field = field
        self.lock = threading.Lock()
        self.wanted = None
        self.worker = False
        self.cache = OrderedDict()

    def _entry(self, key, now):
        if key is None:
            return None
        entry = self.cache.get(key)
        if entry:
            if now < entry[0]:
                self.cache.move_to_end(key)
                return entry
            del self.cache[key]

    def tick(self, current, upcoming):
        now = time.monotonic()
        with self.lock:
            entry = self._entry(current,now)
            target = current if current and entry is None else upcoming
            self.wanted = target if target and self._entry(target,now) is None else None
            if self.wanted and not self.worker:
                self.worker = True
                try:
                    threading.Thread(target=self._run,daemon=True,name="record-"+self.field).start()
                except (RuntimeError,OSError):
                    self.worker = False
                    self.cache[self.wanted] = now+30,None
                    while len(self.cache)>4:
                        self.cache.popitem(last=False)
            return entry[1] if entry else None

    def _run(self):
        while True:
            with self.lock:
                key = self.wanted
                if not key or self._entry(key,time.monotonic()) is not None:
                    self.worker = False
                    return
            def stale(record=key):
                return record != self.wanted
            try:
                value = read(key,self.field,stale)
            except Exception:
                value = None
            with self.lock:
                if key==self.wanted:
                    self.cache[key] = time.monotonic()+(1200 if value else 90),value
                    while len(self.cache)>4:
                        self.cache.popitem(last=False)

    def cancel(self, clear=False):
        with self.lock:
            self.wanted = None
            if clear:
                self.cache.clear()


class RecordData:
    """Only the player thread consumes results. Jobs cannot mutate a snapshot."""
    def __init__(self):
        self.image = _Lane("cover")
        self.words = _Lane("lyrics")
        self.owner = self.current = None
        self.key = self.next_key = None
        self.warmed = None

    def cancel(self,clear=False):
        self.image.cancel(clear)
        self.words.cancel(clear)
        self.owner = self.current = self.warmed = None
        self.key = self.next_key = None

    def tick(self, track, local, upcoming):
        if self.owner is not track or local is not self.current:
            self.owner,self.current = track,local
            self.key = identity(track)
            if self.key and local:
                # Preserve recording identity if tags describe another edition.
                details = track.details
                if len(details)==4 and any(a and b and images._text(a)!=images._text(b)
                        for a,b in ((local.artist,details[0]),(local.title,details[1]))):
                    self.key = None
        if self.warmed is not upcoming:
            self.warmed,self.next_key = upcoming,identity(upcoming)
        if local is None:
            return None
        key = self.key
        next_key = self.next_key if self.next_key!=key else None
        picture = self.image.tick(key if not local.cover else None, next_key)
        lines = self.words.tick(key if not (local.lyrics or local.plain) else None, next_key)
        if not (picture or lines):
            return local
        plain = bool(lines and isinstance(lines[0],str))
        return replace(local,cover=picture or local.cover,
                       lyrics=lines if lines and not plain else local.lyrics,
                       plain=lines if plain else local.plain)
