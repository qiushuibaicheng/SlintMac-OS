"""Shared native swipe queue. One foreground owner, one warm item, one DASH peek.

Only the launcher can read input events. The unprivileged player receives small
commands and temporary media URLs via pipes, never a device or a cookie jar.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import select
import socket
import subprocess
import threading
import time

RESUME = Path("/run/slint-os/video-return.json")
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="feed")
URL_TTL = 180
PEEK_LIMIT = getattr(select, "PIPE_BUF", 4096)
LOOKUP_ERRORS = (ValueError, OSError, HTTPException, KeyError, TypeError)
PLAYER_STATS = re.compile(
    r"rkplay status=-?\d+ frames=\d+ skipped=\d+ long=\d+ seconds=-?\d+\.\d{3}"
    r"|prep \d+ dir=[+-]?[01] warm=[012] ready_ms=\d+ wait_ms=\d+"
    r"|prefix \d+ video=[01] audio=[01] peek=[01]"
    r"|audio_fail [0-9]+ -?[0-9]+ [0-9]+ [0-9]+"
    r"|stream_fault [0-9]+ -?[0-9]+"
    r"|slide steps=\d+|switch \d+ \d+|paused [01]"
)


def item_id(row):
    return row.get("bvid") or row.get("id")


def media_url(url, *, dash=False):
    if dash and isinstance(url, str) and url.count("\t") == 1:
        tracks = url.split("\t")
        return url if all(u.startswith("https://") and media_url(u) for u in tracks) else ""
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        return ""
    if len(url) > 15500 or not url.isascii() or any(not 32 < ord(c) < 127 for c in url):
        return ""
    return url


@dataclass
class Entry:
    page: int
    index: int
    rows: list
    url: str
    serial: int = 1
    fetched: float = 0
    issued: float = 0
    ready: float = 0

    @property
    def vid(self):
        return item_id(self.rows[self.index])

    @property
    def expired(self):
        return time.monotonic() - self.fetched >= URL_TTL


class Lookup:
    """At most one foreground lookup and one speculative address, never media."""
    def __init__(self, anchor, step, fn, *args):
        self.anchor, self.step = anchor, step
        self.stop = threading.Event()
        self.watched = self.peek_checked = False
        self.future = _POOL.submit(fn, *args, self.stop)

    def cancel(self):
        # urllib cannot interrupt an in-flight request. Stop before the next one.
        self.stop.set()
        self.future.cancel()


class Playlist:
    """Keep the actual batches viewed. A rolling recommendation page is not repeatable."""
    def __init__(self, info):
        self.dy = info["source"] == "douyin"
        self.bili = info["source"] == "bili"
        self.cinema = info["source"] == "cinema"
        self.mode = info.get("mode", "feed")
        self.keyword = info.get("keyword", "")
        self.size = 4 if self.dy else 6
        self.first = Entry(int(info["page"]), int(info["index"]), info["items"],
                           media_url(info["url"], dash=not self.dy))
        if self.cinema:
            import cinema_source
            self.album, self.shelf = info["album"], info["shelf"]
            row = self.first.rows[self.first.index]
            if (self.mode != "cinema" or row.get("blocked") or not cinema_source.valid_page(row["url"])
                    or not cinema_source.valid_stream(self.first.url)):
                raise ValueError("Invalid cinema stream")
        self.pages = {int(k): v for k, v in info.get("history", {}).items()} if self.mode == "recommend" else {}
        self.pages[self.first.page] = self.first.rows
        self.loaded_at = dict.fromkeys(self.pages, time.monotonic())
        self.first.fetched = time.monotonic()
        self.urls = {self.first.vid: (self.first.fetched, self.first.url)}
        self.lock = threading.Lock()

    def _discover(self, page, seen):
        if not self.dy:
            import bili_account
            return bili_account.recommend(page, exclude=seen)
        import douyin_source
        rows = douyin_source.discover(page, exclude=seen)
        fresh = [r for r in rows if item_id(r) not in seen]
        return fresh or rows

    def _ahead(self, anchor, exclude=()):
        # One task handles both the page boundary and the first playable URL.
        # A worker never waits for another task in the same two-thread pool.
        return Lookup(anchor, 1, self.neighbour, anchor, 1, exclude)

    def _page(self, n, stop=None):
        if n < 1:
            return []
        with self.lock:
            if n in self.pages:
                return self.pages[n]
            seen = {item_id(r) for batch in self.pages.values() for r in batch}
        if self.cinema:
            import cinema_source
            rows = cinema_source.episodes(self.album, n)
        elif self.mode == "favs":
            name = "douyin_favs.json" if self.dy else "bili_favs.json"
            rows = json.loads((Path("/opt/slint_os") / name).read_text(encoding="utf-8"))
            rows = rows[(n-1)*self.size:n*self.size]
        elif self.dy or self.mode == "recommend":
            rows = self._discover(n, seen)
        else:
            import bili_source as bili
            rows = (bili.fetch_bili_search(self.keyword, n) if self.keyword
                    else bili.fetch_bili_popular(n))
        if not rows or (stop and stop.is_set()):
            return []
        with self.lock:
            if n in self.pages:
                return self.pages[n]
            self.pages[n] = rows
            self.loaded_at[n] = time.monotonic()
            if len(self.pages) > 12:
                old = max(self.pages, key=lambda p: abs(p-n))
                del self.pages[old], self.loaded_at[old]
        return rows

    def _remember(self, vid, ts, url):
        with self.lock:
            self.urls[vid] = ts, url
            if len(self.urls) > 80:
                del self.urls[next(iter(self.urls))]

    def cached_previous(self, cur, exclude):
        """Pure memory hit, even if both workers are finishing cancelled calls."""
        page, i, rows = cur.page, cur.index - 1, cur.rows
        with self.lock:
            if i < 0:
                page -= 1
                rows = self.pages.get(page)
                if not rows:
                    return None
                i = len(rows) - 1
            vid = item_id(rows[i])
            ts, url = self.urls.get(vid, (0, ""))
        if url and vid != cur.vid and vid not in exclude and time.monotonic() - ts < URL_TTL:
            return Entry(page, i, rows, url, fetched=ts)

    def _url(self, row, page, refresh=False):
        vid = item_id(row)
        now = time.monotonic()
        with self.lock:
            ts, url = self.urls.get(vid, (0, ""))
            loaded = self.loaded_at.get(page, 0)
        if not refresh and url and now - ts < URL_TTL:
            return ts, url  # A cache hit does not extend a signed address's lifetime.
        if self.cinema:
            import cinema_source
            url = cinema_source.play_url(row)
            return time.monotonic(), url if cinema_source.valid_stream(url) else ""
        if self.dy:
            import douyin_source
            if not refresh and now - loaded < URL_TTL and media_url(row.get("url")):
                return loaded, row["url"]
            url = douyin_source.resolve(vid)
        else:
            import bili_source
            url = bili_source.fetch_bili_play_url(vid, row.get("cid", ""))
        return time.monotonic(), media_url(url, dash=not self.dy)

    def neighbour(self, cur, delta, exclude=(), stop=None):
        """Skip unavailable items, without ever waiting in the input loop."""
        page, i, rows = cur.page, cur.index, cur.rows
        for _ in range(5):
            if stop and stop.is_set():
                return None
            i += delta
            if not 0 <= i < len(rows):
                if self.cinema and delta > 0 and rows and not rows[-1].get("has_more"):
                    return None
                if (delta > 0 and not self.dy and self.mode == "feed" and not self.keyword
                        and rows and rows[-1].get("has_more") is False):
                    return None
                page += delta
                rows = self._page(page, stop)
                if not rows:
                    return None
                i = 0 if delta > 0 else len(rows)-1
            row = rows[i]
            if self.cinema and row.get("blocked"):
                return None
            vid = item_id(row)
            if not vid or vid in exclude or vid == cur.vid:
                continue
            try:
                ts, url = self._url(row, page)
            except LOOKUP_ERRORS:
                if self.cinema:
                    return None
                continue
            if stop and stop.is_set():
                return None
            if url:
                self._remember(vid, ts, url)
                return Entry(page, i, rows, url, fetched=ts)
            if self.cinema:
                return None
        return None

    def resume(self, item, error):
        state = dict(page=item.page, items=item.rows, mode=self.mode, keyword=self.keyword,
                     source="douyin" if self.dy else "bili", error=error)
        if self.cinema:
            state.update(source="cinema", shelf=self.shelf, album=self.album, index=item.index)
        if self.mode == "recommend":
            with self.lock:
                state["history"] = self.pages.copy()
        return state

    def retry(self, item, progressive, stop):
        """One fresh address on a network error, or the existing DASH fallback."""
        row = item.rows[item.index]
        try:
            if progressive:
                import bili_source
                url = media_url(bili_source.fetch_bili_play_url(item.vid, row.get("cid", ""), progressive=True))
                ts = time.monotonic()
            else:
                ts, url = self._url(row, item.page, refresh=True)
        except LOOKUP_ERRORS:
            return None
        if url and not stop.is_set():
            self._remember(item.vid, ts, url)
            return Entry(item.page, item.index, item.rows, url, fetched=ts)
        return None


class Session:
    """Commit only on playing. The C player owns a single warm decoder slot."""
    def __init__(self, playlist, send):
        self.list = playlist
        self.send = send
        self.front = self.target = playlist.first
        self.serial = 1
        self.pending = self.ahead = self.warm = None
        self.side = None
        self.reverse_hint = False
        self.retrying = None
        self.rejected = set()
        self.retries = set()
        self.direction = self.queued = 0
        self.requested = self.queued_at = None
        self.notify = None
        self.ended = self.played = self.exit = False
        self.error = self.quality = ""

    def _issue(self, verb, item, step):
        now = time.monotonic()
        if verb == "play":
            self.dispatch = now
            self.stage = "ready" if item.ready else "warming" if item.issued else "cold"
        if not item.issued:
            item.issued = now
        source = 2 if self.list.cinema else int(self.list.dy)
        self.send(f"{verb} {item.serial} {step} {source} {item.url}")

    def start(self):
        self._issue("play", self.front, 0)

    @staticmethod
    def _matches(job, anchor, step):
        return (job and job.step == step and job.anchor.page == anchor.page
                and job.anchor.index == anchor.index and job.anchor.vid == anchor.vid)

    def _anticipate(self, item, step):
        """Use the spare metadata worker for the first cold neighbour.
        On a reverse swipe the spare may pre-open the previous DASH pair
        after forward warm has taken its slot. Never start a new decoder.
        """
        self.reverse_hint = False
        if not self.list.bili or "\t" not in item.url:
            return
        if step <= 0 and item.index > 0 and not self.list.cached_previous(item, self.rejected):
            if self.side:
                self.side.cancel()
            self.side = Lookup(item,-1,self.list.neighbour,item,-1,self.rejected.copy())
            self.reverse_hint = step < 0
            self._listen(self.side)
        elif step >= 0 and self.list.mode=="recommend" and len(item.rows)-item.index == 3:
            # Resolve a page crossing while two entries are still on screen.
            last=Entry(item.page,len(item.rows)-1,item.rows,"")
            if not self._matches(self.side,last,1) and not self._matches(self.ahead,last,1):
                if self.side:
                    self.side.cancel()
                self.side=self.list._ahead(last)

    def _take_forward(self,anchor):
        if self._matches(self.side,anchor,1):
            job,self.side=self.side,None
            return job
        return self.list._ahead(anchor)

    def _plan(self, anchor):
        if self.list.cinema:
            return  # Avoid reserving a decoder and expiring URLs for a whole episode.
        if not self._matches(self.ahead,anchor,1):
            if self.ahead:
                self.ahead.cancel()
            self.ahead = self._take_forward(anchor)
        if self.list.bili:
            self._listen(self.ahead)
            self._peek()

    def _peek(self):
        # Only the event loop writes commands. A late callback after reversal
        # merely wakes it; it cannot enqueue an old result or replace the warm.
        job = self.ahead
        anchor = self.target or self.warm
        if (self.reverse_hint and self.warm and not self.target
                and self._matches(self.side,self.front,-1)):
            # The protocol hint is keyed only by its two full URLs, not the
            # direction. A subsequent play always carries the user's direction.
            job,anchor=self.side,self.front
        if (not job or job.peek_checked or not self.list.bili or self.exit
                or self.direction < 0 or self.queued < 0 or job.stop.is_set()
                or not anchor or anchor.vid != job.anchor.vid or not job.future.done()):
            return
        job.peek_checked = True
        try:
            item = job.future.result()
        except Exception:
            return  # The normal lookup path handles failure when promoted.
        if (not item or item.vid in self.rejected or item.vid in (self.front.vid, anchor.vid)
                or item.expired
                or "\t" not in item.url or not media_url(item.url, dash=True)):
            return
        # The serial is only a hint. The C slot matches both complete URLs,
        # including when retries allocate a different serial for this item.
        line = f"peek {self.serial + 1} 1 0 {item.url}"
        if len(line) + 1 <= PEEK_LIMIT:
            self.send(line)

    def _watch(self, job):
        self.pending = job
        self._listen(job)

    def _listen(self, job):
        if self.notify and not job.watched and not job.future.done():
            job.watched = True
            writer = self.notify
            def wake(_):
                try:
                    writer.send(b".")
                except OSError:
                    pass  # Session closed, or an earlier wakeup is still pending.
            job.future.add_done_callback(wake)

    def _load(self, step, anchor=None):
        anchor = anchor or self.front
        if step < 0:
            cached = self.list.cached_previous(anchor, self.rejected)
            if cached:
                self._stage(cached, step)
                return
        if self._matches(self.ahead,anchor,step):
            job, self.ahead = self.ahead, None
        elif self._matches(self.side,anchor,step):
            job, self.side = self.side, None
        else:
            job = Lookup(anchor, step, self.list.neighbour, anchor, step, self.rejected.copy())
        self._watch(job)

    def _boundary(self, error=""):
        if self.ended:
            self.error = error
            self.exit = True
        elif self.direction:
            self.send("edge")
        self.direction = self.queued = 0
        self.requested = self.queued_at = None

    def resolve(self):
        self._peek()
        if not self.pending or not self.pending.future.done():
            return
        job, self.pending = self.pending, None
        retry, self.retrying = self.retrying, None
        try:
            item = job.future.result()
        except Exception:
            self._boundary("下一条暂时无法加载，已保留列表")
            return
        if not item:
            if retry:
                self._failed(retry, 0)
            else:
                self._boundary()
            return
        if item.vid in self.rejected or item.vid == self.front.vid:
            self._load(job.step)
            return
        self._stage(item, job.step)

    def _retry(self, item, step, progressive=None):
        # Renew the exact clip, even if earlier rows were skipped. A new
        # serial also retires the stale native slot if the URL is unchanged.
        if progressive is None:
            progressive = (item.vid, True) in self.retries
        self.retrying = item
        self._watch(Lookup(item, step, self.list.retry, item, progressive))

    def _stage(self, item, step):
        if item.expired:
            if self.list.bili:
                self._retry(item, step)
            else:
                self._load(step)
            return
        self.serial += 1
        item.serial = self.serial
        if self.direction:
            self.target, self.warm = item, None
            self._issue("play", item, step)
        else:
            self.warm = item
            self._issue("warm", item, step)
        self._plan(item)
        if self.direction:
            self._anticipate(item,step)

    def move(self, step, requested=None):
        if self.target or self.direction == step:
            self.queued, self.queued_at = step, requested
            return
        if not self.direction and step < 0 and self.front.page == 1 and self.front.index == 0:
            if self.ahead and not self.pending and not self.warm:
                self._load(1)
            self.resolve()  # Keep any forward prefetch, even when already in flight.
            self.send("edge")
            return
        if self.pending and self.pending.step != step:
            # A slow speculative page/API query must not block a cached back swipe.
            self.pending.cancel()
            self.pending = self.retrying = None
            self.queued = 0
        self.direction, self.requested = step, requested
        if step == 1 and self.warm:
            if self.list.bili and self.warm.expired:
                stale, self.warm = self.warm, None
                self.send("wait")
                self._retry(stale, step)
                return
            self.target, self.warm = self.warm, None
            self._issue("play", self.target, step)
            self._anticipate(self.target,step)
        else:
            if step < 0 and self.list.bili and "\t" in self.front.url and not self.pending:
                cached=self.list.cached_previous(self.front,self.rejected)
                if cached:
                    self._stage(cached,step)
                    return
            self.send("wait")
            if not self.pending:
                self._load(step)

    def input(self, action):
        if action == "exit":
            self.exit = True
        elif action == "pause":
            if self.played and not self.ended:
                self.send("toggle")
        elif action in ("prev", "next"):
            self.move(1 if action == "next" else -1, time.monotonic())
        elif (self.played and not self.ended and not self.target and not self.direction
              and re.fullmatch(r"progress|drop|cancel_seek|skip -?10|(?:seek|scrub) (?:[0-9]{1,3}|1000)|drag -?(?:[0-9]{1,3}|1000)", action)):
            self.send(action)

    def _failed(self, item, code):
        if self.list.cinema:
            self._boundary("下一集暂不可播放")
            return
        step = self.direction or 1
        # Transient HTTP/open errors get one retry at the original quality.
        # Codec errors skip that retry; DASH retains its single-stream fallback.
        refresh = code in (-2, -17, -19) and (item.vid, False) not in self.retries
        mux = "\t" in item.url and (item.vid, True) not in self.retries
        if refresh or mux:
            self.retries.add((item.vid, not refresh))
            self._retry(item, step, not refresh)
            return
        self.rejected.add(item.vid)
        if len(self.rejected) < 3:
            self._load(step, item)
        else:
            self._boundary("未找到可播放的下一条")

    def _timing(self, item):
        # playing follows first presentation, including the slide. Times are
        # local monotonic intervals only; never log the title, URL, or user ID.
        now = time.monotonic()
        start = self.requested if self.requested is not None else self.dispatch
        origin = "touch" if self.requested is not None else "auto" if self.played else "start"
        wait = max(0, item.ready - self.dispatch) if item.ready else 0
        print(f"feed switch {item.serial} origin={origin} dir={self.direction} stage={self.stage}"
              f" dispatch_ms={round((self.dispatch-start)*1000)} wait_ms={round(wait*1000)}"
              f" total_ms={round((now-start)*1000)}", flush=True)

    def event(self, line):
        if line.startswith("stream "):
            data = re.fullmatch(r"stream (\d+) (\d{1,4}) (\d{1,4}) (\d{1,4}\.\d{3}) (dash|mux)", line)
            if data and self.target and int(data[1]) == self.target.serial:
                fps = float(data[4])
                rate = f" · {fps:g} fps" if 0 < fps < 240 else ""
                self.quality = f"{data[2]} × {data[3]}{rate}"
                print(line, flush=True)
            return
        if PLAYER_STATS.fullmatch(line):
            print(line, flush=True)
            return
        words = line.split()
        if len(words)<2 or not re.fullmatch(r"\d{1,10}", words[1]):
            return
        event, serial = words[0], int(words[1])
        if event == "ready":
            item = self.target or self.warm
            if item and item.serial == serial and not item.ready:
                item.ready = time.monotonic()
            return
        if event == "playing" and self.target and self.target.serial == serial:
            self._timing(self.target)
            self.front, self.target = self.target, None
            self.direction = 0
            self.requested = None
            self.played, self.ended = True, False
            self.rejected.clear()
            self.retries.clear()
            if self.queued:
                step, self.queued = self.queued, 0
                self.move(step, self.queued_at)
                self.queued_at = None
            elif not self.list.cinema:
                self._load(1)
        elif event == "ended" and serial == self.front.serial:
            self.ended = True
            if not self.target and not self.direction:
                self.move(1)
        elif event == "fail":
            failed = self.target or self.warm
            if not failed or failed.serial != serial:
                return
            code = int(words[2]) if len(words) == 3 and re.fullmatch(r"-?\d{1,4}", words[2]) else 0
            print("Video preparation failed", code, flush=True)
            self.target = self.warm = None
            if not self.played:
                self.exit = True
                self.error = "视频暂时无法播放，已保留列表"
                return
            if self.pending and self.direction == -1:
                return  # The warm slot failed after an explicit reverse swipe.
            self._failed(failed, code)

    def close(self):
        for job in (self.pending, self.ahead, self.side):
            if job:
                job.cancel()

    def run(self, proc, inputs):
        wake, self.notify = socket.socketpair()
        with wake, self.notify:
            self.notify.setblocking(False)
            try:
                # Overlap first-frame network setup with resolving item N+1.
                self._plan(self.target)
                self._anticipate(self.target,0)
                self._pump(proc, inputs, wake)
            finally:
                self.close()

    def _pump(self, proc, inputs, wake):
        output = proc.stdout.fileno()
        partial = b""
        while not self.exit:
            self.resolve()
            if self.exit:
                break
            timeout = 0 if self.pending and self.pending.future.done() else .25
            fds = inputs.fds()
            if not fds:
                break  # Return to the list without retrying an unattended session.
            ready, _, _ = select.select([*fds, output, wake], [], [], timeout)
            if wake in ready:
                wake.recv(128)
            for fd in fds:
                if fd in ready:
                    for action in inputs.actions(fd):
                        self.input(action)
                        if self.exit:
                            return
            if output in ready and not self.exit:
                data = os.read(output, 4096)
                if not data:
                    self.error = "播放中断，请检查网络和声音输出"
                    break
                *lines, partial = (partial+data).split(b"\n")
                for line in lines:
                    before = self.front.serial
                    self.event(line.decode("ascii", "replace"))
                    if self.front.serial != before:
                        inputs.cancel_gestures()


def play(info, command, options, inputs):
    playlist = Playlist(info)
    if not playlist.first.url:
        raise ValueError("Invalid stream")
    if not inputs.fds():
        return playlist.resume(playlist.first, "未找到可用的触控屏或键鼠，请连接后重试"), True
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, bufsize=0, **options) as proc:
        def send(line):
            remaining = memoryview((line+"\n").encode("ascii"))
            if line.startswith("peek "):
                # On Linux, one nonblocking pipe write <= PIPE_BUF is atomic:
                # deliver the whole hint or discard it on backpressure.
                fd = proc.stdin.fileno()
                os.set_blocking(fd, False)
                try:
                    os.write(fd, remaining)
                except BlockingIOError:
                    pass
                finally:
                    os.set_blocking(fd, True)
                return
            while remaining:
                n = proc.stdin.write(remaining)
                if not n:
                    raise BrokenPipeError
                remaining = remaining[n:]
        s = Session(playlist, send)
        try:
            s.start()
            s.run(proc, inputs)
        except (OSError, ValueError):
            s.error = "播放已中断，请重试"
        finally:
            try:
                send("quit")
            except OSError:
                pass
            try:
                data, _ = proc.communicate(timeout=1.2)
                for line in data.decode("ascii", "ignore").splitlines():
                    if PLAYER_STATS.fullmatch(line):
                        print(line, flush=True)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    state = playlist.resume(s.front, s.error)
    if s.played and s.quality and not playlist.dy:
        state["quality"] = s.quality
    return state, s.played or not s.error

