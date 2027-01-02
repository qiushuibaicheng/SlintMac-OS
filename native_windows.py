"""Window identity, focus and geometry rules shared by the X11 panel and tests."""
from dataclasses import dataclass
import unicodedata


@dataclass
class Client:
    xid: int
    app: str
    dialog: bool
    pid: int = 0
    hidden: bool = False
    parent: int = 0
    maximized: bool = False


def current(clients, selected):
    """A menu can outlive a window. Ignore stale actions even if an XID was reused."""
    return next((win for win in clients if (win.xid, win.pid, win.dialog, win.parent) ==
                 (selected.xid, selected.pid, selected.dialog, selected.parent)), None)


def focus_target(clients, selected):
    """Focus the topmost transient, including chained Save / Replace dialogs."""
    visited = set()
    while selected and selected.xid not in visited:
        visited.add(selected.xid)
        child = next((w for w in reversed(clients) if w.dialog and w.xid not in visited and (
            w.parent == selected.xid or (not w.parent and w.pid and w.pid == selected.pid))), None)
        if not child:
            return selected
        selected = child
    return selected


def dialog_open(clients):
    return any(w.dialog and not w.hidden for w in clients)


def split_pair(clients, active, selected, side):
    """Prefer the active client. Otherwise pair with the next highest visible client."""
    if side not in ("left", "right") or dialog_open(clients):
        return ()
    first = current(clients, selected)
    if not first or first.dialog or first.hidden:
        return ()
    others = [w for w in reversed(clients) if not w.hidden and not w.dialog and w.xid != first.xid]
    if not others:
        return ()
    partner = next((w for w in others if w.xid == active), others[0])
    return (first, partner) if side == "left" else (partner, first)


def label(value, fallback):
    """Titles are untrusted text, never markup, commands, filenames or log entries."""
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if not isinstance(value, str):
        return fallback
    compact = " ".join(value[:512].split())
    return "".join(c for c in compact if not unicodedata.category(c).startswith("C"))[:120] or fallback


def halves(width, height, top, bottom, workarea):
    """Intersect the WM's physical work area with the two GTK dock reservations."""
    x, y, right, lower = 0, max(0, top), width, height - max(0, bottom)
    if len(workarea) == 4:
        wx, wy, ww, wh = map(int, workarea)
        if 0 <= wx < width and 0 <= wy < height and ww > 0 and wh > 0:
            x, y = wx, max(y, wy)
            right, lower = min(right, wx + ww), min(lower, wy + wh)
    if right - x < 2 or lower <= y:
        return ()
    mid = x + (right - x) // 2
    return ((x, y, mid - x, lower - y), (mid, y, right - mid, lower - y))


def client_rect(frame, extents, minimum=(1, 1)):
    """StaticGravity addresses the content origin. Reserve decorations on all sides."""
    x, y, w, h = frame
    left, right, top, bottom = map(int, extents) if len(extents) == 4 else (0, 0, 0, 0)
    width, height = w - left - right, h - top - bottom
    if width < max(1, minimum[0]) or height < max(1, minimum[1]):
        return None
    return x + left, y + top, width, height
