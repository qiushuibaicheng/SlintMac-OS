"""Public CCTV catalogue, album pages and plain VOD. Call from workers only."""
import json
from html.parser import HTMLParser
from http.client import HTTPException
import re
from urllib import parse, request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
REFERER = "https://tv.cctv.com/"
KINDS = {"tv": "电视剧", "movie": "电影", "doc": "纪录片", "cartoon": "动画片"}
PAGE_SIZE = 6
HLS_HOSTS = {"hls.cntv.cdn20.com", "hls.cntv.lxdns.com", "newcntv.qcloudcdn.com"}
_PAGE = re.compile(r"https://tv\.cctv\.com/[0-9]{4}/[0-9]{2}/[0-9]{2}/(VID[AE][a-zA-Z0-9]{6,48})\.shtml")


def valid_page(url):
    return isinstance(url, str) and _PAGE.fullmatch(url) is not None


def valid_picture(url):
    return (isinstance(url, str) and len(url) <= 1024 and ".." not in url
            and re.fullmatch(r"https://p[0-9]+\.img\.cctvpic\.com/[a-zA-Z0-9/_\-.]+\.(?:jpg|jpeg|png|webp)",
                             url, re.I) is not None)


def _media(url, suffix):
    if not isinstance(url, str) or len(url) > 4096 or not re.fullmatch(r"[!-~]+", url):
        return False
    try:
        u = parse.urlsplit(url)
    except ValueError:
        return False
    return (u.scheme == "https" and u.netloc in HLS_HOSTS and "\\" not in url and "#" not in url
            and ".." not in u.path and u.path.endswith(suffix)
            and re.fullmatch(r"/[A-Za-z0-9._/-]+", u.path) is not None)


def valid_stream(url):
    return _media(url, ".m3u8")


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _read(url, **params):
    if params:
        url += "?" + parse.urlencode(params)
    req = request.Request(url, headers={"User-Agent": UA, "Referer": REFERER})
    # Neither search queries nor transient playback addresses belong in logs.
    try:
        with request.build_opener(_NoRedirect).open(req, timeout=7) as resp:
            data = resp.read(1024 * 1024 + 1)
        if len(data) <= 1024 * 1024:
            return data.decode("utf-8-sig")
    except (OSError, UnicodeError, HTTPException):
        pass
    raise ValueError("央视网暂时无法连接，请稍后重试")


def _list(path, **params):
    data = json.loads(_read("https://api.cntv.cn/" + path, serviceId="tvcctv", t="json", **params))
    info = data.get("data") if isinstance(data, dict) else None
    if not isinstance(info, dict) or not isinstance(info.get("list"), list):
        raise ValueError("央视节目列表暂不可用")
    return info["list"], int(info["total"])


def _https(url):
    if not isinstance(url, str):
        return ""
    return "https:" + url if url.startswith("//") else re.sub(r"^http:", "https:", url)


def _row(url, title, pic, author, meta):
    url, pic = _https(url), _https(pic)
    match = _PAGE.fullmatch(url)
    if match and isinstance(title, str) and title.strip():
        return dict(id=match[1], url=url, title=" ".join(title.split())[:160],
                    pic=pic if valid_picture(pic) else "", author=author, meta=meta, blocked="")


def _page(rows, more):
    rows = rows[:PAGE_SIZE]
    for row in rows:
        row["has_more"] = bool(more)
    return rows


class _Albums(HTMLParser):
    """The public search page has featured cards and smaller image links."""
    def __init__(self):
        super().__init__()
        self.rows = {}
        self.current = self.last_picture = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "img":
            self.last_picture = _https(a.get("src"))
            if self.current and valid_picture(self.last_picture):
                self.rows[self.current]["pic"] = self.last_picture
        elif tag == "a":
            self.current = ""
            featured = str(a.get("id", "")).startswith("video_playlist_xq_")
            row = _row(a.get("href"), a.get("title"), self.last_picture if featured else "",
                       "央视网", "节目专辑")
            if row and row["id"].startswith("VIDA"):
                self.current = row["id"]
                self.rows.setdefault(self.current, row)

    def handle_endtag(self, tag):
        if tag == "a":
            self.current = ""


