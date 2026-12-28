"""Optional Bilibili web login. Call network functions on a worker.

Only the pending QR key lives in memory. The root-only session stores SESSDATA
alone. No browser profile, cross-domain callbacks, refresh tokens or redirects.
"""
import http.client
import json
import os
import re
import stat
import tempfile
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


class AccountError(ValueError):
    """Messages are safe to display. Never include remote payloads or URLs."""


_DIR = Path("/var/lib/slint-os-bili")
_API = "api.bilibili.com"
_PASSPORT = "passport.bilibili.com"
_QR = "/x/passport-login/web/qrcode/"
_FEED = "/x/web-interface/index/top/feed/rcmd"
_NAV = "/x/web-interface/nav"
_READ = {_FEED, _NAV, "/x/player/playurl", "/x/web-interface/view",
         "/x/web-interface/search/type", "/x/web-interface/popular"}
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
_TOKEN = re.compile(r"[A-Za-z0-9%._~+/=*-]{8,4096}")
_lock = threading.Lock()
_pending = None


def _private(info, directory=False):
    expected = stat.S_IFDIR | 0o700 if directory else stat.S_IFREG | 0o600
    return info.st_uid == 0 and info.st_mode == expected and (directory or info.st_nlink == 1)


def _session():
    try:
        if not _private(_DIR.lstat(), directory=True):
            return ""
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(_DIR / "session", flags), "rb") as f:
            if not _private(os.fstat(f.fileno())):
                return ""
            value = f.read(4097).decode("ascii")
            return value if _TOKEN.fullmatch(value) else ""
    except (OSError, UnicodeError):
        return ""


def _save(value):
    try:
        _DIR.mkdir(mode=0o700, exist_ok=True)
        if not _private(_DIR.lstat(), directory=True):
            raise AccountError("登录目录权限异常")
        fd, name = tempfile.mkstemp(dir=_DIR)
        try:
            with os.fdopen(fd, "wb") as f:
                os.fchmod(fd, 0o600)
                if not _private(os.fstat(fd)):
                    raise AccountError("登录文件权限异常")
                f.write(value.encode("ascii"))
                f.flush()
                os.fsync(fd)
            os.replace(name, _DIR / "session")
        finally:
            Path(name).unlink(missing_ok=True)
    except OSError:
        raise AccountError("无法保存登录，请重新扫码") from None


def _clear():
    try:
        if _private(_DIR.lstat(), directory=True):
            (_DIR / "session").unlink(missing_ok=True)
        else:
            raise AccountError("登录目录权限异常")
    except FileNotFoundError:
        pass
    except OSError:
        raise AccountError("无法清除本机登录") from None


def active():
    return bool(_session())


def cancel():
    """Invalidate a pending generation or poll without touching a saved login."""
    global _pending
    with _lock:
        _pending = None


def logout():
    global _pending
    with _lock:
        _pending = None
        _clear()


def _request(host, path, timeout, session=""):
    # Direct TLS only. http.client does not follow redirects or use proxy env.
    headers = {"User-Agent": _UA, "Referer": "https://www.bilibili.com/",
               "Accept": "application/json"}
    if host == _API and path.partition("?")[0] in _READ:
        if session:
            headers["Cookie"] = "SESSDATA=" + session
    elif host != _PASSPORT or path.partition("?")[0] not in (_QR + "generate", _QR + "poll"):
        raise AccountError("不支持的哔哩哔哩接口")
    conn = http.client.HTTPSConnection(host, timeout=timeout)
    try:
        conn.request("GET", path, headers=headers)
        with conn.getresponse() as res:
            if res.status != 200:
                raise AccountError("哔哩哔哩暂时无法访问")
            raw = res.read(2_000_001)
            if len(raw) > 2_000_000:
                raise AccountError("哔哩哔哩返回内容过大")
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                raise AccountError("哔哩哔哩返回异常")
            # Never persist the callback URL, other cookies or a refresh token.
            token = ""
            if host == _PASSPORT and path.startswith(_QR + "poll?"):
                for header in res.headers.get_all("Set-Cookie", []):
                    name, _, value = header.partition(";")[0].partition("=")
                    if name == "SESSDATA" and _TOKEN.fullmatch(value):
                        token = value
            return obj, token
    except AccountError:
        raise
    except (http.client.HTTPException, OSError, ValueError, RecursionError):
        raise AccountError("哔哩哔哩连接异常，请稍后重试") from None
    finally:
        conn.close()


def _url(url, host):
    if isinstance(url, str) and re.fullmatch(r"[!-~]{1,8192}", url) and not any(c in url for c in "\\#"):
        try:
            parts = urlsplit(url)
            if parts.scheme == "https" and parts.netloc == host:
                return parts
        except ValueError:
            pass
    raise AccountError("哔哩哔哩地址异常")


def get_json(url, timeout=8):
    """Read known web metadata endpoints anonymously or with the local login."""
    parts = _url(url, _API)
    if parts.path not in _READ:
        raise AccountError("不支持的哔哩哔哩接口")
    path = parts.path + ("?" + parts.query if parts.query else "")
    return _request(_API, path, timeout, _session())[0]


