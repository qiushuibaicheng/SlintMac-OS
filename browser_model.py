"""Offline URL handling, private browser library and decoder telemetry."""
import ipaddress
import os
from pathlib import Path
import re
import sqlite3
import stat
from typing import NamedTuple
import unicodedata
from urllib.parse import quote, unquote, urlsplit


_MAX_URL = 16384
_SCHEME = re.compile(r"^([a-z][a-z0-9.+-]*)\s*:", re.I | re.ASCII)
_PORT = re.compile(r"(.+):([0-9]{1,5})$")
_HOST_PART = re.compile(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?")
_ENCODED_CONTROL = re.compile(r"%(?:0[0-9a-f]|1[0-9a-f]|7f)", re.I)
_SAFE = "/%:@!$&'()*+,;=-._~"


def _clean(text):
    # urlsplit itself silently strips tabs, newlines and some leading bytes.
    return (isinstance(text, str) and 0 < len(text) <= _MAX_URL and "\\" not in text
            and not any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in text))


def _host(name):
    if name.startswith("[") and name.endswith("]"):
        ip = ipaddress.IPv6Address(name[1:-1])
        return f"[{ip}]", not ip.is_global
    host = name.encode("idna").decode("ascii").lower()
    if host.endswith("."):
        host = host[:-1]
    labels = host.split(".")
    if len(host) > 253 or not all(_HOST_PART.fullmatch(p) for p in labels):
        raise ValueError("Invalid hostname")
    if all(re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)", p) for p in labels):
        # Don't let the browser reinterpret octal, hexadecimal or short IPv4.
        ip = ipaddress.IPv4Address(host)
        return str(ip), not ip.is_global
    return host, len(labels) == 1 or labels[-1] in ("localhost", "local", "lan", "home", "internal")


def _web(text, *, bare=False):
    if (not _clean(text) or _ENCODED_CONTROL.search(text)
            or (not bare and not text.lower().startswith(("http://", "https://")))):
        return ""
    try:
        parts = urlsplit("//" + text if bare else text)
        if any(c in parts.netloc for c in "@%") or any(c.isspace() for c in parts.netloc):
            return ""
        netloc = parts.netloc
        port = parts.port
        if port is not None:
            if not port or not _PORT.fullmatch(netloc):
                return ""
            netloc = netloc.rsplit(":", 1)[0]
        host, local = _host(netloc)
        scheme = ("http" if local else "https") if bare else parts.scheme
        if port is not None:
            host += f":{port}"
        url = parts._replace(scheme=scheme, netloc=host,
                             path=quote(parts.path, safe=_SAFE),
                             query=quote(parts.query, safe=_SAFE + "?[]"),
                             fragment=quote(parts.fragment, safe=_SAFE + "?[]")).geturl()
        return url if len(url) <= _MAX_URL else ""
    except (UnicodeError, ValueError):
        return ""


def allowed(url):
    """Navigation policy for WebKit. Never turn a blocked request into a search."""
    return bool(_web(url))


def normalize(text):
    """Resolve an address-bar submission, never forwarding credentials to search."""
    if not _clean(text):
        return ""
    text = text.strip()
    if not text or text.startswith("//"):
        return ""
    if text.lower().startswith(("https://", "http://")):
        return _web(text)
    head = re.split(r"[/?#]", text, maxsplit=1)[0]
    if "@" in head:
        return ""
    if head.count(":") >= 2 and not head.startswith("["):
        # Unbracketed IPv6 is unambiguous only without a port.
        try:
            host = ipaddress.IPv6Address(head)
        except ValueError:
            return ""
        return _web(f"[{host}]" + text[len(head):], bare=True)
    scheme = _SCHEME.match(text)
    if scheme:
        # A bare LAN device with a port looks like a scheme to urlsplit.
        if not _PORT.fullmatch(head) or scheme[1].lower() in {
                "http", "https", "file", "javascript", "vbscript", "data", "about", "blob",
                "ftp", "mailto", "tel", "chrome", "intent", "view-source", "ws", "wss"}:
            return ""
    if (head.startswith("[") or head.lower() == "localhost" or ":" in head
            or (not any(c.isspace() for c in head) and re.search(r"[.。．｡].", head))):
        return _web(text, bare=True)
    result = "https://www.baidu.com/s?wd=" + quote(text, safe="")
    return result if len(result) <= _MAX_URL else ""


