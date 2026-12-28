"""Online library adapter. Only a deliberate library selection grants a file origin.

Catalog links are data, never JS. A hosted LX script may optionally declare a
same-origin @library. Only selected LX music fields are sent to a resolver.
"""
from dataclasses import dataclass, field
import hashlib
import io
import json
from pathlib import Path
import re
import time
import unicodedata
from urllib.parse import urljoin, unquote

import music_library as lib
from music_search import Index

_TAG = "// slint-library-v1 "
_FORMAT = "请使用已授权的 M3U、M3U8 或 JSON 曲库直链"
_INVALID = "音源未返回此曲库内的可播放文件"
_EXT = frozenset(("m3u", "m3u8", "json"))
_PUBLIC = Path(__file__).with_name("public_domain.json")


def link(url):
    """Validate syntax without DNS, requests or reading the registry."""
    try:
        if not isinstance(url,str) or len(url)>4096 or any(c.isspace() for c in url):
            return ""
        p = lib.web_url(url)
        if p.path.rpartition(".")[2].lower() in _EXT:
            return p.hostname
    except lib.LibraryError:
        pass
    return ""


def descriptor(url):
    return _TAG + hashlib.sha256(url.encode()).hexdigest()


def direct(item):
    return bool(item and item.platforms == ("library",) and link(item.url)
                and item.code == descriptor(item.url))


def declared(code, url):
    if not url or not isinstance(code,str):
        return ""
    head = re.match(r"\s*/\*[*!](.*?)\*/",code[:16384],re.S)
    m = re.search(r"(?m)^[ \t*]*@library[ \t]+(\S+)",head[1]) if head else None
    if m:
        try:
            base = lib.web_url(url)
            p = lib.web_url(urljoin(base.geturl(),m[1]))
            if (base.scheme,base.netloc)==(p.scheme,p.netloc) and link(p.geturl()):
                return p.geturl()
        except (lib.LibraryError, ValueError):
            pass
    return ""


def location(item):
    if not item:
        return ""
    binding = getattr(item,"binding","")
    if binding:
        return binding if link(binding) else ""
    return item.url if direct(item) else declared(item.code,item.url)


def _within(base, url):
    """Limit a script's file references to the approved directory and below."""
    try:
        if not isinstance(url,str) or not url or len(url)>8192:
            raise ValueError
        p, _, ext = lib._url(urljoin(base.geturl(),url))
        if ((p.scheme,p.netloc)!=(base.scheme,base.netloc) or ext not in lib._AUDIO
                or re.search(r"%(?:2f|25)",p.path,re.I)):
            raise ValueError
        root = unquote(base.path.rpartition("/")[0],errors="strict")+"/"
        path = unquote(p.path,errors="strict")
        if not path.startswith(root) or any(i in (".","..") for i in path.split("/")):
            raise ValueError
        return p.geturl(),ext
    except (ValueError,lib.LibraryError):
        raise lib.LibraryError(_INVALID) from None


_QUALITIES = ("128k","320k","flac","flac24bit")
_PRIVATE = re.compile(r"(?i)://|//|\\|(?:token|key|password|signature|authorization|cookie|secret)\s*[:=]|%[0-9a-f]{2}")


def _text(value, limit):
    if (not isinstance(value,str) or _PRIVATE.search(value) or "\0" in value
            or re.search(r"\?\S+=",value)):
        raise lib.LibraryError(_FORMAT)
    clean = "".join(c for c in value if not unicodedata.category(c).startswith("C"))
    return " ".join(clean.split())[:limit]


def _id(value):
    if type(value) not in (str,int) or not re.fullmatch(r"[\w.-]{1,100}", str(value)):
        raise lib.LibraryError(_FORMAT)
    # Preserve typed LX ids without losing precision when converting to JS.
    return str(value) if isinstance(value,int) and abs(value)>2**53-1 else value


def _seconds(value):
    if isinstance(value,str) and re.fullmatch(r"\d{1,5}(?::[0-5]\d){0,2}(?:\.\d{1,3})?",value):
        total = 0.
        for part in value.split(":"):
            total = total * 60 + float(part)
        value = total
    return int(value) if type(value) in (int,float) and 0<value<86400 else 0


