"""Use enabled LX handlers strictly within the personal library chosen in Music."""
from dataclasses import replace
import os
import threading
import time

from lx_store import Store
from lx_host import ScriptError, run

_lock = threading.Lock()
_generation = _selected = None
_failures = 0
_retry_at = 0.


def active():
    """File identity invalidates the one-entry cache on atomic update or selection."""
    global _generation, _selected, _failures, _retry_at
    store = Store()
    with _lock:
        try:
            stat = store.path.lstat()
            version = stat.st_dev, stat.st_ino, stat.st_ctime_ns, stat.st_mode
        except FileNotFoundError:
            version = None
        if _generation != version:
            _selected = store.active() if version is not None else None
            _generation = version
            _failures = _retry_at = 0
        return _selected


def _info(name, singer, source):
    return {"name":name[:180], "singer":singer[:180], "source":source, "meta":{}}


def match(item, title, artist, tracks, cancelled):
    """Resolve to a playlist index, never directly follow a URL from a script."""
    if not item or not item.platforms:
        raise ScriptError("请先在自定义源中启用一个脚本")
    if item.platforms == ("library",):
        raise ScriptError("请在「在线」中按歌名或歌手查找")
    if not tracks or not getattr(tracks[0], "_ip", ""):
        raise ScriptError("请先连接个人歌单")
    source = "local" if "local" in item.platforms else item.platforms[0]
    event = dict(source=source, action="musicUrl",
                 info=dict(type=None if source=="local" else "128k",
                           musicInfo=_info(title,artist,source)))
    url = run(item.code, event, tracks[0], cancelled)
    if cancelled():
        raise ScriptError("已取消")
    if isinstance(url,str) and len(url) <= 8192:
        from music_library import web_url, LibraryError
        try:
            url = web_url(url).geturl()
        except LibraryError:
            url = ""
        for i, track in enumerate(tracks):
            if url and getattr(track,"url",None) == url:
                return i
    raise ScriptError("未匹配到当前个人歌单中的音频")


def _picture(url, track, cancelled):
    if not isinstance(url,str) or not getattr(track, "_ip", "") or cancelled():
        return b""
    import music_art
    import music_library
    data, ext = music_library.artwork(url, library_url=track.url, pinned=track._ip,
                                      cancelled=cancelled)
    if not data or len(data)>1<<20 or cancelled():
        return b""
    with os.fdopen(os.memfd_create("lx-picture",os.MFD_CLOEXEC),"wb") as mem:
        mem.write(data)
        mem.flush()
        with open(f"/proc/self/fd/{mem.fileno()}","rb") as f:
            return music_art.picture(f.fileno(),ext,cancelled)


def supplement(art, track, cancelled):
    """Runs only on the existing single art worker, after playback starts."""
    global _failures, _retry_at
    if (art.cover and art.lyrics) or cancelled():
        return art
    original = art
    item = active()
    generation = _generation
    if not item or "local" not in item.platforms or time.monotonic() < _retry_at:
        return art
    import music_art
    import music_library
    from music_online import Deferred
    if getattr(track, "item", item) != item:
        return art  # A new script cannot read the previous selection's metadata.
    if isinstance(track, Deferred) and track.platform == "local":
        # Use the same allowlisted fields as musicUrl, including the catalog's
        # recording ID and extension. Never pass through raw catalog records.
        info = track.request()["info"]
    else:
        artist, sep, title = track.title.partition(" - ")
        song = _info(art.title or (title if sep else track.title), art.artist or (artist if sep else ""), "local")
        info = {"type": None, "musicInfo": song}
    offline = getattr(track, "offline_script", False) or getattr(item, "folder", False)
    binding = track if getattr(track, "_ip", "") and not offline else None
    actions = ([] if art.lyrics else ["lyric"]) + (["pic"] if binding and not art.cover else [])
    from lx_host import actions_for
    supported = actions_for(item.code,"local")
    if supported is not None:
        actions = [action for action in actions if action in supported]
    if not actions:
        return art

    def stale():
        return cancelled() or active() is not item
    try:
        result = run(item.code, {"source":"local","actions":actions,"info":info},
                     binding, stale)
        if stale():
            return art
        if not isinstance(result, dict):
            result = {}
        lrc = result.get("lyric")
        if not art.lyrics:
            # Local handlers may return an LX lyric object or the raw LRC.
            # parse_lrc rejects other shapes, unbounded input and untimed text.
            lines = music_art.parse_lrc(lrc.get("lyric") if isinstance(lrc,dict) else lrc)
            if lines:
                art = replace(art,lyrics=lines)
        if binding and not art.cover and result.get("pic"):
            image = _picture(result["pic"],binding,stale)
            if image:
                art = replace(art,cover=image)
    except (ScriptError, music_library.LibraryError, OSError, ValueError):
        pass  # Keep any lyrics obtained before an optional picture failed.
    if stale():
        return original
    with _lock:
        if _generation != generation:
            return original
        # Rejected batch actions can appear as an empty object. Only a usable
        # addition breaks the failure streak, never an empty or invalid reply.
        if art is original:
            _failures += 1
            if _failures >= 3:
                _retry_at = time.monotonic()+120
        else:
            _failures = 0
            _retry_at = 0.
    return art
