"""Song search. Metadata can identify a library entry but cannot create a playback URL."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import re
import threading
import unicodedata

from music_search import _fold
import music_metadata
import music_providers
from hashlib import sha256

TABS = (("all","综合"),("my","可播放"),*music_providers.SOURCES,("apple","iTunes"))
_LABEL = dict(TABS)
_FETCH = threading.BoundedSemaphore(2)


def clean(text):
    return " ".join(re.sub(r"~+"," ",unicodedata.normalize("NFKC",text)).split())[:64]


def _names(s):
    return tuple(sorted(v for part in re.split(r"\s*(?:、|[&,，/;；])\s*",s)
                        if (v:=_fold(part))))


def _identity(row):
    a,t,b,d = row
    return _names(a),_fold(t),_fold(b),d


def prepare(c):
    if getattr(c,"resolver",None):
        # The first search should not pay the module import on the UI thread.
        import lx_dispatch
    c.identities = tuple(_identity(r) for r in c.details)
    c.names = defaultdict(list)
    for i,k in enumerate(c.identities):
        c.names[k[:2]].append(i)
    # Precompute opaque favorites on the library worker. Persist no filenames,
    # query strings, track titles or private library tokens in desktop state.
    c.likes = tuple(_key(t,r) for t,r in zip(c.tracks,c.details))
    return c


def _key(t,row):
    from urllib.parse import urlsplit
    p = urlsplit(getattr(t,"url",""))
    source = (p.hostname,p.port,p.path,getattr(t,"platform",""),getattr(t,"song_id",""),
              getattr(t,"name",""),row)
    return sha256(repr(source).encode("utf8")).hexdigest()[:32]


def _match(c,k):
    # Never equate an artist-only or title-only hit with a playable recording.
    if not c or not k[0] or not k[1]:
        return None
    options = []
    for i in c.names.get(k[:2],()):
        _,_,album,duration = c.identities[i]
        if k[2] and album and album!=k[2]:
            continue
        if k[3] and duration and abs(k[3]-duration)>2:
            continue
        options.append(i)
    return options[0] if len(options)==1 else None


def fetch(source,text,cancelled):
    if source=="apple":
        return music_metadata.search(text,cancelled,details=True)
    return music_providers.search(source,text,cancelled)


def _phonetic(query):
    """A few read-only, exact-syllable lookups on the search worker only."""
    if not re.fullmatch(r"[a-z]{4,24}",query):
        return ()
    try:
        import json
        import pinyin_ime as ime
        import sqlite3
        from contextlib import closing
    except ImportError:
        return ()
    try:
        syllables = ime.segment_pinyin(query)
        if not 2<=len(syllables)<=10:
            return ()
        with closing(sqlite3.connect(ime.INDEX_PATH.as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
            choices = []
            for syllable in syllables:
                row = db.execute("SELECT candidates FROM entries WHERE kind=0 AND py=?",(syllable,)).fetchone()
                if not row:
                    return ()
                choices.append(frozenset(word for word,_ in json.loads(row[0])[:96]))
            return tuple(choices)
    except (sqlite3.Error, OSError, TypeError, ValueError, AttributeError):
        return ()  # Optional index may be unavailable on a different device.


def _sounds_like(text,choices):
    return bool(choices) and len(text)==len(choices) and all(ch in chars for ch,chars in zip(text,choices))


def lookup(queue,jobs,text,stopped):
    hint = _phonetic(text.lower())
    if hint and not stopped():
        queue.put(("_syllables",hint,False))
    worker(queue,jobs,text,stopped)


def worker(queue, jobs, text, stopped):
    """Two network slots. Results are streamed back in batches, never individual songs."""
    def request(source):
        if stopped():
            return
        try:
            while not _FETCH.acquire(timeout=.05):
                if stopped():
                    return
            try:
                if stopped():
                    return
                records = fetch(source,text,stopped)
            finally:
                _FETCH.release()
            if not stopped():
                queue.put((source,records,False))
        except Exception:
            if not stopped():
                queue.put((source,(),True))
    try:
        if len(jobs)==1:
            request(jobs[0])
        else:
            with ThreadPoolExecutor(max_workers=2,thread_name_prefix="music-catalog") as pool:
                list(pool.map(request,jobs))
    finally:
        if not stopped():
            queue.put((None,(),False))


@dataclass(frozen=True)
class Result:
    row: tuple
    index: int
    origin: str
    candidate: object = None
    source: str = ""
    number: int | None = field(default=None, repr=False)
    qualities: tuple = field(default=(), repr=False)


def catalog_result(library, source, row, number=None, qualities=()):
    """Build a visible row against today's library. No handler runs here."""
    candidate = None
    if getattr(library,"folder",None):
        from music_folder import request
        candidate = request(library.folder,source,row,number)
    elif getattr(library,"resolver",None):
        from lx_dispatch import choice
        candidate = choice(library,source,row,number,qualities)
    return Result(row,-1,_LABEL[source],candidate,source,number,qualities)


def combine(library,query,scope,batches):
    """Title and artist matter more than a matching album. Keep separate recordings."""
    text = clean(query)
    terms = tuple(_fold(t) for t in text.split() if _fold(t))
    direct = scope in ("all","my")
    ids = dict.fromkeys(library.index.search(text)) if direct and library else {}
    related = []
    sounds = batches.get("_syllables",())
    seen = {}
    for source,_ in TABS[2:]:
        if scope not in ("all",source):
            continue
        batch = batches.get(source,())
        numbers = getattr(batch,"numbers",())
        qualities = getattr(batch,"qualities",())
        for rank,row in enumerate(batch):
            k = _identity(row)
            i = _match(library,k)
            if i is not None:
                ids[i] = None
                continue
            result = catalog_result(library,source,row,
                                    numbers[rank] if rank<len(numbers) else None,
                                    qualities[rank] if rank<len(qualities) else ())
            if k in seen:
                pos = seen[k]
                if result.candidate and not related[pos][1].candidate:
                    related[pos] = related[pos][0], result
                continue
            seen[k] = len(related)
            artist,title,album,seconds = k
            a = "".join(artist)
            covered = sum(t in title or t in a for t in terms)
            exact = sum(t==title or t in artist for t in terms)
            heading = sum(t in title for t in terms)
            # A full title matching all pinyin syllables outranks a literal
            # substring inside a remix. A short clip must not outrank the title.
            full_title = _sounds_like(title,sounds)
            full_artist = _sounds_like(a,sounds)
            spoken = int(full_title or full_artist)
            score = (-max(covered,spoken),-max(exact,spoken),-max(heading,int(full_title)),rank)
            related.append((score,result))
    local = [Result(library.details[i],i,"曲库") for i in ids]
    related.sort(key=lambda pair:(pair[1].candidate is None,pair[0]))
    return tuple(local+[r for score,r in related])


def stamp(seconds):
    return f"{seconds//60:02d}:{seconds%60:02d}" if seconds else "—"
