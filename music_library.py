"""Read an explicitly supplied personal library. No discovery, cookies or player URLs."""
from contextlib import contextmanager
from dataclasses import dataclass, field
import http.client
import io
import ipaddress
import json
import math
import os
import re
import socket
import ssl
import tempfile
import threading
import time
import unicodedata
from typing import Union
from urllib.parse import SplitResult, quote, unquote, urljoin, urlsplit


MAX_BYTES = 48 << 20
MAX_LIST = 1 << 20
MAX_TRACKS = 1000
_AUDIO = {"mp3", "m4a", "aac", "wav", "flac", "ogg", "opus"}
_LIST = {"m3u", "m3u8"}
_GLOBAL_V6 = ipaddress.ip_network("2000::/3")
_LAN = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
_DNS_SLOTS = threading.BoundedSemaphore(2)
_INVALID = "请输入个人曲库的 M3U、M3U8 歌单或音频直链"
_HOST = "此地址不可用，公网请使用 HTTPS，局域网请使用家庭 NAS 地址"
_FORMAT = "文件格式不符，请使用普通歌单或支持的音频文件"
_NETWORK = "无法连接曲库，请检查网络、证书或链接是否过期"
_TIMEOUT = "连接曲库超时，请稍后重试"


class LibraryError(Exception):
    """Only fixed, user-facing messages cross the library boundary."""


class ReferenceRejected(LibraryError):
    """The media host rejected a reference before it supplied any data."""


@dataclass(frozen=True)
class Track:
    title: str
    url: str = field(repr=False)
    ext: str
    _ip: str = field(default="", repr=False, compare=False)


@dataclass(frozen=True)
class RemoteTrack:
    """A public or LAN audio address resolved by a user-enabled LX script.

    Not tied to a connected playlist. The extension may be unknown ("") and is
    sniffed from the first bytes; redirects are followed for this class only.
    """
    title: str
    url: str = field(repr=False)
    ext: str = ""
    item: object = field(default=None, repr=False, compare=False)
    details: tuple = field(default=(), repr=False, compare=False)
    platform: str = field(default="", repr=False, compare=False)
    song_id: int | str | None = field(default=None, repr=False, compare=False)


def detect_ext(head):
    """Best-effort container guess from leading bytes for script-resolved audio."""
    if not isinstance(head,(bytes,bytearray)) or len(head) < 12:
        return ""
    if head[:4] == b"fLaC":
        return "flac"
    if head[:4] == b"OggS":
        return "ogg"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[4:8] == b"ftyp":
        return "m4a"
    if head[:3] == b"ID3":
        return "mp3"
    if head[0] == 0xff and head[1] & 0xe0 == 0xe0:
        return "aac" if (head[1] & 0x06) == 0 else "mp3"
    return ""


def _check(cancelled, deadline):
    if cancelled():
        raise LibraryError("已取消")
    if time.monotonic() > deadline:
        raise LibraryError(_TIMEOUT)


def _address(ip, https, allow_http_public=False):
    # IPv4-mapped IPv6, transition tunnels and special-purpose networks are
    # deliberately outside the supported NAS / public HTTPS address space.
    if ip.version == 4 and any(ip in net for net in _LAN):
        return "lan"
    if ((not https and not allow_http_public) or not ip.is_global or ip.is_multicast
            or ip.is_reserved or ip.is_link_local or ip.is_loopback
            or str(ip) == "168.63.129.16"
            or (ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo
                                     or ip.is_site_local or ip not in _GLOBAL_V6))):
        raise LibraryError(_HOST)
    return "public"


def web_url(raw: str) -> SplitResult:
    """Check and canonicalize a web URL. Hostnames still need _response's IP checks."""
    if (not isinstance(raw, str) or not 1 <= len(raw) <= 8192 or "\\" in raw or "#" in raw
            or re.search(r"[\x00-\x1f\x7f]|%(?![a-fA-F0-9]{2})|%(?:00|0a|0d|5c)", raw, re.I)):
        raise LibraryError(_INVALID)
    try:
        p = urlsplit(raw)
        if (p.scheme not in ("http", "https") or not p.hostname or "@" in p.netloc
                or "%" in p.netloc or p.netloc.endswith(":") or p.port == 0
                or not (p.path or "/").startswith("/") or p.path.startswith("//")):
            raise LibraryError(_INVALID)
        host = p.hostname.encode("idna").decode("ascii").lower()
        if (len(host) > 253 or host.split(".")[0] in ("localhost", "metadata", "instance-data")
                or host.endswith((".localhost", ".localhost.localdomain"))):
            raise LibraryError(_HOST)
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            if (any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                    for label in host.split("."))
                    or re.fullmatch(r"(?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+))*", host)):
                raise LibraryError(_HOST) from None
        else:
            _address(ip, p.scheme == "https")
            host = f"[{ip}]" if ip.version == 6 else str(ip)
        if p.port and p.port != (443 if p.scheme == "https" else 80):
            host += f":{p.port}"
        safe = "/%:@!$&'()*+,;=-._~"
        path = quote(p.path or "/", safe=safe)
        query = quote(p.query, safe=safe+"?[]")
        url = p._replace(netloc=host, path=path, query=query).geturl()
        if len(url) > 8192:
            raise LibraryError(_INVALID)
        return urlsplit(url)
    except (ValueError, UnicodeError):
        raise LibraryError(_INVALID) from None


