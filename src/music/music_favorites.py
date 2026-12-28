"""Private song bookmarks. No links, script objects or playback tokens on disk."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
import threading

from lx_store import Store
import music_finder as finder
from music_search import Index


LIMIT = 1000
_SIZE = 3 << 20
_SITES = dict(finder.TABS[2:])
_QUALITIES = ("128k", "320k", "flac", "flac24bit")
_KEY = re.compile("[0-9a-f]{32}")
_PRIVATE = re.compile(r"(?i)://|//|\\|www\.|(?:token|secret|password|authorization|signature|cookie|key)\s*[:=]|[?&]\S+=|^data:")


def key(library, result):
    if result.index >= 0:
        return library.likes[result.index]
    # Keep different performances separate, even when all display labels match.
    identity = result.number if result.number is not None else result.row
    return sha256(repr(("catalog",result.source,identity)).encode("utf8")).hexdigest()[:32]


def _entry(data):
    """Recreate only the inert fields supplied by a catalog, never a handler."""
    if not isinstance(data,list) or len(data)!=4:
        raise ValueError
    source,number,row,hints = data
    if (not isinstance(source,str) or source not in _SITES or
            number is not None and (source=="apple" or type(number) is not int or not 0<number<10**15)
            or not isinstance(row,(tuple,list)) or len(row)!=4 or not row[1]
            or type(row[3]) is not int or not 0<=row[3]<=86400
            or not isinstance(hints,list) or len(hints)>4 or any(q not in _QUALITIES for q in hints)):
        raise ValueError
    for text in row[:3]:
        if (not isinstance(text,str) or len(text)>160 or text and not text.isprintable()
                or _PRIVATE.search(text)):
            raise ValueError
    hints = tuple((q,None,None) for q in dict.fromkeys(hints))
    return finder.Result(tuple(row),-1,_SITES[source],None,source,number,hints)


def _fields(result):
    return [result.source,result.number,result.row,[q[0] for q in result.qualities if q and q[0] in _QUALITIES]]


def _read(path):
    store = Store(path.parent)
    store._folder()
    try:
        store._private(path.lstat())
    except FileNotFoundError:
        return None
    flags = os.O_RDONLY | getattr(os,"O_NOFOLLOW",0) | getattr(os,"O_NONBLOCK",0)
    with os.fdopen(os.open(path,flags),"rb") as stream:
        store._private(os.fstat(stream.fileno()))
        data = stream.read(_SIZE+1)
    if len(data)>_SIZE:
        raise ValueError
    doc = json.loads(data.decode("utf8"))
    if (not isinstance(doc,dict) or doc.get("version")!=1 or
            not isinstance(doc.get("songs"),list) or len(doc["songs"])>LIMIT):
        raise ValueError
    result = {}
    for raw in doc["songs"]:
        if isinstance(raw,str) and _KEY.fullmatch(raw):
            result[raw] = None  # Existing library entries keep their opaque keys.
        else:
            entry = _entry(raw)
            result[key(None,entry)] = entry
    return result


def _write(path, snapshot):
    store = Store(path.parent)
    store._folder()
    data = [k if entry is None else _fields(entry) for k,entry in snapshot]
    raw = json.dumps({"version":1,"songs":data},ensure_ascii=False,separators=(",",":")).encode()
    if len(raw)>_SIZE:
        raise ValueError
    fd, tmp = tempfile.mkstemp(dir=path.parent,prefix=".favorite-")
    try:
        with os.fdopen(fd,"wb") as stream:
            if os.name=="posix":
                os.fchmod(fd,0o600)
            store._private(os.fstat(fd))
            stream.write(raw)
            stream.flush()
            os.fsync(fd)
        os.replace(tmp,path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


class Book:
    """One per desktop, shared by reopened music windows. Reads on the library
    worker. Only one writer and one pending immutable snapshot are retained."""
    def __init__(self, state, path=None):
        stored = state.get("music_likes",[])
        self.likes = (dict.fromkeys(k for k in stored[:LIMIT] if isinstance(k,str) and _KEY.fullmatch(k))
                      if isinstance(stored,list) else {})
        self.path = Path(path) if path else None
        self.ready = self.path is None
        self.problem = ""
        self.revision = 0
        self._reader = threading.Lock()
        self._lock = threading.Lock()
        self._worker = self._pending = None

    def load(self):
        with self._reader:
            if self.ready or self.problem:
                return
            try:
                saved = _read(self.path)
            except (OSError,ValueError,RecursionError):
                # Never overwrite a file we couldn't read with a partial list.
                self.problem = "喜欢列表读取失败，已保留原文件"
                return
            if saved is not None:
                self.likes = saved
            self.revision += 1
            self.ready = True

    def toggle(self, library, result, ui):
        if not self.ready:
            return self.problem or "正在读取喜欢列表"
        k = key(library,result)
        if k in self.likes:
            del self.likes[k]
            note = "已从喜欢的歌曲中移除"
        elif len(self.likes)>=LIMIT:
            return "喜欢的歌曲已达 1000 首"
        else:
            try:
                self.likes[k] = None if result.index>=0 else _entry(_fields(result))
            except ValueError:
                return "这条资料不适合保存"
            note = "已加入喜欢的歌曲"
        self.revision += 1
        if result.index>=0 and isinstance(getattr(ui,"_state",None),dict):
            # Keep the legacy file compatible and free of titles and sources.
            import time
            ui._state["music_likes"] = [k for k,entry in self.likes.items() if entry is None]
            ui._save_at = time.monotonic()+.3
        if self.path:
            with self._lock:
                self._pending = tuple(self.likes.items())
                if self._worker is None:
                    self._worker = threading.Thread(target=self._save,name="music-favorites",daemon=True)
                    try:
                        self._worker.start()
                    except (OSError,RuntimeError):
                        self._worker = None
                        self.problem = "收藏暂未保存，请重试"
        return self.problem or note

    def _save(self):
        while True:
            with self._lock:
                if self._pending is None:
                    self._worker = None
                    return
                snapshot,self._pending = self._pending,None
            try:
                _write(self.path,snapshot)
            except (OSError,ValueError):
                self.problem = "收藏暂未保存，请检查存储空间"
            else:
                self.problem = ""

    def flush(self,timeout=1.):
        with self._lock:
            worker = self._worker
        if worker:
            worker.join(timeout)
        return self._worker is None and not self.problem


class View:
    """Immutable display order for one library generation. Build the phonetic
    index only if the user actually filters favorites."""
    def __init__(self,book,library):
        self.version = library,book.revision
        direct = {k:i for i,k in enumerate(library.likes)} if library else {}
        rows = []
        for k,entry in reversed(book.likes.items()):
            if entry is not None:
                rows.append(entry)
            elif k in direct:
                i = direct[k]
                rows.append(finder.Result(library.details[i],i,"曲库"))
        self.entries = tuple(rows)
        self._index = None

    def search(self,query):
        if not query:
            return self.entries
        if self._index is None:
            self._index = Index(tuple(r.row[0]+" - "+r.row[1] for r in self.entries),
                                tuple(r.row[2] for r in self.entries))
        return tuple(self.entries[i] for i in self._index.search(query))


def visible(library,page):
    """Rebind only the eight visible records using the active catalog. This
    does not authorize a source, start playback or repeat the online search."""
    return tuple(finder.catalog_result(library,r.source,r.row,r.number,r.qualities)
                 if r.source else r for r in page)