def _valid_qr(url, key):
    # Do not put the short-lived login URL into urlsplit's process-wide cache.
    if (not isinstance(url, str) or not isinstance(key, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{32}", key)
            or not re.fullmatch(r"[!-~]{1,2048}", url) or "#" in url or "\\" in url):
        return False
    endpoint, _, query = url.partition("?")
    try:
        params = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=6)
    except ValueError:
        return False
    if endpoint == "https://account.bilibili.com/h5/account-h5/auth/scan-web":
        if params.get("from") == [""]:
            del params["from"]
        return params == {"navhide": ["1"], "callback": ["close"], "qrcode_key": [key]}
    if endpoint in ("https://passport.bilibili.com/h5-app/passport/login/scan",
                    "https://passport.bilibili.com/h5-app/passport/login/scan/confirm",
                    "https://passport.bilibili.com/qrcode/h5/login"):
        return (params.get("callback", ["close"]) == ["close"]
                and params.get("qrcode_key", params.get("key")) == [key]
                and set(params) <= {"key", "qrcode_key", "navhide", "callback"})
    return False


def begin():
    global _pending
    marker = object()
    with _lock:
        _pending = marker
    obj, _ = _request(_PASSPORT, _QR + "generate", 6)
    data = obj.get("data")
    if obj.get("code") != 0 or not isinstance(data, dict):
        raise AccountError("暂时无法获取登录二维码")
    url, key = data.get("url"), data.get("qrcode_key")
    if not _valid_qr(url, key):
        raise AccountError("登录二维码无效")
    with _lock:
        if _pending is not marker:
            raise AccountError("扫码已取消")
        _pending = key
    return url, key


def poll(key):
    global _pending
    with _lock:
        if not isinstance(key, str) or key != _pending:
            return "expired"
    obj, token = _request(_PASSPORT, _QR + "poll?qrcode_key=" + key, 5)
    data = obj.get("data")
    if obj.get("code") != 0 or not isinstance(data, dict):
        raise AccountError("暂时无法确认登录")
    code = data.get("code")
    with _lock:
        if _pending != key:
            return "expired"
        if code in (86101, 86090):
            return "waiting" if code == 86101 else "confirm"
        _pending = None
        if code in (86038, 86039):
            return "expired"
        if code != 0 or not token:
            raise AccountError("未取得登录会话，请重新扫码")
        _save(token)
    return "ok"


def status():
    """Return a verified display name. A transport error must not log out."""
    session = _session()
    if not session:
        return ""
    try:
        obj, _ = _request(_API, _NAV, 5, session)
    except AccountError:
        return ""
    data = obj.get("data")
    data = data if isinstance(data, dict) else {}
    with _lock:
        if _session() != session:
            return ""
        if obj.get("code") == -101 or (obj.get("code") == 0 and data.get("isLogin") is False):
            _clear()
        elif obj.get("code") == 0 and data.get("isLogin") is True:
            name = data.get("uname")
            if isinstance(name, str):
                return " ".join(name.split())[:80]
    return ""


def _number(value):
    return value if type(value) is int and value > 0 else 0


def _cards(data, exclude):
    seen = set(exclude)
    result = []
    for item in data.get("item") or []:
        if not isinstance(item, dict) or item.get("goto") != "av":
            continue
        bvid, rights = item.get("bvid"), item.get("rights") or {}
        if (not isinstance(bvid, str) or not re.fullmatch(r"BV[A-Za-z0-9]{10}", bvid)
                or bvid in seen or item.get("ad_info") or item.get("is_upower_exclusive")
                or not isinstance(rights, dict) or rights.get("pay")):
            continue
        title, owner, stats = item.get("title"), item.get("owner"), item.get("stat")
        if not isinstance(title, str) or not isinstance(owner, dict) or not isinstance(stats, dict):
            continue
        pic = item.get("pic")
        if not isinstance(pic, str) or not re.fullmatch(r"(?:https?:)?//i[0-9]+\.hdslb\.com/[A-Za-z0-9_./%-]+", pic):
            pic = ""
        else:
            pic = "https://" + pic.split("//", 1)[1]
        views = _number(stats.get("view"))
        label = f"{views / 10000:.1f}万播放" if views >= 10000 else f"{views}播放"
        mins, secs = divmod(_number(item.get("duration")), 60)
        result.append({"bvid": bvid, "cid": str(_number(item.get("cid")) or ""),
                       "pic": pic, "title": " ".join(title.split())[:180],
                       "author": " ".join(str(owner.get("name") or "").split())[:80],
                       "meta": f"{label} · {mins}:{secs:02d}"})
        seen.add(bvid)
        if len(result) == 6:
            break
    if result:
        result[-1]["has_more"] = True
    return result


def recommend(page=1, exclude=()):
    session = _session()
    if not session:
        raise AccountError("请先扫码登录")
    path = f"{_FEED}?fresh_type=3&fresh_idx={max(1, int(page))}&ps=12"
    obj, _ = _request(_API, path, 6, session)
    data = obj.get("data")
    with _lock:
        if _session() != session:
            raise AccountError("登录状态已更新")
        if obj.get("code") == -101:
            _clear()
            raise AccountError("登录已失效，请重新扫码")
    if (obj.get("code") != 0 or not isinstance(data, dict) or not _number(data.get("mid"))
            or not isinstance(data.get("item"), list)):
        raise AccountError("个性推荐暂不可用")
    cards = _cards(data, exclude)
    if not cards:
        raise AccountError("暂时没有新的推荐")
    return cards