def _url(raw):
    p = web_url(raw)
    try:
        filename = unquote(p.path.rsplit("/", 1)[-1], errors="strict")
        name, _, ext = filename.rpartition(".")
        if not name.strip() or "/" in filename or ext.lower() not in _AUDIO | _LIST:
            raise LibraryError(_INVALID)
        return p, name, ext.lower()
    except (ValueError, UnicodeError):
        raise LibraryError(_INVALID) from None


def _resolve(p, cancelled, deadline, allow_http_public=False):
    try:
        return (ipaddress.ip_address(p.hostname),)
    except ValueError:
        pass
    # libc DNS is blocking and has no portable timeout. Bound both the wait
    # and the number of outstanding calls if the resolver is unavailable.
    if not _DNS_SLOTS.acquire(blocking=False):
        raise LibraryError(_TIMEOUT)
    done, results = threading.Event(), []

    def lookup():
        try:
            results.extend(socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80),
                                              type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP))
        except Exception:
            pass
        finally:
            _DNS_SLOTS.release()
            done.set()

    try:
        threading.Thread(target=lookup, daemon=True).start()
    except RuntimeError:
        _DNS_SLOTS.release()
        raise
    until = min(deadline, time.monotonic() + 5)
    while not done.wait(.1):
        _check(cancelled, until)
    if not results:
        raise LibraryError(_NETWORK)
    ips = tuple(dict.fromkeys(ipaddress.ip_address(row[4][0]) for row in results))
    if len({_address(ip, p.scheme == "https", allow_http_public) for ip in ips}) != 1:
        raise LibraryError(_HOST)
    return ips[:3]


@contextmanager
def _interruptible(sock, cancelled, deadline):
    # A per-read timeout alone does not bound slowly trickled HTTP headers
    # or chunk extensions. Wake a blocked reader on stop or overall timeout.
    done = threading.Event()

    def monitor():
        while not done.wait(.2):
            try:
                _check(cancelled, deadline)
            except Exception:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                return

    threading.Thread(target=monitor, daemon=True).start()
    try:
        yield
    finally:
        done.set()
        _check(cancelled, deadline)


@contextmanager
def _response(p, pinned, cancelled, deadline, *, user_agent="", allow_http_public=False,
              method="GET", headers=None, body=None, timeout=3.0):
    # Connect only to numeric, vetted addresses. Never resolve a second time
    # in an HTTP client, follow a Location, or inherit proxy settings.
    https = p.scheme == "https"
    port = p.port or (443 if https else 80)
    ips = (ipaddress.ip_address(pinned),) if pinned else _resolve(p, cancelled, deadline, allow_http_public)
    for ip in ips:
        _address(ip, https, allow_http_public)
        _check(cancelled, deadline)
        sock = socket.socket(socket.AF_INET if ip.version == 4 else socket.AF_INET6,
                             socket.SOCK_STREAM)
        try:
            sock.settimeout(timeout)
            sock.connect((str(ip), port))
            break
        except OSError:
            sock.close()
    else:
        raise LibraryError(_NETWORK)
    with sock:
        if https:
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=p.hostname)
        with sock, _interruptible(sock, cancelled, deadline):
            conn = http.client.HTTPConnection(p.hostname, port, timeout=timeout)
            conn.sock, conn.auto_open = sock, False
            try:
                _check(cancelled, deadline)
                target = p.path + ("?" + p.query if p.query else "")
                request_headers = {"Host": p.netloc, "Connection": "close", "Accept-Encoding": "identity"}
                if user_agent:
                    if not isinstance(user_agent, str) or not re.fullmatch(r"[ -~]{1,256}", user_agent):
                        raise LibraryError(_INVALID)
                    request_headers["User-Agent"] = user_agent
                if headers:
                    for name, value in headers.items():
                        if str(name).lower() not in ("host","connection","accept-encoding",
                                                     "content-length","transfer-encoding"):
                            request_headers[name] = value
                conn.request(method, target, body=body, headers=request_headers)
                with conn.getresponse() as response:
                    yield response, str(ip)
            finally:
                conn.close()


