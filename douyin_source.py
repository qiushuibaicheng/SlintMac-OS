"""Public mobile metadata only. Call from a worker, never the Slint UI thread."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
import json
import re
import threading
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


FEED = "https://aweme.snssdk.com/aweme/v1/feed/?count=8"
HOT = "https://aweme.snssdk.com/aweme/v1/hot/search/"
SHARE = "https://www.iesdouyin.com/share/video/{}/"
UA = ("Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36")
ID = re.compile(r"[0-9]{16,20}")
PAGES = {"www.douyin.com", "douyin.com", "www.iesdouyin.com", "iesdouyin.com"}
CDNS = ("365yg.com", "zjcdn.com", "douyinvod.com", "ixigua.com", "bytecdn.com")
IMAGES = ("douyinpic.com", "byteimg.com", "pstatp.com", "douyincdn.com")
_cache = OrderedDict()
_shared = OrderedDict()
_recent = []
_topics = (0, ())
_lock = threading.Lock()


class SourceError(ValueError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _host(url):
    if not isinstance(url, str) or not re.fullmatch(r"[!-~]{1,8192}", url) or "\\" in url:
        return ""
    try:
        parts = urlsplit(url)
        if parts.scheme == "https" and re.fullmatch(
                r"(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,}(?::443)?", parts.netloc):
            return parts.hostname
    except ValueError:
        pass
    return ""


def _cdn(url, domains):
    host = _host(url)
    return any(host.endswith("." + domain) for domain in domains)


def _request(url, head=False, timeout=5):
    # The caller validates the host before each hop. Never read media bodies.
    headers = {"User-Agent": UA, "Accept": "text/html,application/json"}
    request = Request(url, headers=headers, method="HEAD" if head else "GET")
    try:
        with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
            mime = response.headers.get_content_type()
            if head:
                return mime, ""
            if mime not in ("application/json", "text/html", "text/plain"):
                raise SourceError("抖音暂未返回公开信息")
            raw = response.read(2097153)
            if not raw or len(raw) > 2097152:
                raise SourceError("抖音暂未返回公开信息")
            return raw.decode("utf-8", "replace")
    except HTTPError as exc:
        with exc:
            if head and exc.code in (301, 302, 303, 307, 308) and exc.headers.get("Location"):
                try:
                    return "", urljoin(url, exc.headers["Location"])
                except ValueError:
                    pass
        raise SourceError("抖音暂不支持访问此内容，请稍后重试") from None
    except (OSError, HTTPException):
        raise SourceError("连接抖音失败，请检查网络后重试") from None


def parse_share(text):
    text = str(text).strip()
    if ID.fullmatch(text):
        return text
    if text.startswith(("v.douyin.com/", "douyin.com/", "www.douyin.com/",
                        "www.iesdouyin.com/", "iesdouyin.com/")):
        text = "https://" + text
    found = re.search(r"""https?://[a-zA-Z0-9._~/:?@!$&()*+,;=%#-]+""", text[:16384], re.I)
    url = found.group().rstrip(".,;!)〕]") if found else ""
    for _ in range(4):
        host = _host(url)
        if host not in PAGES | {"v.douyin.com"}:
            break
        parts = urlsplit(url)
        if host == "v.douyin.com":
            if not re.fullmatch(r"/[a-zA-Z0-9_-]{3,64}/?", parts.path):
                break
            _, url = _request("https://v.douyin.com" + parts.path, head=True)
            continue
        direct = re.fullmatch(r"/(?:share/)?video/([0-9]{16,20})/?", parts.path)
        if direct:
            return direct[1]
        if parts.path.startswith(("/note/", "/share/note/", "/share/slides/")):
            raise SourceError("这是图文作品，请分享一条视频")
        ids = parse_qs(parts.query).get("modal_id", [])
        if len(ids) == 1 and ID.fullmatch(ids[0]):
            return ids[0]
        break
    raise SourceError("请粘贴有效的抖音视频分享链接或作品编号")


def _playable(item):
    status = item.get("status") or {}
    risk = item.get("risk_infos") or {}
    return not (item.get("is_ads") or item.get("images") or item.get("image_infos")
                or risk.get("reflow_unplayable") or status.get("allow_share") is False
                or any(status.get(k) for k in ("is_private", "is_delete", "self_see",
                                               "is_prohibited", "in_reviewing", "private_status"))
                or (item.get("video") or {}).get("need_set_token"))


def _addresses(video):
    keys = ["play_addr_h264"]
    if not (video.get("is_h265") or video.get("is_bytevc1")):
        keys.append("play_addr")
    for key in keys:
        for link in (video.get(key) or {}).get("url_list") or []:
            if _host(link):
                yield link


def _row(item, playback=None):
    vid = str(item.get("aweme_id", ""))
    if not ID.fullmatch(vid) or not _playable(item):
        return None
    video = item.get("video") or {}
    url = playback or next((v for v in _addresses(video) if _cdn(v, CDNS)), "")
    pic = next((p for key in ("origin_cover", "cover")
                for p in (video.get(key) or {}).get("url_list") or [] if _cdn(p, IMAGES)), "")
    if not url or (not pic and not playback):
        return None
    seconds = int(video.get("duration") or 0) // 1000
    likes = int((item.get("statistics") or {}).get("digg_count") or 0)
    name = (item.get("author") or {}).get("nickname") or "抖音作者"
    count = f"{likes / 10000:.1f}万" if likes >= 10000 else str(likes)
    return {"id": vid, "title": " ".join((item.get("desc") or "抖音短视频").split())[:160],
            "author": " ".join(name.split())[:50], "pic": pic, "url": url,
            "meta": f"{seconds // 60:02d}:{seconds % 60:02d} · {count} 赞"}


