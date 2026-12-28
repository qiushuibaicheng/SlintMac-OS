"""Build a searchable snapshot on the browser worker, independent of playback."""
import music_library as lib
import music_online
import music_player


def _check(cancelled):
    if cancelled():
        raise lib.LibraryError("已取消")


def load(cancelled, fallback=False, extras=()):
    """Combine freshly scanned Inbox files, the selected catalog and session links.

    Never reuse a script binding or a stale file identity from the playing queue.
    Only plain Track objects originate from the temporary link dialog.
    """
    _check(cancelled)
    if fallback:
        return music_online.load(cancelled, True)

    warning = ""
    try:
        local = music_player._scan()
    except (ImportError, KeyError):
        local = ()  # Development host without pwd or the box's mac user.
    except OSError:
        local = ()
        warning = "暂时无法读取本机音乐"

    _check(cancelled)
    links = tuple(t for t in extras if type(t) is lib.Track) if isinstance(extras, tuple) else ()
    try:
        selected = music_online.load(cancelled, False)
    except (lib.LibraryError, OSError, ValueError) as exc:
        _check(cancelled)
        if not local and not links:
            if isinstance(exc, lib.LibraryError):
                raise
            raise lib.LibraryError("暂时无法读取在线曲库") from None
        selected = None
        warning = "在线曲库暂不可用，已显示其他歌曲"
    _check(cancelled)

    # Compare exact file addresses, never titles. Keep separate editions and
    # prefer the fresh catalog's metadata and pinned address over a session copy.
    tracks = selected.tracks if selected else ()
    if links:
        seen = {t.url for t in tracks if isinstance(t, lib.Track)}
        unique = {}
        for track in links:
            if track.url not in seen:
                unique.setdefault(track.url, track)
        links = tuple(unique.values())
    if selected and not local and not links:
        selected.warning = warning
        return selected

    parts = ("本机" if local else "", selected.name if selected else "",
             "临时链接" if links else "")
    # A mixed list is not a public catalog. Its CC0 rows carry their own tags.
    result = music_online.Collection(" · ".join(filter(None, parts)), local + tracks + links)
    result.folder = getattr(selected,"folder",None)
    result.resolver = getattr(selected,"resolver",None)
    result.script_only = getattr(selected,"script_only",False)
    result.warning = warning
    return result
