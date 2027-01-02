"""Dispatch one selected platform record to the enabled LX handler.

Song identity comes from the selected row, never a second title search.
Like the LX desktop client, the enabled script may call music services over
the network and the audio address it returns is played directly when it is a
web address. Scripts bound to a personal library may still return relative
paths inside that library.
"""
from dataclasses import dataclass, field
from urllib.parse import urljoin

import lx_host
import lx_personal
import music_library as lib
from music_online import Deferred, location


@dataclass(frozen=True)
class Choice:
    record: Deferred
    tracks: tuple = field(repr=False,compare=False)
    initial: object = field(default=None,repr=False,compare=False)

    @property
    def title(self):
        return self.record.title

    @property
    def item(self):
        return self.record.item

    @property
    def details(self):
        return self.record.details

    def resolve(self,cancelled):
        def stale():
            return cancelled() or lx_personal.active()!=self.item
        if stale():
            raise lib.LibraryError("音源已切换，请重新搜索")
        event = self.record.request()
        event["autoQuality"] = True
        try:
            value = lx_host.run(self.item.code,event,None,stale,network=True)
        except lx_host.ScriptError as exc:
            raise lib.LibraryError(str(exc)) from None
        if stale():
            raise lib.LibraryError("音源已切换，请重新搜索")
        if not isinstance(value,str) or not 0 < len(value) <= 2048:
            raise lib.LibraryError("音源未返回有效的音频地址")
        if not value.lower().startswith(("http://","https://")):
            base = location(self.item)
            if not base:
                raise lib.LibraryError("音源未返回有效的音频地址")
            value = urljoin(base, value)
        try:
            url = lib.web_url(value).geturl()
        except lib.LibraryError:
            raise lib.LibraryError("音源未返回有效的音频地址") from None
        for track in self.tracks:
            if getattr(track,"url",None) == url:
                return track
        name = lib.web_url(url).path.rsplit("/",1)[-1].rpartition(".")[2].lower()
        ext = name if name in lib._AUDIO else ""
        return lib.RemoteTrack(self.record.title, url, ext, self.item, self.record.details,
                               platform=self.record.platform, song_id=self.record.song_id)

    confirm = resolve


def choice(library,source,row,number,qualities):
    item = getattr(library,"resolver",None)
    if (not item or not item.enabled or source not in ("kw","wy") or
            source not in item.platforms or number is None):
        return None
    artist,title,album,seconds = row
    record = Deferred(artist+" - "+title,"mp3","","",item,source,
                      str(number) if source=="kw" else number,"128k",row,qualities)
    return Choice(record,library.tracks)
