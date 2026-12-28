"""Keep the user's active queue independent of the search page."""
from dataclasses import replace
import queue
import time
import threading
import weakref
import music_collection
import music_favorites as favorites

import music_library as lib
import music_finder as finder

_SLOTS = threading.BoundedSemaphore(2)
_TABS = (*finder.TABS,("liked","喜欢"))


def _record_id(track):
    record = getattr(track,"record",track)
    platform = getattr(record,"platform","")
    number = getattr(record,"song_id",None)
    if platform in ("kw","wy") and number is not None:
        return platform,str(number)


def _freeze(library,rows,pos,selected,cancelled=None):
    """Keep this tap's order, never asking an unselected candidate for a URL."""
    initial = None
    if selected.index < 0:
        initial = selected.candidate.confirm(cancelled)
        # A personal folder or a binding that selected an existing file only
        # confirmed this file. Do not turn other filenames into queue entries.
        if not isinstance(initial,lib.RemoteTrack):
            return (initial,),0

    resolver = getattr(library,"resolver",None) and not getattr(library,"folder",None)
    if resolver:
        from lx_dispatch import Choice, choice
    tracks,positions = [],{}
    index = None
    for i,row in enumerate(rows):
        if cancelled and i%32==0 and cancelled():
            raise lib.LibraryError("已取消")
        if i == pos:
            row = selected  # Favorite rows outside the visible page are inert.
        if row.index >= 0:
            track = library.tracks[row.index]
            # A Deferred URL identifies a catalog, not a recording.
            key = track.url if isinstance(track,lib.Track) else _record_id(track) or library.likes[row.index]
        elif resolver:
            # Rebind hidden favorites on the worker using only catalog fields.
            track = row.candidate or choice(library,row.source,row.row,row.number,row.qualities)
            if not isinstance(track,Choice):
                continue
            key = _record_id(track)
        else:
            continue
        slot = positions.setdefault(key,len(tracks))
        if slot == len(tracks):
            tracks.append(track)
        if i == pos:
            index = slot
            tracks[slot] = track
    if index is None:
        raise lib.LibraryError("选择已变化，请重新点播")
    if initial is not None:
        if min(len(tracks),lib.MAX_TRACKS)==1:
            return (initial,),0
        tracks[index] = replace(selected.candidate,initial=initial)
    start = max(0,min(index,len(tracks)-lib.MAX_TRACKS))
    return tuple(tracks[start:start+lib.MAX_TRACKS]),index-start