def search(keyword, page=1, kind="tv"):
    """Empty keyword browses a category. CCTV's title search spans all categories."""
    if type(page) is not int or not 1 <= page <= 1000 or kind not in KINDS:
        raise ValueError("无效的节目分类或页码")
    keyword = keyword.strip()[:80]
    if keyword:
        parser = _Albums()
        parser.feed(_read("https://search.cctv.com/search.php", qtext=keyword, type="video"))
        parser.close()
        rows = list(parser.rows.values())
        end = page * PAGE_SIZE
        return _page(rows[end - PAGE_SIZE:end], end < len(rows))

    raw, total = _list("list/getVideoAlbumList", fc=KINDS[kind], p=page, n=PAGE_SIZE, topv=1)
    rows = []
    for item in raw[:PAGE_SIZE]:
        if not isinstance(item, dict):
            continue
        # Movie albums can contain trailers or interviews, not full features.
        meta = " · ".join(str(s)[:32] for s in (item.get("sc"), item.get("year")) if s)
        row = _row(item.get("url"), item.get("title"), item.get("image"),
                   "央视网 · " + KINDS[kind], meta or "节目专辑")
        if row and row["id"].startswith("VIDA"):
            rows.append(row)
    return _page(rows, page * PAGE_SIZE < total)


def episodes(row, page=1):
    """Use official episode IDs and pages. Never guess a playlist from a public page."""
    key = row.get("id", "")
    if (not isinstance(key, str) or not re.fullmatch(r"VIDA[A-Za-z0-9]{6,48}", key)
            or type(page) is not int or not 1 <= page <= 1000):
        raise ValueError("无效的央视专辑或页码")
    raw, total = _list("NewVideo/getVideoListByAlbumIdNew", id=key, p=page, n=PAGE_SIZE,
                       mode=0, pub=1)
    # Some films (e.g. 守龙者) appear only in the album's other videos.
    # Keep the published title and duration, which can also describe clips.
    if not raw and total == 0:
        raw, total = _list("NewVideo/getVideoListByAlbumIdNew", id=key, p=page, n=PAGE_SIZE,
                           mode=1, pub=1)
    rows = []
    for item in raw[:PAGE_SIZE]:
        if not isinstance(item, dict):
            continue
        ep = _row(item.get("url"), item.get("title"), item.get("image") or row.get("pic"),
                  row.get("title") or "央视网", str(item.get("length") or "")[:24])
        if not ep or not ep["id"].startswith("VIDE"):
            continue
        ep["guid"] = str(item.get("guid") or "")
        if str(item.get("vip_flag")) != "0" or item.get("vip_platform_flag") not in ("", "0", 0, None):
            ep["blocked"] = "请在央视网查看播放权限"
        elif not re.fullmatch("[0-9a-fA-F]{32}", ep["guid"]):
            ep["blocked"] = "请在央视网观看"
        rows.append(ep)
    return _page(rows, page * PAGE_SIZE < total)


def _playlist(url):
    """Admit only a plain media playlist or one level of HLS variants."""
    lines = _read(url).strip().splitlines()
    if not lines or lines[0] != "#EXTM3U":
        return []
    tags = {"#EXT-X-VERSION", "#EXT-X-PLAYLIST-TYPE", "#EXT-X-TARGETDURATION",
            "#EXT-X-MEDIA-SEQUENCE", "#EXT-X-ENDLIST", "#EXTINF", "#EXT-X-STREAM-INF",
            "#EXT-X-DISCONTINUITY", "#EXT-X-INDEPENDENT-SEGMENTS"}
    if any(s.startswith("#") and s.partition(":")[0] not in tags or "URI=" in s
           for s in lines[1:]):
        return []
    return lines


def _clear_vod(url):
    lines = _playlist(url)
    variants = []
    for n, line in enumerate(lines[:-1]):
        if line.startswith("#EXT-X-STREAM-INF:"):
            size = re.search(r"RESOLUTION=([0-9]+)x([0-9]+)", line)
            if size:
                width, height = map(int, size.groups())
                child = parse.urljoin(url, lines[n + 1])
                if 0 < width <= 1920 and 0 < height <= 1080 and valid_stream(child):
                    variants.append((width * height, child))
    if variants:
        _, url = max(variants)
        lines = _playlist(url)
    if not lines or lines[-1] != "#EXT-X-ENDLIST":
        return None
    parts = [s for s in lines if s and not s.startswith("#")]
    if parts and all(_media(parse.urljoin(url, s), ".ts") for s in parts):
        return url


def play_url(row):
    """Use only the standard public stream. Missing rights or encrypted media fail closed."""
    guid = row.get("guid", "")
    if row.get("blocked") or not isinstance(guid, str) or not re.fullmatch("[0-9a-fA-F]{32}", guid):
        return None
    try:
        d = json.loads(_read("https://vdn.apps.cntv.cn/api/getHttpVideoInfo.do", pid=guid))
        required = dict(ack="yes", status="001", public="1", play="1", is_preview="0",
                        is_invalid_copyright="0", is_protected="0", asp_error_code="0")
        if isinstance(d, dict) and all(str(d.get(k)) == v for k, v in required.items()):
            url = d.get("hls_url")
            if valid_stream(url):
                return _clear_vod(url)
    except (ValueError, OSError):
        pass
    return None