def _qualities(row, meta, platform):
    # Old client records use types/_types. Current records use meta.qualitys.
    values = meta.get("qualitys",row.get("types",row.get("qualitys",row.get("qualities"))))
    if values is None:
        by_type = meta.get("_qualitys",row.get("_types",{}))
        if not isinstance(by_type,dict) or len(by_type)>8:
            raise lib.LibraryError(_FORMAT)
        values = [dict(v,type=k) for k,v in by_type.items() if isinstance(v,dict)]
    if not isinstance(values,list) or len(values)>8:
        raise lib.LibraryError(_FORMAT)
    result = {}
    for entry in values:
        if isinstance(entry,str):
            entry = {"type":entry}
        if not isinstance(entry,dict):
            raise lib.LibraryError(_FORMAT)
        quality = entry.get("type")
        if quality not in _QUALITIES:
            continue
        size = entry.get("size")
        if not isinstance(size,str) or not re.fullmatch(r"(?i)\d{1,10}(?:\.\d{1,4})?\s*[kmgt]?i?b?",size):
            size = None
        digest = _id(entry["hash"]) if platform=="kg" and entry.get("hash") else None
        result[quality] = (size,digest)
    requested = row.get("quality",row.get("type") if row.get("type") in _QUALITIES else None)
    if requested is not None and requested not in _QUALITIES:
        raise lib.LibraryError(_FORMAT)
    if platform == "local":
        return None, ()
    if requested is None:
        requested = next(iter(result), "flac" if row.get("ext")=="flac" else "128k")
    elif not result:
        result[requested] = (None,None)
    if result and requested not in result:
        raise lib.LibraryError(_FORMAT)
    return requested, tuple((q,*values) for q,values in result.items())


def _extra(row, meta, platform):
    fields = {"tx":("albumMid","strMediaMid"),"kg":("hash","albumAudioId"),"mg":("copyrightId",)}
    result = {}
    for key in ("albumId",)+fields.get(platform,()):
        value = meta.get(key,row.get(key))
        if value not in (None,""):
            result[key] = _id(value)
    if platform == "tx":
        # tx songmid and numeric songId can represent different identifiers.
        numeric = meta.get("id",row.get("songId"))
        if numeric is not None:
            result["id"] = _id(numeric)
    return tuple(result.items())


def _scoped_json(track,url,cancelled):
    base = lib.web_url(track.url)
    p = lib.metadata_url(url,library_url=track.url)
    if not p.path.startswith(base.path.rpartition("/")[0]+"/") or p.query:
        raise lib.LibraryError(_INVALID)
    return lib.metadata(p.geturl(),library_url=track.url,pinned=track._ip,cancelled=cancelled)


class _CatalogMetadata:
    def metadata(self,url,cancelled):
        # Supplement requests may read same-directory lyric metadata but
        # must never receive a raw catalog or arbitrary account details.
        data = _scoped_json(self,url,cancelled)
        out = {}
        if isinstance(data,dict):
            for key in ("lyric","tlyric","rlyric","lxlyric"):
                value = data.get(key)
                if isinstance(value,str) and not _PRIVATE.search(value):
                    out[key] = value
        return out


@dataclass(frozen=True)
class Listed(lib.Track,_CatalogMetadata):
    details: tuple = field(default=(),repr=False)


class _Resolution:
    """Per-request scope: no reusable token cache or script-provided credentials."""
    def __init__(self,track,allowed=None):
        self.track = track
        self.files = {}
        self.allowed = allowed

    def metadata(self,url,cancelled):
        track = self.track
        base = lib.web_url(track.url)
        data = _scoped_json(track,url,cancelled)
        # Return only the shape a URL resolver needs. The guest can choose a
        # link by its placeholder, never see the host, private path or query.
        def project(obj,depth=0):
            if depth>3 or not isinstance(obj,dict):
                return {}
            out = {}
            for key in ("code","status","success"):
                if type(obj.get(key)) in (bool,int):
                    out[key] = obj[key]
            if "url" in obj:
                address,ext = _within(base,obj["url"])
                if ((self.allowed is None and ext != track.ext) or
                        (self.allowed is not None and address not in self.allowed)):
                    raise lib.LibraryError(_INVALID)
                token = f"file-{len(self.files)}.{ext}"
                self.files[token] = address
                out["url"] = token
            if "data" in obj:
                out["data"] = project(obj["data"],depth+1)
            return out
        return project(data)