# Don't persist sign-in callbacks, session identifiers, private signed links
# or credentials that may also be reflected in a page title.
_PRIVATE = re.compile(
    r"/(?:oauth2?|sso|login|signin|authorize|callback)(?:[/?#]|$)|"
    r"(?:^|[^a-z0-9])(?:(?:(?:access|id|refresh|auth)[_-]?)?token|password|passwd|pwd|"
    r"session(?:[_-]?id)?|jsessionid|sessdata|sid|cookie|auth(?:orization)?|"
    r"sign(?:ature)?|sig|key|api[_-]?key|ticket|code|state|csrf|jwt|openid|user_?id|dedeuserid|"
    r"bili_jct|w_rid)\s*[=:/]", re.I | re.ASCII)


def _saved_url(raw):
    url = _web(raw)
    if not url:
        return ""
    p = urlsplit(url)
    decoded = unquote(unquote(p.path + "?" + p.query + "#" + p.fragment))
    if _PRIVATE.search(decoded) or re.search(r"://[^/\s]*@", decoded):
        return ""
    return url


def _label(title, url):
    if isinstance(title, str):
        short = " ".join(title[:1024].split())
        short = "".join(c for c in short if not unicodedata.category(c).startswith("C"))[:180].strip()
        if short and "://" not in short and "@" not in short and not _PRIVATE.search(unquote(short)):
            return short
    return urlsplit(url).hostname


class Library:
    """Single UI writer. SQLite row order provides recency without wall-clock writes."""
    def __init__(self, path: Path):
        path = Path(path)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.is_symlink():
            raise PermissionError("Unsafe browser library")
        fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise PermissionError("Unsafe browser library")
            if os.name == "posix":
                if info.st_uid != os.geteuid():
                    raise PermissionError("Unsafe browser library owner")
                if info.st_mode & 0o077:
                    os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        db = sqlite3.connect(path, timeout=.2)
        try:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA secure_delete=ON")
            db.execute("PRAGMA synchronous=NORMAL")
            for table in ("bookmarks", "history"):
                db.execute(f"CREATE TABLE IF NOT EXISTS {table} (url TEXT PRIMARY KEY, title TEXT NOT NULL)")
        except Exception:
            db.close()
            raise
        self._db = db

    def _rows(self, query):
        return [(_label(title, url), url) for title, url in self._db.execute(query) if _saved_url(url)]

    def bookmarks(self):
        return self._rows("SELECT title,url FROM bookmarks ORDER BY rowid DESC")

    def history(self):
        return self._rows("SELECT title,url FROM history ORDER BY rowid DESC LIMIT 300")

    def visit(self, title, url):
        url = _saved_url(url)
        if not url:
            return
        row = (_label(title, url), url)
        # Repeated title/load notifications should not dirty the flash.
        if self._db.execute("SELECT title,url FROM history ORDER BY rowid DESC LIMIT 1").fetchone() == row:
            return
        with self._db:
            self._db.execute("INSERT OR REPLACE INTO history(title,url) VALUES (?,?)", row)
            self._db.execute("DELETE FROM history WHERE rowid <= "
                             "(SELECT rowid FROM history ORDER BY rowid DESC LIMIT 1 OFFSET 300)")

    def starred(self, url):
        url = _saved_url(url)
        return bool(url and self._db.execute("SELECT 1 FROM bookmarks WHERE url=?", (url,)).fetchone())

    def toggle(self, title, url):
        url = _saved_url(url)
        if not url:
            return False
        with self._db:
            if self._db.execute("DELETE FROM bookmarks WHERE url=?", (url,)).rowcount:
                return False
            self._db.execute("INSERT INTO bookmarks(title,url) VALUES (?,?)", (_label(title, url), url))
        return True

    def clear_history(self):
        with self._db:
            self._db.execute("DELETE FROM history")

    def close(self):
        self._db.close()


class Stats(NamedTuple):
    timestamp: float
    pid: int
    codec: int
    width: int
    height: int
    hw: int
    sw: int
    direct: int


def parse_stats(line: str):
    """Numeric RKMPP or dav1d session counters. AV1 software has no scanout."""
    if not isinstance(line, str) or not re.fullmatch(r"[0-9]{1,20}(?: [0-9]{1,20}){7}\n?", line):
        return None
    us, pid, codec, w, h, hw, sw, direct = map(int, line.split())
    if (not 0 < us < 2**63 or not 0 < pid < 2**31 or codec not in (1, 264, 265)
            or (codec == 1 and (hw or direct))
            or min(w, h) < 32 or max(w, h) > 2560 or w*h > 2560*1440 or (w | h) & 1
            or max(hw, sw) >= 2**64 or direct > hw or not (hw or sw)):
        return None
    return Stats(us / 1_000_000, pid, codec, w, h, hw, sw, direct)
