"""Bounded import of user-selected source text. No JS runtime or linked resources."""
import heapq
import io
import os
import re
import time
import unicodedata
from urllib.parse import quote, unquote

import inbox
import music_library as library
import music_player as player


_LIMIT = inbox.MAX_JS_BYTES
_LARGE = "单个脚本不能超过 512 KiB"
_FORMAT = "请选择 UTF-8 编码的 JS 脚本文件"
_NETWORK = "无法获取脚本，请检查直链、网络或文件格式"
_LOCAL = "无法读取收件箱中的 JS 脚本，请刷新后重试"
_TYPES = {"text/plain", "text/javascript", "application/javascript",
          "application/x-javascript", "application/ecmascript", "text/ecmascript"}


class SourceError(ValueError):
    """Only fixed messages may be displayed. Never echo a URL, path or response."""


def _source_url(url):
    # Use the same bound as the private script store, before parsing or DNS.
    if (not isinstance(url, str) or len(url) > 4096
            or any(c.isspace() or unicodedata.category(c).startswith("C") for c in url)):
        raise SourceError("请输入有效的脚本直链")
    try:
        p = library.web_url(url)
    except library.LibraryError:
        raise SourceError("请输入 HTTPS 或家庭局域网脚本直链") from None
    # Extensionless subscription endpoints are normal. Known media inputs
    # belong to the personal library and must not cause a script request.
    ext = unquote(p.path).rpartition(".")[-1].lower()
    if ext in library._AUDIO or ext in library._LIST:
        raise SourceError(_FORMAT)
    return p


def links(url: str) -> str:
    """Return only a syntactically valid host for display. No DNS on the UI thread."""
    try:
        return _source_url(url).hostname
    except SourceError:
        return ""


# Sniff the first statement after optional LX headers, directives or comments.
# This is a file-format check, never a claim of JS validity or trustworthiness.
_SKIP = re.compile(r"""\s+|;+|//[^\r\n]*|/\*.*?\*/|["']use strict["']""", re.S)
_START = re.compile(
    r"""(?x)
        (?:export\s+(?:default\s+)?)?
        (?:
            (?:const|let|var)\s*(?:\{|\[|[^\W\d][\w$]*\s*[=;,]|\$[\w$]*\s*[=;,])
          | (?:async\s+)?function\b\s*\*?\s*[\w$]*\s*\(
          | class\s+[\w$]+\s*(?:extends\b|\{)
          | import\s*(?:[\{*'"]|[\w$]+\s+from\b)
        )
      | [!+~(-]*\s*(?:async\s+)?(?:function\b\s*[\w$]*\s*\(|\([^)]*\)\s*=>)
      | (?:[^\W\d]|\$)[\w$]*(?:\s*(?:\.[\w$]+|\[['"][\w$]+['"]\]))*\s*(?:\(|=(?!=))
    """)


def _script(data):
    if len(data) > _LIMIT:
        raise SourceError(_LARGE)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError:
        raise SourceError(_FORMAT) from None
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", text):
        raise SourceError(_FORMAT)
    pos = 0
    while match := _SKIP.match(text, pos):
        pos = match.end()
    if not _START.match(text, pos, pos + 4096):
        raise SourceError(_FORMAT)
    return text


def fetch(url: str, cancelled=lambda: False) -> str:
    """Fetch only the user's explicit URL, with the library's DNS and TLS policy."""
    p = _source_url(url)
    deadline = time.monotonic() + 12
    out = io.BytesIO()
    try:
        library._check(cancelled, deadline)
        library._download(p, "", out, cancelled, deadline, accepts=_TYPES.__contains__,
                          limit=_LIMIT, large=_LARGE)
    except library.LibraryError as exc:
        message = str(exc) if str(exc) in (_LARGE, "已取消") else _NETWORK
    except Exception:
        message = _NETWORK
    else:
        return _script(out.getvalue())
    raise SourceError(message)


def _filename(name):
    # _name expects a percent-encoded upload header, whereas scandir names
    # have already been decoded. Do not reinterpret a literal '%' or normalize
    # a different on-disk name into one we would silently open.
    return (isinstance(name, str) and len(name) <= 240 and name.lower().endswith(".js")
            and inbox._name(quote(name, safe="")) == name)


def _candidates(entries, uid):
    for entry in entries:
        try:
            if not _filename(entry.name):
                continue
            info = entry.stat(follow_symlinks=False)
            if player._identity(info, uid)[-1] <= _LIMIT:
                yield info.st_mtime_ns, entry.name
        except (OSError, ValueError):
            continue


def local_names() -> tuple[str, ...]:
    """List up to twenty recent safe names without reading any file contents."""
    try:
        with player._folder() as (folder, uid), os.scandir(folder) as entries:
            return tuple(name for _, name in heapq.nlargest(20, _candidates(entries, uid)))
    except FileNotFoundError:
        return ()
    except (OSError, ValueError, KeyError, ImportError):
        raise SourceError(_LOCAL) from None


def read_local(name: str) -> str:
    try:
        if not _filename(name):
            raise ValueError
        with player._folder() as (folder, uid), player._pinned(folder, uid, name, _LIMIT) as fd:
            before = player._identity(os.fstat(fd), uid)
            data = os.pread(fd, _LIMIT + 1, 0)
            if len(data) != before[-1] or before != player._identity(os.fstat(fd), uid):
                raise ValueError
    except (OSError, ValueError, KeyError, ImportError):
        raise SourceError(_LOCAL) from None
    return _script(data)