def _download(p, pinned, out, cancelled, deadline, *, accepts, limit, large):
    with _response(p, pinned, cancelled, deadline) as (r, ip):
        if 300 <= r.status < 400:
            raise LibraryError("不支持跳转链接，请使用文件直链")
        if r.status != 200:
            raise LibraryError(_NETWORK)
        mime = r.getheader("Content-Type", "").split(";")[0].strip().lower()
        if (mime not in ("", "application/octet-stream", "binary/octet-stream")
                and not accepts(mime)):
            raise LibraryError(_FORMAT)
        length = r.getheader("Content-Length")
        transfer = r.getheader("Transfer-Encoding", "").lower()
        if (r.getheader("Content-Encoding", "identity").lower() != "identity"
                or transfer not in ("", "chunked") or (transfer and length is not None)):
            raise LibraryError(_FORMAT)
        if length is not None:
            if not re.fullmatch(r"[0-9]{1,16}", length):
                raise LibraryError(_FORMAT)
            length = int(length)
            if length > limit:
                raise LibraryError(large)
        if hasattr(out, "begin_audio"):
            out.begin_audio(length)
        size = 0
        while True:
            _check(cancelled, deadline)
            block = r.read1(min(65536, limit + 1 - size))
            if not block:
                break
            size += len(block)
            if size > limit:
                raise LibraryError(large)
            out.write(block)
        _check(cancelled, deadline)
        if not size or (length is not None and length != size):
            raise LibraryError("文件不完整，请重新加载")
        return ip


def _fetch(p, pinned, out, audio, cancelled, deadline):
    def accepts(mime):
        if audio:
            return mime.startswith("audio/") or mime in ("application/ogg", "application/mp4")
        return mime in ("text/plain", "application/vnd.apple.mpegurl", "application/x-mpegurl",
                        "application/mpegurl", "audio/mpegurl", "audio/x-mpegurl")

    return _download(p, pinned, out, cancelled, deadline, accepts=accepts,
                     limit=MAX_BYTES if audio else MAX_LIST,
                     large="单曲不能超过 48 MB" if audio else "歌单不能超过 1 MB")


_REDIRECTS = 3


def _remote_audio(url, out, cancelled, deadline):
    """Stream one audio address returned by an enabled LX script.

    Public HTTP and HTTPS are both accepted (many music CDNs use plain HTTP);
    private, loopback and link-local targets stay excluded. At most three
    redirects are followed, each one re-validated by the same rules.
    """
    p = web_url(url)
    for hop in range(_REDIRECTS + 1):
        with _response(p, "", cancelled, deadline, allow_http_public=True, timeout=6.0) as (r, ip):
            if r.status in (301, 302, 303, 307, 308):
                location = r.getheader("Location", "")
                if hop == _REDIRECTS or not location or len(location) > 4096:
                    raise LibraryError(_NETWORK)
                try:
                    p = web_url(urljoin(p.geturl(), location))
                except LibraryError:
                    raise LibraryError(_HOST) from None
                continue
            if r.status in (401, 403, 404, 410):
                raise ReferenceRejected(_NETWORK)
            if r.status != 200:
                raise LibraryError(_NETWORK)
            mime = r.getheader("Content-Type", "").split(";")[0].strip().lower()
            if (mime and not mime.startswith("audio/") and mime not in ("application/ogg", "application/mp4")
                    and not mime.endswith("octet-stream")):
                raise LibraryError(_FORMAT)
            length = r.getheader("Content-Length")
            transfer = r.getheader("Transfer-Encoding", "").lower()
            if (r.getheader("Content-Encoding", "identity").lower() != "identity"
                    or transfer not in ("", "chunked") or (transfer and length is not None)):
                raise LibraryError(_FORMAT)
            if length is not None:
                if not re.fullmatch(r"[0-9]{1,16}", length):
                    raise LibraryError(_FORMAT)
                length = int(length)
                if length > MAX_BYTES:
                    raise LibraryError("单曲不能超过 48 MB")
            if hasattr(out, "begin_audio"):
                out.begin_audio(length)
            size = 0
            while True:
                _check(cancelled, deadline)
                block = r.read1(min(65536, MAX_BYTES + 1 - size))
                if not block:
                    break
                size += len(block)
                if size > MAX_BYTES:
                    raise LibraryError("单曲不能超过 48 MB")
                out.write(block)
            _check(cancelled, deadline)
            if not size or (length is not None and length != size):
                raise LibraryError("文件不完整，请重新加载")
            return ip
    raise LibraryError(_NETWORK)