class Browser:
    def __init__(self,panel):
        self.panel,self.ui = panel,panel.ui
        self.ticket = None
        self.ui.song_tabs = panel.slint.ListModel([label for _,label in _TABS])
        self.book = getattr(self.ui,"_music_favorites",None)
        if self.book is None:
            self.book = favorites.Book(getattr(self.ui,"_state",{}),getattr(self.ui,"_music_favorite_path",None))
            self.ui._music_favorites = self.book
        self._reported_problem = ""
        self._playing = self._playing_key = None
        self.ui.song_scope = 0
        self.close()

    def cancel(self):
        if self.ticket:
            self.ticket.set()
        self.ticket = None
        self._resolving = None
        self.kind = ""
        self.ui.song_finding = False
        self.answers = queue.SimpleQueue()

    def close(self):
        self.cancel()
        self.pick = None
        self.ui.song_selected = -1
        self.ui.song_online = False
        self.ui.song_online_note = ""
        self.library = self.visible = None
        self.query = self.note = self.pending = ""
        self.hits = self.results = ()
        self._liked = self._raw_page = self._page = self._page_likes = None
        self._candidates = 0
        self.batches = {}
        self.failed = set()
        self.submitted = False

    def open(self,fallback=False):
        self.close()
        a = self.ui
        a.song_online = True
        a.song_scope = 0
        a.song_lx = a.song_typing = False
        self.query = finder.clean(a.song_query)
        s = self.panel.player.snapshot()
        extras = self.panel.player.linked_tracks(s.directory) if s.remote else ()
        def load(cancelled):
            self.book.load()
            return finder.prepare(music_collection.load(cancelled,fallback,extras))
        self._task("library",load)
        self.rows(0)

    def _task(self,kind,job):
        self.cancel()
        event = self.ticket = threading.Event()
        answers = self.answers
        self.kind = kind
        self.ui.song_finding = True
        def work():
            if not _SLOTS.acquire(blocking=False):
                answers.put((None,"请稍候再试"))
                return
            try:
                result = job(event.is_set)
                if not event.is_set():
                    answers.put((result,""))
            except lib.LibraryError as e:
                answers.put((None,str(e)))
            except Exception:
                answers.put((None,"暂时无法读取，请稍后重试"))
            finally:
                _SLOTS.release()
        try:
            threading.Thread(target=work,name="music-browse",daemon=True).start()
        except (OSError,RuntimeError):
            answers.put((None,"暂时无法启动搜索"))

    def poll(self):
        if not self.ticket and self._reported_problem != self.book.problem:
            self._reported_problem = self.book.problem
            self.note = self.book.problem
            self.rows()
        if not self.ticket or self.answers.empty():
            return
        if self.kind=="find":
            while not self.answers.empty():
                source,rows,failed = self.answers.get()
                if source is None:
                    self.cancel()
                    break
                if failed:
                    self.failed.add(source)
                else:
                    self.batches[source] = rows
                    self.failed.discard(source)
            self.rows()
            return
        result,error = self.answers.get()
        kind, resolving = self.kind,self._resolving
        self.cancel()
        self.note = error
        if not error:
            if kind=="library":
                self.library = result
                self.note = getattr(result,"warning","")
            elif kind=="resolve":
                tracks,index = result
                self.note = "已找到音频"
                self._playing_key = resolving
                try:
                    self._playing = weakref.ref(tracks[index])
                except TypeError:
                    self._playing = None
                self._start(tracks,index)
            else:
                self.submitted = True
                self.batches["apple"] = tuple((a,t,"",0) for a,t in result)
        self.rows(None if kind=="resolve" else 0)

    def search(self):
        text = finder.clean(self.ui.song_query)
        if text!=self.query:
            if self.kind in ("find","info","resolve"):
                self.cancel()
            self.query = text
            self.submitted = False
            self.batches.clear()
            self.failed.clear()
        self.note = ""
        self.rows(0)

    def info(self):
        # Keep the original, names-only control available to previous clients.
        query = self.query
        if self.kind or not query or "://" in query:
            return
        self.ui.song_typing = False
        self._task("info",lambda cancelled:finder.music_metadata.search(query,cancelled))
        self.rows(0)

    def scope(self,n):
        if not 0<=n<len(_TABS):
            return
        if _TABS[n][0]=="liked" and self.ui.song_scope!=n:
            self.panel.search("",False)
        elif (_TABS[n][0]=="my" and self.query and not self.hits and
              self.submitted and self.ui.song_scope!=n):
            self.panel.search("",False)
        self.ui.song_scope = n
        self.note = ""
        self.ui.song_typing = False
        if self.kind=="resolve" or self.kind=="find" and _TABS[n][0] not in self.batches:
            self.cancel()
        if self.submitted and not self.kind:
            self.find(missing_only=True)
        else:
            self.rows(0)

    def find(self,missing_only=False):
        a = self.ui
        a.song_typing = False
        if self.kind:
            return
        text = self.query
        scope = _TABS[a.song_scope][0]
        self.note = ""
        if not text or scope in ("my","liked"):
            self.rows(0)
            return
        if ("://" in text or not any(c.isalnum() for c in text) or "\\" in text
                or "@" in text or "?" in text):
            self.note = "请输入歌名或歌手，不要粘贴链接"
            self.rows(0)
            return
        jobs = tuple(k for k,_ in finder.TABS[2:] if scope in ("all",k)
                     and (not missing_only or k not in self.batches))
        if not jobs:
            self.rows(0)
            return
        self.submitted = True
        self.cancel()
        self.kind = "find"
        self.ticket = threading.Event()
        self.ui.song_finding = True
        try:
            threading.Thread(target=finder.lookup,
                args=(self.answers,jobs,text,self.ticket.is_set),name="music-search",daemon=True).start()
        except (OSError,RuntimeError):
            self.cancel()
            self.note = "暂时无法启动搜索"
        self.rows(0)

    def rows(self,offset=None):
        a = self.ui
        scope = _TABS[a.song_scope][0]
        liked = scope=="liked"
        version = (self.library,self.query,scope,self.book.revision if liked else 0,
                   tuple((k,id(v)) for k,v in self.batches.items()))
        if self.visible!=version:
            self.visible = version
            self._raw_page = None
            if liked:
                if not self._liked or self._liked.version != (self.library,self.book.revision):
                    self._liked = favorites.View(self.book,self.library)
                self.results = self._liked.search(self.query)
            else:
                self.results = finder.combine(self.library,self.query,scope,self.batches)
            self.hits = tuple(row.index for row in self.results if row.index>=0)
            self._candidates = sum(bool(r.candidate) for r in self.results) if len(self.hits)<len(self.results) else 0
        total = len(self.results)
        if getattr(a,"song_hits",None) != total:
            a.song_hits = total
        first = max(0,min(a.song_offset if offset is None else offset,(total-1)//8*8))
        if getattr(a,"song_offset",None) != first:
            a.song_offset = first
        page = self.results[first:first+8]
        if liked:
            if page != self._raw_page:
                self._raw_page = page
                page = favorites.visible(self.library,page)
            else:
                page = self._page
        model = self.panel.slint.ListModel
        # A new playback index or status doesn't change the displayed records.
        # Replacing a Slint model also recreates its repeated controls.
        if self._page != page:
            if self._page is None:
                a.song_tiles = model([])
            self._page = page
            a.song_titles = model([r.row[0]+" - "+r.row[1] if r.row[0] else r.row[1] for r in page])
            a.song_names = model([r.row[1] for r in page])
            a.song_artists = model([r.row[0] or "—" for r in page])
            a.song_albums = model([r.row[2] or "—" for r in page])
            a.song_times = model([finder.stamp(r.row[3]) for r in page])
            a.song_sites = model([r.origin for r in page])
            a.song_refs = model([(-3 if hasattr(r.candidate,"record") else -2)
                                 if r.candidate else r.index for r in page])
        if self.pick:
            pos,record,_ = self.pick
            if not first<=pos<first+len(page) or page[pos-first]!=record:
                self.pick = None
        selected = self.pick[0]-first if self.pick else -1
        if a.song_selected != selected:
            a.song_selected = selected
        likes = tuple(favorites.key(self.library,r) in self.book.likes for r in page)
        if self._page_likes != likes:
            self._page_likes = likes
            a.song_likes = model(list(likes))
        # Two releases can have identical display labels, but different recordings.
        active_row = -1
        s = self.panel.player.snapshot()
        if self.library and s.remote and s.index>=0:
            active = self.panel.player.linked_tracks(s.directory)
            if isinstance(active,tuple) and s.index < len(active):
                current = active[s.index]
                recording = _record_id(current)
                for i,r in enumerate(page):
                    if ((r.index>=0 and self.library.tracks[r.index]==current)
                            or (r.candidate and recording and _record_id(r.candidate)==recording)
                            or (r.candidate and self._playing and current is self._playing()
                                and favorites.key(self.library,r)==self._playing_key)):
                        active_row = i
                        break
        if getattr(a,"song_active_row",None) != active_row:
            a.song_active_row = active_row
        count = len(self.hits)
        unavailable = len(self.failed) if scope=="all" else int(scope in self.failed)
        if self.note:
            message = self.note
        elif self.kind=="library":
            message = "正在读取曲库…"
        elif self.kind=="resolve":
            message = "正在调用自定义音源…"
        elif self.kind:
            message = f"正在搜索  ·  已返回 {a.song_hits} 首"
        elif scope=="liked":
            message = (f"喜欢的歌曲  ·  {total} 首" if total else "没有匹配的收藏" if self.query else
                       "请切回收藏时使用的曲库" if self.book.likes else "轻点歌曲旁的爱心即可收藏")
        elif not self.query:
            if getattr(self.library,"folder",None) and scope=="all":
                message = "个人目录已启用  ·  搜索后点播"
            elif getattr(self.library,"resolver",None) and scope=="all" and not count:
                name = self.library.resolver.name[:14]
                message = f"{name} 已启用  ·  搜索或查看喜欢的歌曲"
            elif scope in ("my","all") and not count:
                message = ("输入歌名或歌手搜索" if getattr(self.library,"resolver",None) or getattr(self.library,"folder",None)
                           else "请先在「自定义源」添加或启用音源")
            elif scope in ("kw","wy"):
                alias = "小蜗音乐" if scope=="kw" else "小芸音乐"
                message = f"洛雪中的「{alias}」  ·  输入歌名或歌手搜索"
            else:
                message = (f"{self.library.name[:14]}  ·  {count} 首" if scope in ("my","all") and self.library
                           else "输入歌手或曲名后点搜索")
        elif not self.submitted and scope!="my":
            message = f"曲库匹配 {count} 首  ·  点搜索联网查询"
        else:
            candidates = self._candidates
            message = (f"{candidates} 首可点播" if candidates and not count else
                       f"{count} 首可播放  ·  {candidates} 条可解析播放" if candidates else
                       f"{a.song_hits} 条结果  ·  {count} 首可点播" if count or not a.song_hits else
                       f"{a.song_hits} 条歌曲资料  ·  当前曲库无音频")
            if unavailable:
                message += f"  ·  {unavailable} 个来源未响应"
        if a.song_online_note != message:
            a.song_online_note = message

    def act(self,action,n):
        a = self.ui
        if not (a.song_offset <= n < min(a.song_hits,len(self.results),a.song_offset+(2 if a.song_typing else 8))):
            return
        row = self._page[n-a.song_offset]
        liked = _TABS[a.song_scope][0]=="liked"
        if action=="select-song" and liked:
            action = "play"
        if action=="select-song":
            # The LX desktop uses 400 ms. Also compare the recording itself:
            # an incoming provider result can move another song into this row.
            now = time.monotonic()
            if not self.pick or self.pick[:2]!=(n,row) or now-self.pick[2]>.4:
                self.pick = (n,row,now)
                a.song_selected = n-a.song_offset
                a.song_online_note = ("此版本只有资料" if row.index<0 and not row.candidate else
                                      "双击曲名，或轻点右侧按钮")
                return
            action = "play"
        self.pick = None
        a.song_selected = -1
        if action=="like":
            if liked and self.kind=="resolve" and self._resolving==favorites.key(self.library,row):
                self.cancel()
            self.note = self.book.toggle(self.library,row,a)
            self.rows()
            return
        if (action=="play" and a.song_active_row==n-a.song_offset and
                self.panel.player.snapshot().state in ("playing","paused")):
            if self.kind=="resolve":
                self.cancel()
            self.panel.player.toggle()
            return
        library,rows = self.library,self.results
        if row.index<0 and not row.candidate:
            self.note = ("当前音源暂不可播，已保留收藏" if liked else
                         "仅有歌曲资料，当前曲库没有这个版本的音频")
        elif action=="play-next":
            if row.index < 0:
                from lx_dispatch import Choice
                if not isinstance(row.candidate,Choice):
                    return
                track = row.candidate
            else:
                track = library.tracks[row.index]
            self.note = ("下一首  ·  "+row.row[1][:18] if self.panel.player.play_next(track)
                         else "未加入，请检查播放状态或队列容量")
        elif row.index<0 or (liked and len(rows)!=len(self.hits) and getattr(library,"resolver",None)):
            self.note = "" if row.index<0 else "正在整理播放队列…"
            a.song_typing = False
            self._task("resolve",lambda cancelled:_freeze(library,rows,n,row,cancelled))
            self._resolving = favorites.key(library,row)
        else:
            self.note = ""
            self._playing = self._playing_key = None
            self._start(*_freeze(library,rows,n,row))
            return
        self.rows()

    def _start(self,tracks,n):
        a = self.ui
        self.cancel()
        self.pending = tracks[n].title
        a.song_typing = False
        a.song_scene = False
        a.song_loading = True
        a.song_error = ""
        self.panel.previous = None
        self.panel.player.play_results(tracks,n)