def _json(url, timeout):
    body = _request(url, timeout=timeout)
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise SourceError("抖音暂未开放推荐，可粘贴公开视频链接") from None
    if not isinstance(data, dict) or data.get("status_code") != 0:
        raise SourceError("抖音推荐暂不可用，可粘贴公开视频链接")
    return data


def _batch(url, timeout):
    data = _json(url, timeout)
    found = {}
    items = data.get("aweme_list")
    for item in items if isinstance(items, list) else []:
        try:
            row = _row(item)
        except (TypeError, ValueError, AttributeError):
            continue
        if row:
            if url.startswith(HOT):
                row["meta"] = "热榜 · " + row["meta"]
            found[row["id"]] = row
    return found


def _trending(page, deadline):
    global _topics
    expiry, words = _topics
    now = time.monotonic()
    if deadline - now < .4:
        return {}
    if expiry < now:
        data = _json(HOT + "list/", min(1.8, deadline - now))
        words = [(w["word"], str(w["sentence_id"])) for w in
                 (data.get("data") or {}).get("word_list") or []
                 if isinstance(w, dict) and isinstance(w.get("word"), str)
                 and 0 < len(w["word"]) <= 100 and str(w.get("sentence_id", "")).isdigit()]
        _topics = (now + 180, words)
    timeout = min(2.5, deadline - time.monotonic())
    if not words or timeout < .4:
        return {}

    def query(topic):
        word, sentence = topic
        params = urlencode({"hotword": word, "sentence_id": sentence, "count": 4, "offest": 0})
        try:
            return _batch(HOT + "video/list/?" + params, timeout)
        except SourceError:
            return {}

    offset = max(page - 2, 0) * 2
    selected = [words[(offset + i) % len(words)] for i in range(min(2, len(words)))]
    found = {}
    with ThreadPoolExecutor(max_workers=2) as workers:
        for batch in workers.map(query, selected):
            found.update(batch)
    return found


def discover(page=1, exclude=()):
    """Rolling feed; use the prior page IDs to avoid repeats across processes."""
    exclude = {str(v) for v in exclude}
    deadline = time.monotonic() + 5.5
    found = _batch(FEED, 4)
    for attempt in range(2):
        if attempt:
            try:
                found = _trending(int(page), deadline)
            except (SourceError, TypeError, AttributeError):
                found = {}
        now = time.monotonic()
        with _lock:
            for vid in list(_cache):
                if now - _cache[vid][0] >= 180:
                    del _cache[vid]
            for vid, row in found.items():
                _cache[vid] = (now, row)
                _cache.move_to_end(vid)
            while len(_cache) > 48:
                _cache.popitem(last=False)
            fresh = [vid for vid in _cache if vid not in _recent and vid not in exclude]
            if not attempt and len(fresh) < 4 and deadline - now > .8:
                continue
            older = [vid for vid in _recent if vid in _cache and vid not in exclude]
            chosen = (fresh + older + [vid for vid in _cache if vid in exclude])[:4]
            if not chosen:
                raise SourceError("暂无可播放的推荐，可粘贴公开视频链接")
            _recent[:] = ([vid for vid in _recent if vid not in chosen] + chosen)[-32:]
            return [dict(_cache[vid][1]) for vid in chosen]


def _share_item(vid):
    html = _request(SHARE.format(vid))
    marker = re.search(r"\b_ROUTER_DATA\s*=\s*", html)
    if marker:
        try:
            data, _ = json.JSONDecoder().raw_decode(html, marker.end())
            for page in (data.get("loaderData") or {}).values():
                info = (page or {}).get("videoInfoRes") or {}
                if info.get("status_code") != 0:
                    continue
                for item in info.get("item_list") or []:
                    if str(item.get("aweme_id")) == vid and _playable(item):
                        return item
        except (ValueError, TypeError, AttributeError, RecursionError):
            pass
    raise SourceError("此作品暂不可公开播放，请换一条视频")


def _public_url(item):
    for url in _addresses(item.get("video") or {}):
        for _ in range(4):
            direct = _cdn(url, CDNS)
            if not direct and not (_host(url) in {"aweme.snssdk.com", "api-play.amemv.com",
                                                   "api.amemv.com"} and
                                   urlsplit(url).path in ("/aweme/v1/playwm/", "/aweme/v1/play/")):
                break
            mime, target = _request(url, head=True)
            if not target:
                if direct and mime == "video/mp4":
                    return url
                break
            url = target
    raise SourceError("分享页暂未提供可用的 HTTPS 视频，请换一条")


def resolve_item(video_id):
    """Resolve the publicly offered player URL as-is. No watermark rewriting."""
    vid = str(video_id)
    if not ID.fullmatch(vid):
        raise SourceError("作品编号无效")
    with _lock:
        for cache in (_cache, _shared):
            entry = cache.get(vid)
            if entry and time.monotonic() - entry[0] < 180:
                return dict(entry[1])
    item = _share_item(vid)
    try:
        row = _row(item, _public_url(item))
    except SourceError:
        raise
    except (TypeError, AttributeError, ValueError):
        row = None
    if not row:
        raise SourceError("暂时无法读取此作品")
    with _lock:
        _shared[vid] = (time.monotonic(), row)
        _shared.move_to_end(vid)
        if len(_shared) > 16:
            _shared.popitem(last=False)
    return dict(row)


def resolve(video_id):
    return resolve_item(video_id)["url"]