def fetch_remote(url, out, cancelled, deadline):
    try:
        return _remote_audio(url, out, cancelled, deadline)
    except LibraryError:
        raise
    except TimeoutError:
        raise LibraryError(_TIMEOUT) from None
    except Exception:
        raise LibraryError(_NETWORK) from None


_RESOURCE_ERROR = "仅支持已连接个人曲库的同源文件"
_IMAGES = {"png": b"\x89PNG\r\n\x1a\n", "jpg": b"\xff\xd8\xff", "jpeg": b"\xff\xd8\xff"}


def _resource_url(url, library_url, extensions):
    try:
        origin, _, _ = _url(library_url)
        p = web_url(url)
        if (p.scheme, p.netloc) != (origin.scheme, origin.netloc):
            raise LibraryError(_RESOURCE_ERROR)
        path = unquote(p.path, errors="strict")
        name, _, ext = path.rsplit("/", 1)[-1].rpartition(".")
        ext = ext.lower()
        if (not name.strip() or ext not in extensions or not p.path.lower().endswith("." + ext)
                or any(part in (".", "..") for part in path.split("/"))
                or re.search(r"%(?:25|2f)", p.path, re.I)):
            raise LibraryError(_RESOURCE_ERROR)
        return p, ext
    except (LibraryError, ValueError):
        raise LibraryError(_RESOURCE_ERROR) from None


def metadata_url(url: str, *, library_url: str) -> SplitResult:
    """Validate an absolute JSON URL against the host's connected library."""
    return _resource_url(url, library_url, ("json",))[0]


def _json_float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError
    return result


def _resource(url, library_url, pinned, cancelled, *, image):
    """Only the application supplies library_url and pinned. Never fall back to DNS."""
    deadline = time.monotonic() + 5
    try:
        _check(cancelled, deadline)
        p, ext = _resource_url(url, library_url, _IMAGES if image else ("json",))
        if not isinstance(pinned, str) or not pinned or "%" in pinned:
            raise LibraryError(_RESOURCE_ERROR)
        ip = ipaddress.ip_address(pinned)
        _address(ip, p.scheme == "https")
        try:
            literal = ipaddress.ip_address(p.hostname)
        except ValueError:
            literal = None
        if literal is not None and literal != ip:
            raise LibraryError(_RESOURCE_ERROR)
        out = io.BytesIO()
        if image:
            mimes = ("image/png",) if ext == "png" else ("image/jpeg", "image/jpg")
        else:
            mimes = ("application/json", "text/json", "text/plain")
        _download(p, str(ip), out, cancelled, deadline, limit=(1 << 20) if image else (64 << 10),
                  accepts=mimes.__contains__, large="封面不能超过 1 MiB" if image else "元数据不能超过 64 KiB")
        data = out.getvalue()
        if image:
            if not data.startswith(_IMAGES[ext]):
                raise LibraryError(_RESOURCE_ERROR)
            return data, ext
        value = json.loads(data.decode("utf-8-sig"), parse_constant=_json_float, parse_float=_json_float)
        _check(cancelled, deadline)
        if isinstance(value, (dict, list)):
            return value
    except LibraryError as exc:
        if str(exc) == "已取消":
            raise
    except Exception:
        pass
    raise LibraryError("无法读取当前个人曲库的封面" if image else "无法读取当前个人曲库的 JSON 元数据")


def metadata(url: str, *, library_url: str, pinned: str, cancelled=lambda: False) -> Union[dict, list]:
    """Read a JSON object or array from the connected library's pinned address."""
    return _resource(url, library_url, pinned, cancelled, image=False)


def artwork(url: str, *, library_url: str, pinned: str, cancelled=lambda: False) -> tuple[bytes, str]:
    """Return the limited JPEG or PNG bytes and lowercase extension without a dot."""
    return _resource(url, library_url, pinned, cancelled, image=True)


def _title(value):
    text = " ".join("".join(c for c in value if not unicodedata.category(c).startswith("C")).split())
    if not text or "://" in text or "?" in text:
        return "未命名曲目"
    return text[:160]


