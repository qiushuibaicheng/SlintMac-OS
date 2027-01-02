"""Bilibili metadata and progressive playback. No graphics dependencies."""
import html
from fractions import Fraction
import json
import re
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"


_bili_cookies = {"b3": "", "b4": ""}

def get_bili_cookie():
    if _bili_cookies["b3"] and _bili_cookies["b4"]:
        return f"buvid3={_bili_cookies['b3']}; buvid4={_bili_cookies['b4']}"
    try:
        req = urllib.request.Request("https://api.bilibili.com/x/frontend/finger/spi", headers={"User-Agent": UA})
        spi = json.loads(urllib.request.urlopen(req, timeout=6).read().decode("utf-8"))
        _bili_cookies["b3"] = spi.get("data", {}).get("b_3", "")
        _bili_cookies["b4"] = spi.get("data", {}).get("b_4", "")
    except Exception:
        pass
    return f"buvid3={_bili_cookies['b3']}; buvid4={_bili_cookies['b4']}"


def fmt_views(n):
    try:
        n = int(n)
    except Exception:
        return str(n)
    return f"{n/10000:.1f}万播放" if n >= 10000 else f"{n}播放"

def fmt_dur(sec):
    if isinstance(sec, str) and ":" in sec:
        return sec
    try:
        m, s = divmod(int(sec), 60)
        return f"{m}:{s:02d}"
    except Exception:
        return str(sec)


def fetch_bili_popular(page=1):
    # Share one page numbering scheme between the picker and the player.
    # Paid entries have public covers but no anonymous playback URL.
    batch, slot = divmod(max(0, page - 1), 3)
    url = f"https://api.bilibili.com/x/web-interface/popular?ps=18&pn={batch+1}"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://www.bilibili.com"})
    data = json.loads(urllib.request.urlopen(req, timeout=8).read().decode("utf-8"))
    if data.get("code", 0) != 0 or "list" not in (data.get("data") or {}):
        raise ValueError("热门列表暂不可用")
    visible = [v for v in data["data"]["list"][:18]
               if v.get("bvid") and not (v.get("rights") or {}).get("pay")
               and not v.get("is_upower_exclusive")]
    start = (len(visible) * slot + 2) // 3
    end = (len(visible) * (slot + 1) + 2) // 3
    raw = visible[start:end]

    def build_one(v):
        bvid = str(v.get("bvid", ""))
        return {
            "title": v.get("title", ""),
            "author": v.get("owner", {}).get("name", ""),
            "meta": f"{fmt_views(v.get('stat', {}).get('view', 0))} · {fmt_dur(v.get('duration', 0))}",
            "bvid": bvid,
            "cid": str(v.get("cid", "")),
            "pic": v.get("pic", ""),
        }

    result = [build_one(v) for v in raw]
    if result:
        result[-1]["has_more"] = end < len(visible) or not data["data"].get("no_more", False)
    return result

def fetch_bili_search(keyword, page=1):
    kw = urllib.parse.quote(keyword.strip())
    url = f"https://api.bilibili.com/x/web-interface/search/type?search_type=video&keyword={kw}&page={page}&page_size=6"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Referer": "https://search.bilibili.com/",
            "Cookie": get_bili_cookie(),
        },
    )
    data = json.loads(urllib.request.urlopen(req, timeout=8).read().decode("utf-8"))
    if data.get("code", 0) != 0 or not isinstance(data.get("data"), dict):
        raise ValueError("搜索暂不可用")
    raw = (data["data"].get("result") or [])[:6]

    def build_one(v):
        bvid = str(v.get("bvid", ""))
        title = html.unescape(re.sub(r"<[^>]+>", "", v.get("title", "")))
        return {
            "title": title,
            "author": v.get("author", ""),
            "meta": f"{fmt_views(v.get('play', 0))} · {fmt_dur(v.get('duration', ''))}",
            "bvid": bvid,
            "cid": str(v.get("cid") or ""),
            "pic": v.get("pic", ""),
        }

    return [build_one(v) for v in raw]

def _dash_url(track):
    # The primary may be a port-8082 edge. Prefer an HTTPS CDN on 443 from
    # this exact representation to downgrading the picture or losing audio.
    backups = track.get("backupUrl") or track.get("backup_url") or []
    urls = [track.get("baseUrl") or track.get("base_url")]
    if isinstance(backups, list):
        urls.extend(backups[:8])
    edge = None
    for url in urls:
        if (not isinstance(url, str) or len(url) > 15500 or "\\" in url
                or not re.fullmatch(r"[!-~]+", url)):
            continue
        try:
            u = urllib.parse.urlsplit(url)
            if (u.scheme != "https" or u.username is not None or not u.hostname or
                    not u.hostname.endswith((".bilivideo.com", ".bilivideo.cn", ".hdslb.com"))):
                continue
            if u.port in (443, None):
                return url
            if u.port == 8082 and u.hostname.endswith(".bilivideo.cn"):
                edge = edge or url
        except ValueError:
            continue
    return edge


