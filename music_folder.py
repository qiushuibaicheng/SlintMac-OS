"""Ask a user-selected personal file server's LX script about a recording.

The script itself runs offline. It can propose a static audio filename inside
the explicitly approved LAN directory. A search response is never a URL.
"""
import ipaddress
import re
from urllib.parse import unquote

import music_library as lib
from music_online import Deferred, _within


def base(item):
    """Eligibility only. No network, DNS, implicit access or URL credentials."""
    if (not item or not item.url or item.binding or not item.bindable or
            not set(item.platforms).intersection(("kw","wy","local"))):
        return None
    try:
        p = lib.web_url(item.url)
        ip = ipaddress.IPv4Address(p.hostname)
        if lib._address(ip,p.scheme=="https") != "lan" or p.query:
            return None
        path = unquote(p.path,errors="strict")
        if (not path.lower().endswith(".js") or path.count("/")<2 or
                re.search(r"(?i)%2f|%25|%5c",p.path) or "\\" in path or
                any(x in ("",".","..") for x in path.split("/")[1:])):
            return None
        return p
    except (lib.LibraryError,ValueError):
        return None


def request(item,source,row,number):
    """Prepare only immutable metadata. Calling the script waits for a tap."""
    if not item or not item.enabled or not item.folder:
        return None
    p = base(item)
    if not p or source not in ("kw","wy"):
        return None
    if source in item.platforms and number is not None:
        quality = "128k"
    elif "local" in item.platforms:
        source,quality,number = "local",None,"local"
    else:
        return None
    artist,title,album,seconds = row
    return Selection(artist+" - "+title,"mp3",p.geturl(),p.hostname,item,source,
                     number,quality,row)


class Selection(Deferred):
    def confirm(self,cancelled):
        # Resolve before replacing a playing queue. A miss must leave it alone.
        record = self.resolve(cancelled)
        return Confirmed(self.title,record.ext,record.url,self._ip,self.item,
                         self.platform,self.song_id,self.quality,self.details)

    def resolve(self,cancelled):
        import lx_host
        import lx_personal
        def stale():
            return cancelled() or lx_personal.active()!=self.item
        p = base(self.item)
        if not p or not self.item.folder or stale():
            raise lib.LibraryError("音源已切换，请重新搜索")
        try:
            value = lx_host.run(self.item.code,self.request(),None,stale)
            if (not isinstance(value,str) or "?" in value or "#" in value or
                    "\\" in value or ";" in value or
                    re.search(r"(?i)%(?:2f|5c|25|00|3b|23|3f)|[\x00-\x1f]",value)):
                raise ValueError
            url,ext = _within(p,value)
            if stale():
                raise lib.LibraryError("音源已切换，请重新搜索")
            return lib.Track(self.title,url,ext,p.hostname)
        except (lx_host.ScriptError,lib.LibraryError,ValueError):
            if stale():
                raise lib.LibraryError("音源已切换，请重新搜索") from None
            raise lib.LibraryError("个人曲库没有返回这个版本的音频") from None


class Confirmed(Deferred):
    """Recheck access every time, without running JS again on replay."""
    offline_script = True

    def resolve(self,cancelled):
        import lx_personal
        p = base(self.item)
        if (not p or not self.item.folder or cancelled() or
                lx_personal.active()!=self.item):
            raise lib.LibraryError("音源已切换，请重新搜索")
        url,ext = _within(p,self.url)
        return lib.Track(self.title,url,ext,p.hostname)