def _load(url, cancelled):
    deadline = time.monotonic() + 15
    _check(cancelled, deadline)
    p, name, ext = _url(url.strip(" ") if isinstance(url, str) else url)
    if ext in _AUDIO:
        # No media request or metadata probe on import. A plain HTTP host
        # must first prove it resolves exclusively into RFC1918 space.
        ip = str(_resolve(p, cancelled, deadline)[0]) if p.scheme == "http" else ""
        return (Track(_title(name), p.geturl(), ext, ip),)
    data = io.BytesIO()
    ip = _fetch(p, "", data, False, cancelled, deadline)
    try:
        text = data.getvalue().decode("utf-8-sig")
    except UnicodeError:
        if ext == "m3u8":
            raise LibraryError("请使用 UTF-8 编码的 M3U8 歌单") from None
        try:
            text = data.getvalue().decode("gb18030")
        except UnicodeError:
            raise LibraryError(_FORMAT) from None
    if "\x00" in text:
        raise LibraryError(_FORMAT)
    tracks, title = [], ""
    for raw in text.splitlines():
        _check(cancelled, deadline)
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            if line.upper().startswith("#EXT-X-"):
                raise LibraryError("仅支持普通歌单，不能使用 HLS 直播或分片")
            if line.upper().startswith("#EXTINF:"):
                title = line.partition(",")[2].strip()
            continue
        if len(tracks) >= MAX_TRACKS:
            raise LibraryError("歌单最多支持 1000 首")
        if len(line) > 8192 or "\t" in line or line.startswith("///") or "<" in line or ">" in line:
            raise LibraryError(_FORMAT)
        item, name, kind = _url(urljoin(p.geturl(), line))
        if (p.scheme, p.netloc) != (item.scheme, item.netloc):
            raise LibraryError("歌单仅支持同一协议、主机和端口的曲目")
        if kind not in _AUDIO:
            raise LibraryError("歌单不能嵌套其他歌单")
        tracks.append(Track(_title(title or name), item.geturl(), kind, ip))
        title = ""
    if not tracks:
        raise LibraryError("歌单中没有可播放的曲目")
    return tuple(tracks)


def _matches(ext, head):
    if ext == "m4a":
        return head[4:8] == b"ftyp"
    if ext == "wav":
        return head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    if ext in ("mp3", "aac"):
        return head.startswith(b"ID3") or (len(head) >= 2 and head[0] == 255 and head[1] & 224 == 224)
    return head.startswith(b"fLaC" if ext == "flac" else b"OggS")


def _track_url(track, cancelled, deadline):
    _check(cancelled, deadline)
    if not isinstance(track, Track):
        raise LibraryError(_INVALID)
    p, _, ext = _url(track.url)
    if ext not in _AUDIO or ext != track.ext:
        raise LibraryError(_INVALID)
    return p


def _open_track(track, cancelled):
    deadline = time.monotonic() + 90
    if isinstance(track, RemoteTrack):
        tmp = (os.fdopen(os.memfd_create("remote-audio", os.MFD_CLOEXEC), "w+b")
               if hasattr(os, "memfd_create") else tempfile.TemporaryFile(buffering=0))
        with tmp:
            fetch_remote(track.url, tmp, cancelled, deadline)
            tmp.seek(0)
            head = tmp.read(16)
            ext = (track.ext or "").lower()
            if ext not in _AUDIO:
                ext = detect_ext(head)
            if not ext or not _matches(ext, head):
                raise LibraryError(_FORMAT)
            if os.name == "posix":
                return open(f"/proc/self/fd/{tmp.fileno()}", "rb", buffering=0)
            tmp.seek(0)
            return os.fdopen(os.dup(tmp.fileno()), "rb", buffering=0)
    p = _track_url(track, cancelled, deadline)
    # Linux memfd avoids reserving space on /run or writing to flash.
    tmp = (os.fdopen(os.memfd_create("personal-audio", os.MFD_CLOEXEC), "w+b")
           if hasattr(os, "memfd_create") else tempfile.TemporaryFile(buffering=0))
    with tmp:
        _fetch(p, track._ip, tmp, True, cancelled, deadline)
        tmp.seek(0)
        if not _matches(track.ext, tmp.read(12)):
            raise LibraryError(_FORMAT)
        _check(cancelled, deadline)
        if os.name == "posix":
            return open(f"/proc/self/fd/{tmp.fileno()}", "rb", buffering=0)
        tmp.seek(0)
        return os.fdopen(os.dup(tmp.fileno()), "rb", buffering=0)


def _safe(fn, value, cancelled):
    try:
        return fn(value, cancelled)
    except ReferenceRejected:
        raise
    except LibraryError as exc:
        message = str(exc)
    except TimeoutError:
        message = _TIMEOUT
    except Exception:
        message = _NETWORK
    raise LibraryError(message)


def load(url, cancelled=lambda: False) -> tuple[Track, ...]:
    return _safe(_load, url, cancelled)


def open_track(track, cancelled=lambda: False):
    """Return a seekable file at offset zero. The caller owns and closes it."""
    return _safe(_open_track, track, cancelled)