def _sdr_track(track):
    # A codec in the ordinary quality tier can still carry HDR metadata.
    for key in ("hdr", "is_hdr", "isHdr", "hdr_type", "hdrType"):
        if track.get(key) and str(track[key]).lower() not in ("0", "false", "sdr"):
            return False
    for key in ("bitDepth", "bit_depth"):
        if track.get(key) is not None and str(track[key]) != "8":
            return False
    for key in ("colorTransfer", "color_transfer", "color_trc", "transferCharacteristics"):
        if str(track.get(key)).lower() in ("16", "18", "smpte2084", "arib-std-b67", "pq", "hlg"):
            return False
    return True


def select_dash(data):
    """Use actual SDR tracks offered to this account, never the quality menu."""
    if not isinstance(data, dict) or data.get("is_preview") or data.get("is_drm"):
        return None
    dash = data.get("dash") or {}
    videos, audio = [], []
    for v in dash.get("video") or ():
        try:
            qn = int(v["id"])
            width, height = int(v["width"]), int(v["height"])
            fps = float(Fraction(str(v.get("frameRate") or v.get("frame_rate") or 0)))
            codec = v.get("codecs", "").lower()
            # AVC Baseline/Main/Extended/High and HEVC Main are 8-bit.
            avc = bool(re.fullmatch(r"avc[13]\.(?:42|4d|58|64)[0-9a-f]{4}", codec))
            if not avc and not codec.startswith(("hvc1.1.", "hev1.1.")):
                continue
            pixels = width * height
            if (not 0 <= fps <= 60.1 or min(width, height) < 32 or (width | height) & 1 or
                    v.get("drm") or v.get("ContentProtection") or not _sdr_track(v)):
                continue
            # The 4K tier also carries smaller originals. Check the actual
            # dimensions in either orientation before accepting such a track.
            if qn == 120:
                if (max(width, height) > 2560 or pixels > 2560 * 1440 or
                        (max(width, height) <= 1920 and pixels <= 1920 * 1088)):
                    continue
            elif qn not in (64, 74, 80, 112, 116) or max(width, height) > 1920 or pixels > 1920 * 1088:
                continue
            url = _dash_url(v)
            if url:
                high_fps = fps >= 45 if fps else qn in (74, 116)
                videos.append(((qn >= 80, high_fps, pixels, qn, avc), url))
        except (ValueError, KeyError, TypeError, ZeroDivisionError, OverflowError, AttributeError):
            continue
    for a in dash.get("audio") or ():
        if not isinstance(a, dict) or not str(a.get("codecs")).lower().startswith("mp4a.40."):
            continue
        url = _dash_url(a)
        if url and not a.get("drm") and not a.get("ContentProtection"):
            audio.append(({"30232": 3, "30280": 2, "30216": 1}.get(str(a.get("id")), 0), url))
    if videos and audio:
        return max(videos)[1] + "\t" + max(audio)[1]


def _first_cid(bvid):
    # Search rows usually omit the playback ID. The small player page list
    # remains available when the full video detail request fails (HTTP 412).
    for path in ("player/pagelist", "web-interface/view"):
        req = urllib.request.Request(
            f"https://api.bilibili.com/x/{path}?bvid={bvid}",
            headers={"User-Agent": UA, "Referer": "https://www.bilibili.com/"})
        try:
            with urllib.request.urlopen(req, timeout=3) as response:
                raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                continue
            result = json.loads(raw)
            if not isinstance(result, dict) or result.get("code", 0) != 0:
                continue
            data = result.get("data")
            if isinstance(data, list):
                data = data[0] if data else None
            cid = str(data.get("cid") or "") if isinstance(data, dict) else ""
            if re.fullmatch(r"[1-9][0-9]{0,19}", cid):
                return cid
        except (OSError, ValueError):
            continue
    return ""


def fetch_bili_play_url(bvid, cid, *, progressive=False):
    import bili_account
    if not re.fullmatch(r"BV[A-Za-z0-9]{10}", str(bvid)):
        return None
    if not cid:
        cid = _first_cid(bvid)
    if not re.fullmatch(r"[0-9]{1,20}", str(cid)):
        return None
    if not progressive and bili_account.active():
        query = urllib.parse.urlencode(dict(bvid=bvid, cid=cid, qn=120, fnval=144, fourk=1, fnver=0, platform="pc"))
        try:
            m = bili_account.get_json("https://api.bilibili.com/x/player/playurl?" + query, timeout=5)
            if m.get("code") == 0:
                selected = select_dash(m.get("data"))
                if selected:
                    return selected
        except Exception:
            pass  # Keep the established single-stream path for this one item.
    url = f"https://api.bilibili.com/x/player/playurl?bvid={bvid}&cid={cid}&qn=64&fnval=1&platform=html5&high_quality=1"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://www.bilibili.com"})
    data = json.loads(urllib.request.urlopen(req, timeout=8).read().decode("utf-8"))
    durl = (data.get("data") or {}).get("durl", [])
    return durl[0]["url"] if durl else None