@dataclass(frozen=True)
class Deferred(_CatalogMetadata):
    title: str
    ext: str
    url: str = field(repr=False)
    _ip: str = field(repr=False)
    item: object = field(repr=False)
    platform: str
    song_id: str | int = field(repr=False)
    quality: str | None
    details: tuple = field(default=(),repr=False)
    qualities: tuple = field(default=(),repr=False)
    extra: tuple = field(default=(),repr=False)

    def request(self):
        """Fresh LX payload, independent of the catalog's raw dictionaries."""
        if self.details:
            artist,title,album,seconds = self.details
        else:
            artist,_,title = self.title.partition(" - ")
            album,seconds = "",0
        interval = f"{seconds//60:02d}:{seconds%60:02d}" if seconds else None
        types = {}
        for q,size,digest in self.qualities:
            types[q] = {"size":size}
            if digest:
                types[q]["hash"] = digest
        listed = [dict(v,type=k) for k,v in types.items()]
        meta = {"songId":self.song_id,"albumName":album,**dict(self.extra)}
        if self.platform == "local":
            meta["ext"] = self.ext
        else:
            meta.update(qualitys=listed,_qualitys=types)
        uid = (f"{self.song_id}_{meta['hash']}" if self.platform=="kg" and meta.get("hash")
               else f"{self.platform}_{self.song_id}")
        info = dict(id=uid,name=title,singer=artist,source=self.platform,interval=interval,
                    albumName=album,songmid=self.song_id,types=listed,_types=types,
                    img="",typeUrl={},meta=meta)
        if self.platform=="local":
            info.update(ext=self.ext,albumId="")
        for k,v in self.extra:
            info["songId" if k=="id" else k] = v
        return dict(source=self.platform,action="musicUrl",
                    info=dict(musicInfo=info,type=self.quality if self.platform!="local" else None))

    def resolve(self,cancelled):
        import lx_host
        import lx_personal
        if cancelled() or lx_personal.active()!=self.item:
            raise lib.LibraryError("音源已切换，请重新打开在线曲库")
        scope = _Resolution(self)
        try:
            value = lx_host.run(self.item.code,self.request(),scope,cancelled)
        except lx_host.ScriptError:
            raise lib.LibraryError(_INVALID) from None
        if cancelled() or lx_personal.active()!=self.item:
            raise lib.LibraryError("音源已切换，请重新打开在线曲库")
        if isinstance(value,str):
            value = scope.files.get(value,value)
        url, ext = _within(lib.web_url(self.url),value)
        if ext != self.ext:
            raise lib.LibraryError(_INVALID)
        return lib.Track(self.title,url,ext,self._ip)


def _json_tracks(data,base,ip,item):
    if isinstance(data,dict):
        data = data.get("tracks",data.get("list"))
    if not isinstance(data,list) or not 0<len(data)<=lib.MAX_TRACKS:
        raise lib.LibraryError(_FORMAT)
    tracks = []
    for row in data:
        if not isinstance(row,dict):
            raise lib.LibraryError(_FORMAT)
        if "musicInfo" in row:
            if not isinstance(row["musicInfo"],dict):
                raise lib.LibraryError(_FORMAT)
            row = {**row["musicInfo"],**row}
        meta = row.get("meta",{})
        if not isinstance(meta,dict):
            raise lib.LibraryError(_FORMAT)
        name = _text(row.get("title",row.get("name")),85)
        artist = _text(row.get("artist",row.get("singer","")),70)
        album = _text(row.get("album",row.get("albumName",meta.get("albumName",""))) or "",85)
        seconds = _seconds(row.get("seconds",row.get("duration",row.get("interval"))))
        if not name:
            raise lib.LibraryError(_FORMAT)
        details = (artist,name,album,seconds)
        label = (artist+" - " if artist else "")+name
        if "url" in row:
            url,ext = _within(base,row["url"])
            tracks.append(Listed(label,url,ext,ip,details))
        else:
            source = row.get("source","local")
            ident = meta.get("songId",row.get("songmid",row.get("id",row.get("songId"))))
            if source=="mg" and ident is None:
                ident = meta.get("copyrightId",row.get("copyrightId"))
            if (not item or direct(item) or source not in item.platforms or not artist
                    or source not in ("local","kw","kg","wy","mg","tx")):
                raise lib.LibraryError(_FORMAT)
            quality,qualities = _qualities(row,meta,source)
            default = "flac" if quality in ("flac","flac24bit") else "mp3"
            ext = row.get("ext",meta.get("ext",default))
            if not isinstance(ext,str) or ext not in lib._AUDIO:
                raise lib.LibraryError(_FORMAT)
            binding = base._replace(query="",path=base.path.rpartition("/")[0]+"/_library.m3u").geturl()
            tracks.append(Deferred(label,ext,binding,ip,item,source,_id(ident),quality,
                                   details,qualities,_extra(row,meta,source)))
    return tuple(tracks)


