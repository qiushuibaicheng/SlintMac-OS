"""Session-only controller. Phone input never triggers network or audio by itself."""
import ipaddress
import bisect
import re
import queue
import threading
from urllib.parse import urlsplit
from music_player import MusicPlayer
from music_visual import MODES, Sleeves, queue_page


_WAVE_X = tuple(f"M{5+i*5} " for i in range(93))
_WAVE_Y = tuple(f"{25-max(1,v)}v{2*max(1,v)}" for v in range(25))
_PLAIN_PAGE = 6


def _phone(ip):
    try:
        address = ipaddress.IPv4Address(ip)
        if not address.is_unspecified and not address.is_loopback:
            return f"http://{address}:8891"
    except ValueError:
        pass
    return ""


def _qr(url, out):
    try:
        from receive import _qr
        out.put((url, _qr(url,compact=True)))
    except Exception:
        out.put((url,None))


def phone_reply(ok,message,private=True):
    return {"ok":ok,"private":private,("detail" if ok else "error"):message}


def phone_url(a,field):
    root = _phone(a.ip_text) or _phone(a.wg_ip_text)
    return root + "/" + field if root else ""


def _clock(seconds):
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    return f"{minutes}:{seconds:02d}"


def _origin(link):
    try:
        site = urlsplit(link)
        if (site.scheme in ("https", "http") and site.hostname and site.username is None
                and len(link) <= 4096 and not any(ord(c) < 33 for c in link)):
            return site.hostname.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        pass
    return ""


class Panel:
    def __init__(self, ui, slint):
        self.ui, self.slint = ui, slint
        self.player = MusicPlayer(ui.volume, ui.muted)
        self.previous = self.tracks = None
        self._sleeve = Sleeves()
        from music_stage import Stage
        self._record = Stage()
        self._texture = None
        self._accent = 0
        self._line_rows = ()
        self._lyric_key = None
        self._lyric_choice = None
        # Keep the user's timed-lyric preference across songs. A plain page
        # or unavailable native renderer may temporarily show the reader.
        ui.song_mv = True
        ui.song_mv_active = False
        self._plain = ()
        self._queue_rows = ()
        self._queue_snapshot = None
        self._mode = getattr(ui,"_state",{}).get("music_mode","order")
        if self._mode not in MODES:
            self._mode = "order"
        if self._mode!="order":
            self.player.set_mode(self._mode)
        ui.song_mode = MODES[self._mode]
        self.pending = False
        self.draft = ""
        self.images = queue.SimpleQueue()
        self.next_poll = 0
        self._view_live = False
        self._local_page = None
        self.history = [0] * 93
        self.waving = False
        self._meter_requested = False
        self.ui.song_scene = False
        self.ui.src_mode = 0
        self.sources = None
        self.browser = None
        self._initial_browse = False
        self._compose = None
        self._words = ()
        self.ui.song_online = False
        self.ui.song_online_note = ""
        self._matches = queue.SimpleQueue()
        self._match_ticket = None
        self.ui.song_lx = self.ui.song_typing = False
        self.ui.song_query = ""
        self.ui.song_card = False
        self.directory = None
        self._tiles = {}
        self.results = self.refs = ()
        self.chosen = False
        self._ticket = None
        self._cards = queue.SimpleQueue()

    def phone(self, data):
        a = self.ui
        expected = {2:"add",8:"bind"}.get(a.src_mode,"song" if a.song_adding else "")
        if "field" in data and (not expected or data["field"] != expected):
            return phone_reply(False,"盒子已切换页面，请重新打开对应的音乐链接窗口")
        if a.src_mode:
            return self.sources.phone(data)
        if not a.song_adding and not a.song_scene and not a.song_card:
            value = data.get("text","")
            if data.get("action") == "type" and isinstance(value,str) and "://" not in value:
                if not value.strip() or len(a.song_query+value)>64:
                    return phone_reply(False,"请输入歌名或歌手，搜索框最多 64 个字符")
                self.search(a.song_query + value, False)
            elif data.get("key") == "BackSpace":
                self.search(a.song_query[:-1], False)
            elif data.get("key") == "clear":
                self.search("",False)
            else:
                return phone_reply(False,"搜索框只接收歌名或歌手。请在盒子上打开「关联曲库」后发送链接")
            return phone_reply(True,"已输入音乐搜索框",False)
        if not a.song_adding or self.pending:
            return phone_reply(False,"请先打开音乐搜索框或链接窗口，等待正在进行的检查完成")
        if data.get("action") == "type":
            # Each paste replaces the previous value. No Return-to-connect,
            # including from phone keyboards that append an implicit Enter.
            self.draft = str(data.get("text","")).strip()[:4097]
        elif data.get("key") == "BackSpace":
            self.draft = self.draft[:-1]
        elif data.get("key") == "clear":
            self.draft = ""
        else:
            return phone_reply(False,"请在盒子上点「连接曲库」")
        origin = _origin(self.draft)
        a.song_origin = "已收到  ·  " + origin[:55] if origin else ""
        a.song_error = "已收到文字，请发送完整的 HTTPS 或局域网链接" if self.draft and not origin else ""
        if not self.draft and data.get("action")=="type":
            return phone_reply(False,"请输入链接")
        return phone_reply(not a.song_error,a.song_error or ("已收到，请在盒子上点「连接曲库」" if origin else "已清空"))

    def _dismiss_link(self):
        a = self.ui
        self.draft = ""
        a.song_origin = a.song_phone = ""
        a.song_adding = a.song_has_qr = False
        # A late result belongs only to its original link dialog.
        self.images = queue.SimpleQueue()
        a.song_qr = self.slint.Image()

    def _clear_card(self):
        self._ticket = self._match_ticket = None
        a = self.ui
        a.song_card = a.song_has_photo = False
        a.song_card_title = a.song_card_artist = ""
        a.song_card_note = ""
        a.song_photo = self.slint.Image()

    def _card(self, entry, index):
        a = self.ui
        self._clear_card()
        a.song_typing = False
        a.song_card = True
        a.song_card_title, a.song_card_artist = entry.title, entry.artist
        a.song_card_note = "已匹配同步歌词" if entry.lrc else "已导入的歌曲资料"
        if index in self._tiles:
            a.song_photo, a.song_has_photo = self._tiles[index], True
        ticket = self._ticket = object()
        if entry.cover:
            def decode():
                try:
                    data = entry.artwork(lambda:self._ticket is not ticket)
                    if data and self._ticket is ticket:
                        self._cards.put((ticket,bytearray(data)))
                except Exception:
                    pass
            try:
                threading.Thread(target=decode, daemon=True, name="music-card").start()
            except (RuntimeError, OSError):
                self._ticket = None

    def _resolve(self):
        a = self.ui
        if not a.song_card or self._match_ticket or not a.song_remote:
            return
        title, artist, directory = a.song_card_title, a.song_card_artist, self.directory
        tracks = self.player.linked_tracks(directory)
        ticket = self._match_ticket = object()
        a.song_card_note = "正在当前个人曲库中匹配…"

        def lookup():
            try:
                import lx_personal
                from lx_host import ScriptError
                index = lx_personal.match(lx_personal.active(),title,artist,tracks,
                                          lambda:self._match_ticket is not ticket)
                result = index, ""
            except ValueError as exc:
                result = -1, str(exc) if isinstance(exc, ScriptError) else "音源不可用"
            except Exception:
                result = -1, "匹配失败，请检查自定义源"
            if self._match_ticket is ticket:
                self._matches.put((ticket,directory,*result))
        try:
            threading.Thread(target=lookup,name="lx-match",daemon=True).start()
        except (OSError,RuntimeError):
            self._match_ticket = None
            a.song_card_note = "暂时无法匹配"

    def _finish_match(self):
        a, p = self.ui, self.player
        while not self._matches.empty():
            ticket, directory, index, message = self._matches.get()
            if ticket is not self._match_ticket or not a.song_card:
                continue
            self._match_ticket = None
            if message or not 0 <= index < len(p.linked_tracks(directory)):
                a.song_card_note = message or "歌单已更新，请重试"
                continue
            self._clear_card()
            p.set_order()
            p.play(index)
            a.song_scene = True
            self.previous = None

    def _word_request(self):
        # Share the desktop's idle-reclaimed IME process. Do not change text
        # until a candidate is chosen. Full pinyin is itself a useful query.
        a = self.ui
        if self._compose:
            self._compose.set()
            self._compose = None
        if self._words:
            self._words = ()
            a.song_words = self.slint.ListModel([])
        if not a.song_typing or not a.song_online or not hasattr(a,"_start_ime"):
            return
        tail = re.search(r"(?<![a-z])([a-z]{2,24})$",a.song_query)
        if tail:
            a._start_ime()
            self._compose = threading.Event()
            a._ime_jobs.put((self._compose,tail[1]))

    def accept_word(self,token,buf,words):
        if not self._compose or token is not self._compose:
            return False
        self._compose = None
        a = self.ui
        if a.music_open and a.song_online and a.song_typing and a.song_query.endswith(buf):
            # When reopening a submitted query, prefer actual titles over IME homophones.
            found = []
            if self.browser and self.browser.query == buf:
                import music_finder as finder
                sound = self.browser.batches.get("_syllables",())
                if sound:
                    found = [row.row[1] for row in self.browser.results[:6]
                             if finder._sounds_like(finder._fold(row.row[1]),sound)]
            self._words = tuple(dict.fromkeys([*found,*words]))[:6]
            self._syllables = buf
            a.song_words = self.slint.ListModel(list(self._words))
        return True

    def search(self, text, typing):
        a = self.ui
        a.song_query = "".join(x for x in text if x.isprintable())[:64]
        a.song_typing = typing
        self._word_request()
        if a.song_online:
            self.browser.search()
            return
        self._rows(self.player.snapshot(),0)

    def compact(self):
        """No hidden input or live link target behind a narrow player."""
        a = self.ui
        if a.src_mode:
            self.sources.close()
        if a.song_adding:
            self._dismiss_link()
        if a.song_card:
            self._clear_card()
        if a.song_typing:
            a.song_typing = False
            self._compose = None

    def focus(self, visible):
        # Keep queue, search results, page and listening view while minimized.
        # Avoid going through show(), which starts a new library scan.
        if not visible:
            self.compact()
            self._release_view()
        self.ui.music_open = visible
        self.next_poll = 0
        if visible:
            self.poll(0)

    def shutdown(self):
        # The window was closed, including via Mission Control. Do not start
        # a refresh of the local collection as the last player is going away.
        self.focus(False)
        if self.browser:
            self.browser.close()
        self.player.close()
        a = self.ui
        a.song_scene = a.song_playing = a.song_loading = False
        a.song_query = ""

    def action(self, name, n):
        a, p = self.ui, self.player
        self.next_poll = 0
        if name=="mode":
            import time
            modes = tuple(MODES)
            self._mode = modes[(modes.index(self._mode)+1)%len(modes)]
            p.set_mode(self._mode)
            a.song_mode = MODES[self._mode]
            if isinstance(getattr(a,"_state",None),dict):
                a._state["music_mode"] = self._mode
                a._save_at = time.monotonic()+.3
            return
        if name=="lyric-seek":
            s = p.snapshot()
            if (a.song_scene and a.song_show_lines and not a.song_mv_active and s.art and self._lyric_key
                    and self._lyric_key[0]==id(s.art.lyrics) and 0<=n<5):
                pos = self._lyric_key[1]+n-2
                if 0<=pos<len(s.art.lyrics):
                    p.seek(s.art.lyrics[pos][0])
            return
        if name=="plain-page":
            s = p.snapshot()
            if (self._plain and n in (-1,1) and a.music_open and a.song_scene and a.song_show_lines
                    and s.art and not s.art.lyrics and self._plain is getattr(s.art,"plain",None)
                    and self.previous and self.previous.tracks is s.tracks and self.previous.index == s.index):
                page = a.song_plain_page + n
                if 1 <= page <= a.song_plain_pages:
                    self._read_page(page)
            return
        if name in ("switch-pane", "choose-pane"):
            if a.song_has_lines:
                if name == "choose-pane":
                    timed = not self._plain and getattr(a, "song_disc", False)
                    if n not in (0, 1, 2) or (n == 2 and not timed):
                        return
                    if timed and n:
                        a.song_mv = n == 2
                    self._lyric_choice = n != 0
                else:
                    self._lyric_choice = not a.song_show_lines
                a.song_show_lines = self._lyric_choice
                if self._plain:
                    self._read_page(a.song_plain_page)
            return
        if name=="queue-page":
            self._queue(p.snapshot(),a.song_queue_offset+6*n)
            return
        if name=="queue-pick":
            s = p.snapshot()
            last = self._queue_snapshot
            if (a.song_scene and not s.scanning and last and s.tracks is last[0]
                    and s.order is last[1] and 0<=n<len(self._queue_rows)):
                row = self._queue_rows[n]
                if row == s.index and s.state in ("paused","playing"):
                    p.toggle()
                else:
                    p.play(row)
            return
        if name.startswith("src-"):
            if name == "src-open":
                if a.song_scene or a.song_card or a.song_adding or not a.music_open:
                    return
                a.song_typing = False
                if self.sources is None:
                    from lx_panel import Manager
                    self.sources = Manager(self)
            if self.sources is not None:
                was_open = bool(a.src_mode)
                if name=="src-open" and a.song_online:
                    self.browser.cancel()
                self.sources.action(name,n)
                if was_open and not a.src_mode and a.song_online:
                    self.browser.open()
            return
        if a.src_mode:
            if name in ("hide","stop","scene","inbox","show"):
                self.sources.close()
            elif name in ("toggle","next","prev","seek"):
                if p.snapshot().state not in ("playing","paused","loading"):
                    return
            else:
                return
        if name=="catalog" and n==2:
            if a.song_adding or a.song_scene or a.song_card:
                return
            if self.browser is None:
                from music_discovery import Browser
                self.browser = Browser(self)
            self.chosen = True
            a.song_error = ""
            self._local_page = None
            self.browser.open()
            return
        if a.song_online:
            if name=="word":
                if (a.song_typing and 0<=n<len(self._words) and a.song_query.endswith(self._syllables)):
                    self.search(a.song_query[:-len(self._syllables)]+self._words[n],True)
                return
            if name=="find":
                self.browser.find()
                return
            if name=="scope":
                self.browser.scope(n)
                return
            if name=="find-cancel":
                self.browser.cancel()
                self.browser.note = "已取消"
                self.browser.rows()
                return
            if name=="info":
                self.browser.info()
                return
            if name=="page":
                self.browser.rows(a.song_offset+8*n)
                return
            if name in ("play","play-next","like","select-song"):
                self.browser.act(name,n)
                return
            if name=="refresh":
                self.browser.open()
                return
            if name=="available":
                self.search("",False)
                if self.browser.library:
                    self.browser.scope(1)
                else:
                    self.browser.open()
                return
            if name=="public":
                a.song_query = ""
                self.browser.open()
                return
            if name=="start-search":
                self.search("",True)
                self.browser.scope(0)
                a.song_typing = True
                return
            if name in ("catalog","stop","inbox","add","hide"):
                if name=="hide":
                    self.chosen = False
                if name=="catalog" and n==0:
                    # Always enter the queue at the current recording, without a search filter.
                    a.song_query = ""
                self.browser.close()
                self.previous = None
                self._rows(p.snapshot(),0)
        if name == "resolve":
            self._resolve()
        elif name == "catalog":
            self.chosen = True
            a.song_lx = bool(n and self.directory and self.directory.entries)
            a.song_error = ""
            self.search(a.song_query, False)
        elif name == "key":
            q = a.song_query
            if n == -1:
                q = q[:-1]
            elif n == -2:
                q = ""
            elif 32 <= n < 127:
                q += chr(n).lower()
            self.search(q, n != -3 and (n != -2 or a.song_typing))
        elif name == "reset":
            self.search("", False)
        elif name == "dismiss-card":
            self._clear_card()
        elif name == "show":
            a.music_open = True
            self._initial_browse = not self.chosen
            a.song_scene = p.snapshot().state in ("playing","paused","loading")
            self.previous = None
            if not p.snapshot().remote and not p.snapshot().scanning:
                p.refresh()
            self.poll(0)
        elif name in ("scene","library"):
            a.song_scene = name == "scene"
            if not a.song_scene:
                self._record.stop(a)
            a.song_typing = False
        elif name in ("stop","hide","inbox","back"):
            self._clear_card()
            a.song_typing = False
            if name in ("stop","inbox"):
                self.chosen = False
                a.song_query = ""
            if name == "stop" or self.pending:
                p.stop()
            if name == "stop" and p.snapshot().remote:
                p.refresh()
            self.pending = False
            self._dismiss_link()
            a.song_error = ""
            a.song_scene = False
            a.music_open = name == "back"
            if not a.music_open:
                self._release_view()
            if name == "inbox":
                a.wm("go",6)
        elif name == "add":
            self._clear_card()
            a.song_typing = False
            a.song_error = ""
            a.song_adding = True
            url = phone_url(a,"song")
            a.song_phone = url or "请先连接网络"
            if url:
                threading.Thread(target=_qr, args=(url,self.images), daemon=True).start()
        elif name == "clear":
            self.phone({"key":"clear"})
        elif name == "connect" and a.song_adding and not self.pending:
            if not _origin(self.draft):
                a.song_error = "请先通过手机键盘发送完整链接"
                return
            self.pending = True
            a.song_error = ""
            p.connect(self.draft)
        elif name == "cancel":
            self.pending = False
            p.stop()
        elif name == "refresh":
            p.refresh()
        elif name == "page":
            self._rows(p.snapshot(),a.song_offset+8*n)
        elif name == "seek":
            p.seek(p.snapshot().duration * max(0,min(1000,n))/1000)
        elif name == "play":
            s = p.snapshot()
            if (s.tracks is self.tracks and s.directory is self.directory and not s.scanning and 0 <= n < len(self.refs)
                    and a.song_offset <= n < a.song_offset+8):
                if self.refs[n] < 0:
                    index = self.results[n]
                    self._card(self.directory.entries[index], index)
                    return
                n = self.refs[n]
                a.song_typing = False
                p.set_order(tuple(dict.fromkeys(i for i in self.refs if i>=0)))
                if s.index != n or s.state not in ("playing","paused"):
                    p.play(n)
                a.song_scene = True
                self.previous = None
        elif not p.snapshot().scanning and name in ("toggle","next","prev"):
            if p.snapshot().tracks and p.snapshot().state in ("stopped","error") and not a.song_adding:
                a.song_scene = True
                self.previous = None
            {"toggle":p.toggle,"next":p.next,"prev":p.previous}[name]()

    def _release_view(self):
        # A paused player may return the same snapshot indefinitely. Release
        # the UI's buffers on hide rather than waiting for a playback update.
        self._view_live = False
        self._release_material()
        self._sleeve.clear()
        self._queue_snapshot = self._local_page = None
        self._queue_rows = ()
        self._lyric_key = None
        if self._plain:
            self._plain = ()
            self.ui.song_plain_text = ""
            self.ui.song_plain_page = self.ui.song_plain_pages = 0
            self.ui.song_has_lines = self.ui.song_show_lines = False
        self._tiles.clear()
        self.ui.song_embedded = False
        self.ui.song_cover = self.slint.Image()
        self.ui.song_tiles = self.slint.ListModel([])
        if self.waving:
            self.history = [0] * 93
            self.ui.song_wave = ""
            self.waving = False
        if self._meter_requested:
            self._meter_requested = False
            self.player.set_meter(False)

    def _rows(self, s, offset):
        a = self.ui
        if self.tracks is not s.tracks or self.directory is not s.directory or a.song_online:
            self._local_page = None
        self.tracks = s.tracks
        a.song_count = len(s.tracks)
        if self.directory is not s.directory:
            self._tiles.clear()
        d = self.directory = s.directory
        a.song_lx_count = len(d.entries) if d else 0
        if a.song_online:
            self.browser.rows()
            return
        a.song_lx = bool(a.song_lx_count and a.song_lx)
        labels = d.titles if a.song_lx else s.tracks
        if d is None:
            self.results = tuple(range(len(labels)))
        else:
            self.results = (d.lx if a.song_lx else d.local).search(a.song_query)
        self.refs = tuple(d.audio[i] for i in self.results) if a.song_lx else self.results
        a.song_hits = len(self.results)
        if offset is None:
            offset = self.refs.index(s.index)//8*8 if s.index >= 0 and s.index in self.refs else 0
        a.song_offset = max(0,min(offset,((len(self.results)-1)//8)*8))
        view = slice(a.song_offset,a.song_offset+8)
        page = self.results[view]
        key = a.song_lx, page, self.refs[view]
        if self._local_page == key:
            return
        self._local_page = key
        photos = []
        # A long local library must not leave one Slint image per track.
        self._tiles = {i:self._tiles[i] for i in page if a.song_lx and i in self._tiles}
        if a.song_lx:
            from music_catalog import THUMB
            for i in page:
                if i not in self._tiles and d.thumbs[i]:
                    pixels = memoryview(bytearray(d.thumbs[i])).cast("B", shape=(THUMB,THUMB,3))
                    self._tiles[i] = self.slint.Image.load_from_array(pixels)
                photos.append(self._tiles.get(i) or self.slint.Image())
        a.song_tiles = self.slint.ListModel(photos)
        a.song_refs = self.slint.ListModel(list(self.refs[view]))
        a.song_titles = self.slint.ListModel([labels[i] for i in page])

    def _levels(self, s, reset):
        a = self.ui
        if (not a.song_scene or not getattr(a,"motion",True) or s.state != "playing"
                or getattr(a,"mission_open",False) or getattr(a,"finder_open",False)):
            if self.waving:
                self.history = [0] * 93
                a.song_wave = ""
                self.waving = False
            return
        if reset:
            self.history = [0] * 93
            if self.waving:
                a.song_wave = ""
                self.waving = False
        sample = max(0,min(24,round(24 * s.level)))
        h = self.history
        # Shifting a constant window cannot change either path.
        if h[-1] == sample and h.count(sample) == len(h):
            return
        self.waving = True
        h.pop(0)
        h.append(sample)
        a.song_wave = "".join(x + _WAVE_Y[v] for x,v in zip(_WAVE_X,h))

    def _queue(self,s,offset=None):
        a = self.ui
        previous, rows = self._queue_snapshot, self._queue_rows
        off,self._queue_rows,count = queue_page(s,offset)
        # Only these identities are needed to reject stale taps. Retaining the
        # entire snapshot would also pin an earlier version of the artwork.
        self._queue_snapshot = (s.tracks,s.order)
        a.song_queue_offset = off
        a.song_queue_count = count
        a.song_queue_current = self._queue_rows.index(s.index) if s.index in self._queue_rows else -1
        if previous and previous[0] is s.tracks and rows == self._queue_rows:
            return
        rows = [s.tracks[i].partition(" - ") for i in self._queue_rows]
        a.song_queue_artists = self.slint.ListModel([artist if sep else "" for artist,sep,_ in rows])
        a.song_queue = self.slint.ListModel([title if sep else artist for artist,sep,title in rows])

    def _release_material(self):
        self._record.stop(self.ui)
        self._texture = None
        self._line_rows = ()
        if getattr(self.ui,"song_has_wash",False):
            self.ui.song_has_wash = False
            self.ui.song_wash = self.slint.Image()

    def _project(self,s,now):
        self._record.update(self.ui,self._texture,s,self._lyric_key,self._line_rows,now,self._accent)

    def _read_page(self, page):
        # Keep the renderer's text layout bounded even for a long booklet.
        # There is no synthetic timeline or seek target for untimed words.
        a = self.ui
        a.song_plain_page = page
        start = (page - 1) * _PLAIN_PAGE
        a.song_plain_text = ("\n\n".join(self._plain[start:start + _PLAIN_PAGE])
                             if page and a.song_show_lines else "")

    def _paint(self):
        palette = self._sleeve.take()
        if not palette:
            return
        from music_art import SIZE
        pixels = memoryview(palette.cover).cast("B",shape=(SIZE,SIZE,3))
        a = self.ui
        a.song_cover = self.slint.Image.load_from_array(pixels)
        a.song_bg = self.slint.Color(palette.bg)
        a.song_glow = self.slint.Color(palette.glow)
        a.song_accent = self.slint.Color(palette.accent)
        self._texture = getattr(palette,"texture",None)
        self._accent = int(palette.accent[1:],16)
        wash = getattr(palette,"wash",None)
        if wash:
            a.song_wash = self.slint.Image.load_from_array(memoryview(wash).cast("B",shape=(144,192,3)))
            a.song_has_wash = True
        a.song_embedded = True

    def _details(self, s, old):
        a = self.ui
        art = s.art
        # Appending a queued recording must not tear down the active disc.
        same_art = bool(old and art and art is old.art)
        changed = not old or s.index!=old.index or (old.tracks is not s.tracks and not same_art)
        if changed or old.order is not s.order or old.tracks is not s.tracks:
            self._queue(s)
        if changed:
            self._lyric_key = self._lyric_choice = None
            self._release_material()
            self._sleeve.clear()
            a.song_embedded = False
            a.song_cover = self.slint.Image()
            if s.index<0 and hasattr(self.slint,"Color"):
                a.song_bg = self.slint.Color("#191e35")
                a.song_glow = self.slint.Color("#563453")
                a.song_accent = self.slint.Color("#ffc1d5")
        if changed or art is not old.art:
            title = s.tracks[s.index] if 0 <= s.index < len(s.tracks) else "选择一首歌"
            artist, sep, name = title.partition(" - ")
            a.song_title = art.title if art and art.title else name if sep and name else title
            a.song_artist = art.artist if art and art.artist else artist if sep else (
                "在线音乐" if s.remote else "本机音乐" if s.tracks else "沉浸播放")
        # Fast skips can generate several loading snapshots in a row. Wait
        # until playback or actual art before drawing a synthetic sleeve.
        if (s.index>=0 and (art or s.state in ("playing","paused")) and
                (changed or art is not old.art or old.state == "loading") and hasattr(self.slint,"Color")):
            self._sleeve.request(a.song_title,a.song_artist,art.cover if art and art.cover else b"",
                                  getattr(art,"genre","") or "")
        if changed or old.position != s.position or old.order is not s.order or old.art is not art:
            lines = art.lyrics if art else ()
            plain = getattr(art,"plain",()) if not lines else ()
            i = bisect.bisect_right(lines,s.position,key=lambda row:row[0])-1 if lines else -1
            key = (id(lines),i) if lines else None
            if changed or key != self._lyric_key or plain is not self._plain:
                same_page = not changed and plain and plain == self._plain
                self._lyric_key = key
                a.song_has_lines = bool(lines or plain)
                a.song_show_lines = a.song_has_lines and self._lyric_choice is not False
                if changed or plain or self._plain:
                    self._plain = plain
                    a.song_plain_pages = (len(plain) + _PLAIN_PAGE - 1) // _PLAIN_PAGE
                    self._read_page(a.song_plain_page if same_page else int(bool(plain)))
                self._line_rows = (tuple(lines[j][1] if 0<=j<len(lines) else "" for j in range(i-2,i+3))
                                   if lines else ())
                a.song_lines = self.slint.ListModel(list(self._line_rows))
                if lines:
                    a.song_lyric = lines[i][1] if i >= 0 else ""
                    a.song_next = lines[i+1][1] if i+1 < len(lines) else ""
            if not lines and (changed or old.order is not s.order or old.art is not art):
                order = s.order if s.order is not None else range(len(s.tracks))
                pos = order.index(s.index) + 1 if s.index in order else len(order)
                a.song_lyric = "下一首" if pos < len(order) else ""
                a.song_next = s.tracks[order[pos]] if pos < len(order) else ""

    def poll(self, now):
        if now < self.next_poll and self._cards.empty() and self._matches.empty():
            return
        a = self.ui
        if a.src_mode:
            self.sources.poll()
        elif a.song_online:
            self.browser.poll()
        if not self._matches.empty():
            self._finish_match()
        s = self.player.snapshot()
        if not a.music_open and self._view_live:
            self._release_view()
        old = self.previous
        if a.music_open and not self._view_live:
            self._view_live = True
            old = None
        visible_scene = (a.music_open and a.song_scene and not getattr(a,"mission_open",False)
                         and not getattr(a,"finder_open",False))
        wanted = (visible_scene and s.state in ("playing","loading")
                  and getattr(a, "motion", True))
        meter_changed = wanted != self._meter_requested
        if meter_changed:
            self._meter_requested = wanted
            self.player.set_meter(wanted)
        busy = old is None or s.scanning or s.state == "loading"
        self.next_poll = now + (.5 if not a.music_open else .02 if busy else
                                .047 if visible_scene and s.state=="playing" else .12)
        if (a.src_mode and a.src_busy) or (a.song_online and self.browser.ticket):
            self.next_poll = now+.045
        if a.song_adding and not self.images.empty():
            url, data = self.images.get()
            if url == a.song_phone and data is not None:
                a.song_qr = self.slint.Image.load_from_array(data)
                a.song_has_qr = True
        while not self._cards.empty():
            ticket, data = self._cards.get()
            if a.song_card and self._ticket is ticket:
                from music_art import SIZE
                pixels = memoryview(data).cast("B",shape=(SIZE,SIZE,3))
                a.song_photo = self.slint.Image.load_from_array(pixels)
                a.song_has_photo = True
        if a.music_open and not self._record.active and (s is not old or meter_changed) and (wanted or self.waving):
            self._levels(s,not old or old.index != s.index or old.tracks is not s.tracks)
        if s is old:
            if a.music_open:
                self._paint()
                self._project(s,now)
            return
        self.previous = s
        if not old or old.state != s.state:
            a.song_playing = s.state == "playing"
        if not a.music_open:
            return
        if self.pending and not s.scanning:
            self.pending = False
            if s.remote and not s.error:
                self._dismiss_link()
                self.chosen = False
                a.song_query = ""
                a.song_lx = False
        if self._initial_browse and not s.scanning:
            self._initial_browse = False
            if (not s.error and not s.remote and not self.chosen and not a.src_mode
                    and not a.song_adding and not a.song_typing and not a.song_card):
                self.action("catalog",2)
        if not old or s.scanning != old.scanning:
            a.song_scanning = s.scanning
        if not old or s.state != old.state or s.scanning != old.scanning:
            a.song_loading = s.state == "loading" or (a.song_online and s.scanning and bool(self.browser.pending))
        if not old or s.remote != old.remote:
            a.song_remote = s.remote
        if (not old or old.error != s.error) and (not a.song_adding or s.error):
            a.song_error = s.error
        if self.tracks is not s.tracks or self.directory is not s.directory or not old:
            self._rows(s,None)
        elif old.index != s.index and not a.song_typing and not a.song_card:
            self._rows(s,None)
        if not old or old.index != s.index:
            a.song_index = s.index
        self._details(s,old)
        self._paint()
        self._project(s,now)
        if a.song_online and self.browser.pending:
            if s.scanning:
                artist,_,title = self.browser.pending.partition(" - ")
                a.song_title = title or artist
                a.song_artist = artist if title else "在线曲库"
                a.song_lyric = a.song_next = ""
            else:
                self.browser.pending = ""
        if not old or old.duration != s.duration:
            a.song_seconds = round(s.duration)
            a.song_duration = _clock(s.duration)
        if not old or int(old.position) != int(s.position):
            a.song_elapsed = _clock(s.position)
        if not old or old.position != s.position or old.duration != s.duration:
            a.song_progress = min(1.,s.position/s.duration) if s.duration > 0 else 0.