def read(url,cancelled,item=None):
    if not link(url):
        raise lib.LibraryError(_FORMAT)
    base = lib.web_url(url)
    if not base.path.lower().endswith(".json"):
        tracks = lib.load(url,cancelled)
        for track in tracks:
            _within(base,track.url)
        return tuple(Listed(t.title,t.url,t.ext,t._ip) for t in tracks)
    out = io.BytesIO()
    try:
        ip = lib._download(base,"",out,cancelled,time.monotonic()+12,
                accepts=("application/json","text/plain","text/json").__contains__,
                limit=lib.MAX_LIST,large="曲库目录不能超过 1 MiB")
        data = json.loads(out.getvalue().decode("utf-8-sig"))
        return _json_tracks(data,base,ip,item)
    except lib.LibraryError:
        raise
    except (OSError,ValueError,TypeError,RecursionError,OverflowError,RuntimeError):
        raise lib.LibraryError("无法读取 JSON 曲库，请核对网址和内容") from None


def inspect_link(url,cancelled):
    from lx_import import SourceError
    try:
        tracks = read(url,cancelled)
        host = link(url)
        return descriptor(url),dict(name=host.removeprefix("www.") or "在线曲库",version=f"{len(tracks)} 首",author=host,
                description="启用后在「在线」搜索和点播，链接保存在盒子上。", platforms=["library"])
    except lib.LibraryError as e:
        raise SourceError(str(e)) from None


@dataclass(frozen=True)
class PublicTrack(lib.Track):
    # Only the packaged CC0 catalog can opt in to preloading and a fixed mirror.
    mirror: str = field(default="",repr=False)
    details: tuple = field(default=(),repr=False)


def public():
    # Packaged public-domain recordings. No network request when listing.
    data = json.loads(_PUBLIC.read_text("utf8"))
    rows = []
    for r in data:
        p,_,ext = lib._url(r["url"])
        if (p.scheme!="https" or p.hostname!="raw.githubusercontent.com"
                or not re.fullmatch(r"/uncle-sheepsky/duru-ai-cc0-bgm/[a-f0-9]{40}/mp3/[\w.-]+\.mp3",p.path)):
            raise lib.LibraryError("内置目录无效")
        cdn = "https://gcore.jsdelivr.net/gh/uncle-sheepsky/duru-ai-cc0-bgm@" + p.path.split("/",3)[3]
        rows.append(PublicTrack(r["artist"]+" - "+r["title"],cdn,ext,mirror=p.geturl(),
                                details=(r["artist"],r["title"],"CC0",r.get("seconds",0))))
    return tuple(rows)


def _details(track, public):
    if getattr(track,"details",()):
        return track.details
    artist,sep,name = track.title.partition(" - ")
    if not sep:
        artist,name = "",track.title
    return artist,name,"CC0" if public else "",0


class Collection:
    def __init__(self,name,tracks,public=False):
        self.name,self.tracks,self.public = name,tracks,public
        self.labels = tuple(t.title for t in tracks)
        self.details = tuple(_details(t,public) for t in tracks)
        self.index = Index(self.labels,tuple(d[2] for d in self.details))


def load(cancelled, fallback=False):
    """Keep search available even when there is no selected track catalog.

    A script or a folder can handle a later search without supplying any
    tracks of its own. The legacy fallback must not add sample recordings.
    """
    import lx_personal
    item = None if fallback else lx_personal.active()
    url = location(item)
    if url:
        result = Collection(item.name, read(url,cancelled,item))
        if not direct(item):
            result.resolver = item
        return result
    result = Collection("我的音乐", ())
    if item and getattr(item,"folder",False):
        result.folder = item
    elif item:
        result.script_only = True
        result.resolver = item
    return result
