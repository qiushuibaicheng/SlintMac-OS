"""Inbox and user-connected library player. The UI reads frozen snapshots.

All directory, ALSA and IPC operations run on one lazy worker. Only the player
child decodes media. The queue contains library indexes, never paths or URLs.
"""
import contextlib
from dataclasses import dataclass, replace
import heapq
import json
import math
import os
import random
import select
import socket
import stat
import subprocess
import threading
import time
from typing import TYPE_CHECKING, Optional
import unicodedata

import inbox
import bt_audio

if TYPE_CHECKING:
    from music_art import Art

LIMIT = 1000
_FORMATS = dict(mp3="mp3", m4a="mov", aac="aac", wav="wav", flac="flac", ogg="ogg", opus="ogg")
_ACTIVE = ("loading", "playing", "paused")
_MODES = ("order", "repeat", "one", "shuffle")
_METER = ("@meter:lavfi=[astats=metadata=1:reset=1:"
          "measure_perchannel=none:measure_overall=Peak_level]")
_PEAK = "lavfi.astats.Overall.Peak_level"


@dataclass(frozen=True)
class Snapshot:
    tracks: tuple = ()
    index: int = -1
    state: str = "stopped"
    position: float = 0.
    duration: float = 0.
    scanning: bool = False
    error: str = ""
    remote: bool = False
    level: float = 0.
    art: Optional["Art"] = None
    directory: object = None
    order: Optional[tuple] = None
    mode: str = "order"
    next_index: int = -1  # automatic successor in tracks, not a visible row


def _peak(data):
    """Convert the latest decoded frame's peak dBFS to a compressed display level."""
    if not isinstance(data, dict) or isinstance(data.get(_PEAK), bool):
        return 0.
    try:
        db = float(data.get(_PEAK))
    except (TypeError, ValueError, OverflowError):
        return 0.
    if not math.isfinite(db) or db <= -60:
        return 0.
    return round(10 ** (min(0., db) / 30.), 4)


@dataclass(frozen=True)
class _Track:
    name: str
    identity: tuple

    @property
    def title(self):
        return self.name.rpartition(".")[0].strip()


class _MusicError(Exception):
    """Only short, user-facing messages may cross the worker boundary."""


class _RejectedReference(_MusicError):
    """Only raised for a rejected URL, never a decoder or output failure."""


def _library_call(operation, value, cancelled):
    import music_library
    try:
        method = music_library.load if operation == "load" else music_library.open_track
        return method(value, cancelled=cancelled)
    except music_library.LibraryError as exc:
        raise _MusicError(str(exc)) from None


def _extension(name):
    title, _, ext = name.rpartition(".")
    if (not title.strip() or ext.lower() not in _FORMATS or name.startswith(".")
            or ".." in name or name.strip() != name
            or any(c in "/\\:" or unicodedata.category(c).startswith("C") for c in name)
            or len(name.encode("utf-8")) > 240):
        raise ValueError
    return ext.lower()


def _identity(info, uid):
    if (not uid or info.st_uid != uid or not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1 or info.st_mode & 0o022
            or not info.st_mode & stat.S_IRUSR or not 0 < info.st_size <= inbox.MAX_BYTES):
        raise PermissionError
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size


@contextlib.contextmanager
def _folder():
    import pwd
    uid = pwd.getpwnam("mac").pw_uid
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in inbox.DEST.strip("/").split("/"):
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if not uid or info.st_uid not in (0, uid) or info.st_mode & 0o022:
                raise PermissionError
        if info.st_uid != uid:
            raise PermissionError
        yield fd, uid
    finally:
        os.close(fd)


def _candidates(entries, uid):
    for entry in entries:
        try:
            _extension(entry.name)
            info = entry.stat(follow_symlinks=False)
            identity = _identity(info, uid)
        except (ValueError, OSError):
            continue
        yield info.st_mtime_ns, entry.name, _Track(entry.name, identity)


def _scan():
    try:
        with _folder() as (folder, uid), os.scandir(folder) as entries:
            return tuple(t for _, _, t in heapq.nlargest(LIMIT, _candidates(entries, uid)))
    except FileNotFoundError:
        return ()  # The unprivileged receiver creates Inbox on first upload.


@contextlib.contextmanager
def _pinned(folder, uid, name, limit, expected=None):
    """Open one fixed, regular file inside Inbox, without following replacements."""
    if not name or "/" in name or "\\" in name or name.startswith(".") or "\0" in name:
        raise ValueError
    pin = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=folder)
    try:
        ident = _identity(os.fstat(pin), uid)
        if ident[-1] > limit or (expected is not None and ident != expected):
            raise PermissionError
        fd = os.open(f"/proc/self/fd/{pin}", os.O_RDONLY)
    finally:
        os.close(pin)
    try:
        if _identity(os.fstat(fd), uid) != ident:
            raise PermissionError
        yield fd
    finally:
        os.close(fd)


@contextlib.contextmanager
def _media(track, cancelled=lambda: False):
    if not isinstance(track, _Track):
        import fcntl
        ext = track.ext.lower()
        if ext not in _FORMATS:
            from music_library import RemoteTrack
            if not isinstance(track, RemoteTrack):
                raise ValueError
            ext = ""
        with _library_call("open", track, cancelled) as stream:
            fd = stream.fileno()
            info = os.fstat(fd)
            if (fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY
                    or not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= inbox.MAX_BYTES):
                raise ValueError
            if not ext:
                import music_library
                ext = music_library.detect_ext(os.pread(fd, 16, 0))
            if ext not in _FORMATS or not inbox._matches(ext, os.pread(fd, 12, 0)):
                raise ValueError
            stream.seek(0)
            yield fd, _FORMATS[ext]
        return
    ext = _extension(track.name)
    with _folder() as (folder, uid), _pinned(folder, uid, track.name, inbox.MAX_BYTES, track.identity) as fd:
        if not inbox._matches(ext, os.pread(fd, 12, 0)):
            raise ValueError
        yield fd, _FORMATS[ext]


def _command(fd, ipc, fmt, volume, start):
    # No network namespace fallback. Forcing a specific audio container also
    # keeps a disguised playlist out of both mpv's and FFmpeg's playlist parsers.
    return [
        "/usr/bin/unshare", "--net", "--",
        "/usr/bin/setpriv", "--reuid=mac", "--regid=mac", "--groups=audio",
        "--no-new-privs", "--bounding-set=-all", "--pdeathsig", "KILL",
        "/usr/bin/prlimit", "--as=1073741824", "--core=0", "--nofile=128", "--",
        "/usr/bin/mpv", "--no-video", "--no-config", "--load-scripts=no", "--ytdl=no",
        "--audio-display=no", "--autoload-files=no", "--access-references=no",
        "--load-unsafe-playlists=no", "--sub-auto=no", "--audio-file-auto=no",
        "--demuxer=lavf", f"--demuxer-lavf-format={fmt}",
        "--demuxer-lavf-o=protocol_whitelist=none", "--cache=no", "--demuxer-max-bytes=4M",
        "--ao=alsa", "--audio-device=alsa/default", "--audio-fallback-to-null=no",
        "--no-terminal", "--input-terminal=no", "--pause=yes", f"--volume={volume}",
        f"--start={start:.3f}", f"--input-ipc-client=fd://{ipc}", "--", f"fd://{fd}",
    ]


@contextlib.contextmanager
def _progressive(transfer, start=0.):
    import music_library
    try:
        with transfer.media(require_file=transfer.streaming or start > 0.) as fd:
            yield fd, _FORMATS[transfer.ext]
    except music_library.ReferenceRejected as exc:
        raise _RejectedReference(str(exc)) from None
    except music_library.LibraryError as exc:
        raise _MusicError(str(exc)) from None


def _reap(channel, proc):
    with contextlib.suppress(OSError):
        channel.close()  # mpv exits when the private IPC client disconnects.
    try:
        proc.wait(timeout=.25)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        proc.wait(timeout=.5)


def _release_art(session):
    if session.art_fd is not None:
        fd, session.art_fd = session.art_fd, None
        with contextlib.suppress(OSError):
            os.close(fd)


@contextlib.contextmanager
def _player(track, volume, start, cancelled=lambda: False):
    import launcher
    channel, peer = socket.socketpair()
    with channel, peer, contextlib.ExitStack() as resources:
        progressive = False
        if not isinstance(track, _Track):
            from music_stream import Transfer
            progressive = isinstance(track, Transfer)
        with (_progressive(track, start) if progressive else _media(track, cancelled)) as (fd, fmt):
            if cancelled():
                raise InterruptedError
            options = resources.enter_context(launcher.video_audio())
            config = options["env"].get("ALSA_CONFIG_PATH")
            if config:
                with open(config, encoding="ascii") as stream:
                    if 'slave.pcm "null"' in stream.read(4096):
                        raise _MusicError("蓝牙耳机未就绪，请重新连接或切换到扬声器")
            if cancelled():
                raise InterruptedError
            channel.settimeout(.12)
            command = _command(fd, peer.fileno(), fmt, volume, start)
            command[-2:-2] = bt_audio.mpv_audio_format(options)
            if progressive and track.streaming:
                # A validated, forced audio container does not need lavf's
                # default multi-second stream analysis before the first frame.
                command[-2:-2] = ["--demuxer-lavf-analyzeduration=0.25",
                                  "--demuxer-lavf-probesize=65536"]
            proc = subprocess.Popen(
                command,
                cwd="/", pass_fds=(fd, peer.fileno()), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)
            # A reader can fail on exit before the first yield. Own the child
            # immediately, while its audio-output context is still available.
            resources.callback(_reap, channel, proc)
            session = _Session(channel, proc, volume, start)
            resources.callback(_release_art, session)
            # Only pin the inode here. music_art reopens it independently, so
            # its reads cannot move the offset shared with the running decoder.
            if progressive and track.streaming:
                session.stream = track
                session.duration = track.seconds
            else:
                with contextlib.suppress(OSError):
                    session.art_fd = os.dup(fd)
            if not isinstance(track, _Track):
                art_ext = getattr(track, "ext", "") or {"mov": "m4a"}.get(fmt, fmt)
                session.ext = getattr(session, "ext", None) or art_ext
        peer.close()
        yield session


class _Session:
    """Bounded JSON IPC. Never relay metadata, file names or decoder diagnostics."""
    def __init__(self, channel, proc, volume, start):
        self.channel, self.proc = channel, proc
        self.volume, self.paused = volume, True
        self.position, self.duration = start, 0.
        self.art_fd = None
        self.stream = None
        self.pinned = self.sampled = False
        self.level = self.meter_at = self.level_until = 0.
        self.attempted = self.meter = False
        self.ready = False
        self.want_meter = True
        self.sync_lines = False
        self.missing = 0
        self.loaded = self.eof = False
        self.buffer = b""
        self.query_at = 0.
        self.deadline = time.monotonic() + 10

    def _send(self, *args, request=0):
        data = json.dumps(dict(command=args, request_id=request)).encode() + b"\n"
        self.channel.sendall(data)

    def _event(self, msg):
        event = msg.get("event")
        if event == "end-file":
            if msg.get("reason") != "eof":
                raise OSError
            self.eof = True
        elif event == "file-loaded":
            self.loaded = True
        elif event == "playback-restart":
            self.ready = True
            self._enable_meter()
        elif msg.get("request_id") == 3:
            self.meter = msg.get("error") == "success"
        elif msg.get("request_id") == 4 and self.want_meter and self.meter and not self.paused:
            data = msg.get("data")
            if msg.get("error") == "success" and isinstance(data, dict) and _PEAK in data:
                self.level = _peak(data)
                self.level_until = time.monotonic() + .25
                self.missing = 0
            else:
                self.level = 0.
                self.missing += 1
                if self.missing >= 20:
                    self.meter = False
        elif msg.get("error") == "success":
            value = msg.get("data")
            if type(value) in (int, float) and math.isfinite(value) and value >= 0:
                if msg.get("request_id") == 1:
                    self.position = float(value)
                    self.loaded = True
                elif msg.get("request_id") == 2:
                    self.duration = float(value)

    def _enable_meter(self):
        # Start the optional observer only after the audio chain is ready.
        # A track played entirely in the background never loads the filter.
        # Avoid reconfiguring the audio chain on every hide/show of the UI.
        if self.want_meter and self.ready and not self.attempted:
            self.attempted = True
            self._send("af", "add", _METER, request=3)

    def step(self, paused, volume, seek):
        if self.stream:
            if self.stream.error:
                raise _MusicError(self.stream.error)
            if not self.pinned and self.stream.done.is_set():
                if not self.duration:
                    self.duration = self.stream.seconds
                with self.stream.reader() as reader:
                    self.art_fd = os.dup(reader.fileno())
                self.pinned = True
        for _ in range(4):
            if not select.select([self.channel], [], [], 0)[0]:
                break
            chunk = self.channel.recv(16384)
            if not chunk:
                raise ConnectionError
            self.buffer += chunk
            if len(self.buffer) > 65536:
                raise ValueError
            while b"\n" in self.buffer:
                line, self.buffer = self.buffer.split(b"\n", 1)
                self._event(json.loads(line))
                if self.eof:
                    return
        now = time.monotonic()
        if self.proc.poll() is not None or (not self.loaded and now > self.deadline):
            raise OSError
        if volume != self.volume:
            self._send("set_property", "volume", volume)
            self.volume = volume
        if seek is not None:
            self._send("seek", seek, "absolute+exact")
            self.query_at = 0
            self.level = 0.
        if self.loaded and self.paused != paused:
            self._send("set_property", "pause", paused)
            self.paused = paused
            self.query_at = 0
        if not self.want_meter or paused or now >= self.level_until:
            self.level = 0.
        if self.want_meter and not self.paused:
            self._enable_meter()
        if self.want_meter and self.meter and not self.paused and now >= self.meter_at:
            self._send("get_property", "af-metadata/meter", request=4)
            self.meter_at = now + .05
        if now >= self.query_at:
            self._send("get_property", "time-pos", request=1)
            if not self.duration:
                self._send("get_property", "duration", request=2)
            # Reuse existing meter wakeups for tighter LRC sync. Leave the
            # low-rate background and pause paths alone.
            self.query_at = now + (.75 if self.loaded and paused else
                                   .08 if self.want_meter and self.sync_lines else .25)


class MusicPlayer:
    def __init__(self, volume=80, muted=False):
        self._cv = threading.Condition()
        self._state = Snapshot()
        self._tracks = self._order = ()
        self._base_order = None
        self._priority = []
        self._reindex = False
        self._shuffle = []
        self._cursor = 0
        self._worker = None
        self._warm = None
        self._serial = 0
        self._request = None
        self._seek = None
        self._decoding = False
        self._extracting = False
        self._records = self._upcoming = self._confirmed = None
        self._art_preview = None  # (serial, has embedded cover), never holds an image
        self._closed = self._paused = False
        self._meter_requested = False
        self.set_volume(volume, muted)

    def snapshot(self):
        with self._cv:
            return self._state

    def _publish(self, **fields):
        if "next_index" in fields:
            if self._shuffle:
                n = len(self._order)
                start = self._cursor // n * n
                visible = tuple(self._shuffle[start:start+n])
                fields["order"] = self._state.order if visible == self._state.order else visible
            else:
                fields["order"] = self._base_order
        state = replace(self._state, **fields)
        if state != self._state:
            self._state = state
        self._cv.notify()

    def refresh(self):
        """Return to Inbox. A local refresh keeps an unchanged recording playing."""
        with self._cv:
            if self._closed:
                return
            if self._state.remote or (self._request and self._request[1] is not None):
                self.stop()
            if not self._state.scanning:
                self._request_scan(None)

    def connect(self, url):
        """Replace the library for this session only. Never starts playback."""
        with self._cv:
            if not self._closed:
                self.stop()
                self._request_scan(url if isinstance(url, str) else "")

    def play_results(self, tracks, index):
        """Commit a frozen search queue only on tap. Never interrupt playback for typing."""
        if type(index) is not int or not 0 <= index < len(tracks) <= LIMIT:
            return
        with self._cv:
            if not self._closed:
                self.stop()
                self._request_scan((tuple(tracks),index))

    def play_next(self, track):
        """Promote a vetted result without changing decoder, seek, pause or volume."""
        if not isinstance(track, _Track):
            from music_library import Track
            if not isinstance(track, Track):
                from music_online import Deferred
                if not isinstance(track, Deferred):
                    from lx_dispatch import Choice
                    if not isinstance(track,Choice):
                        return False
                    # Favorites and a fresh search can have different quality
                    # hints. Match the recording without comparing the hints.
                    for queued in self._tracks:
                        record = getattr(queued, "record", queued)
                        if (getattr(record,"platform",None)==track.record.platform and
                                str(getattr(record,"song_id",None))==str(track.record.song_id) and
                                getattr(queued,"item",None)==track.item):
                            track = queued
                            break
        with self._cv:
            s = self._state
            if (self._closed or self._request or s.state not in ("playing", "paused")
                    or s.index not in self._order or self._tracks[s.index] == track):
                return False
            try:
                i = self._tracks.index(track)
            except ValueError:
                i = len(self._tracks)
                if i >= LIMIT:
                    return False

            def promote(order):
                pending = [j for j in order if j != i]
                pending.insert(pending.index(s.index) + 1, i)
                return pending

            fields = {}
            if i == len(self._tracks):
                # Indexes for the decoder and artwork worker stay stable. Invalidate
                # the old directory immediately, then coalesce indexing on the worker.
                self._tracks += (track,)
                fields.update(tracks=s.tracks + (track.title,), directory=None, remote=True)
                self._reindex = True
            if s.mode == "shuffle":
                # Keep the visible round instead of shuffling the whole queue again.
                self._shuffle = promote(s.order or self._order)
                self._cursor = self._shuffle.index(s.index)
            self._base_order = self._order = tuple(promote(self._order))
            if s.mode == "one":
                # Play each explicit request once, then loop the last selection.
                self._priority = [i] + [j for j in self._priority if j != i]
            self._publish(next_index=i, **fields)
            return True

    def _index_queue(self):
        """Refresh search and artwork indexes, never publishing over a newer queue."""
        from music_catalog import Directory
        with self._cv:
            names = self._state.tracks
            self._reindex = False
        try:
            directory = Directory(names)
        except (OSError, ValueError, TypeError):
            return
        with self._cv:
            if self._state.tracks is names and self._state.directory is None:
                self._publish(directory=directory)

    def _request_scan(self, url):
        self._request = (object(), url)
        self._publish(scanning=True, error="")
        if self._worker is None:
            self._worker = threading.Thread(target=self._run, name="music", daemon=True)
            self._worker.start()

    def set_order(self, indices=None):
        """Use a subset/permutation of current indexes until the track list changes."""
        with self._cv:
            order = tuple(range(len(self._tracks))) if indices is None else tuple(indices)
            if (any(type(i) is not int or not 0 <= i < len(self._tracks) for i in order)
                    or len(set(order)) != len(order)):
                raise ValueError("Invalid music order")
            changed = self._order != order
            if changed:
                self._priority.clear()
            self._order = order
            self._base_order = order if indices is not None else None
            self._publish(next_index=self._successor(self._state.index, reset=changed))

    def set_mode(self, mode):
        """Change the next transition without disturbing the live decoder."""
        if mode not in _MODES:
            raise ValueError("Invalid playback mode")
        with self._cv:
            if self._closed or mode == self._state.mode:
                return
            self._priority.clear()
            self._publish(mode=mode)
            self._publish(next_index=self._successor(self._state.index, reset=True))

    def _successor(self, index, reset=False):
        """Plan once at transitions. Reads and rendering never consume randomness."""
        if reset:
            self._shuffle.clear()
            self._cursor = 0
        order = self._order
        if index not in order:
            return -1
        mode = self._state.mode
        if mode == "one":
            return self._priority[0] if self._priority else index
        if mode != "shuffle":
            offset = order.index(index) + 1
            if offset == len(order):
                return order[0] if mode == "repeat" else -1
            return order[offset]
        if len(order) == 1:
            return index
        if not self._shuffle:
            pending = [i for i in order if i != index]
            random.shuffle(pending)
            self._shuffle = [index, *pending]
        if self._cursor + 1 == len(self._shuffle):
            # Retain the preceding round for Previous. Add an actual next
            # round before advertising the last track's successor to the UI.
            pending = list(order)
            random.shuffle(pending)
            if pending[0] == index:
                j = random.randrange(1, len(pending))
                pending[0], pending[j] = pending[j], pending[0]
            self._shuffle = self._shuffle[-len(order):] + pending
            self._cursor = len(order) - 1
        return self._shuffle[self._cursor + 1]

    def _start(self, index, position=0., paused=False, *, reset=True):
        if (self._closed or type(index) is not int or not 0 <= index < len(self._tracks)
                or self._request and (self._state.remote or self._request[1] is not None)):
            return
        self._serial += 1
        if self._priority and reset:
            if self._priority[0] == index:
                self._priority.pop(0)
            else:
                self._priority.clear()
        self._paused, self._seek = paused, None
        self._publish(index=index, state="loading", error="", position=position, duration=0.,
                      level=0., art=None, next_index=self._successor(index, reset))

    def play(self, index):
        with self._cv:
            if self._shuffle and type(index) is int and index in self._order:
                # Picking a later track promotes just that track. Keep both
                # the played history and the relative order of other choices.
                pos = self._cursor
                if index == self._shuffle[pos]:
                    self._start(index, reset=False)
                    return
                end = (pos // len(self._order) + 1) * len(self._order)
                if index in self._shuffle[pos+1:end]:
                    selected = self._shuffle.index(index, pos+1, end)
                    self._shuffle.insert(pos+1,self._shuffle.pop(selected))
                    # The old next round may now collide at the boundary.
                    del self._shuffle[end:]
                    self._cursor += 1
                    self._start(index, reset=False)
                    return
            self._start(index)

    def toggle(self):
        with self._cv:
            if self._state.state in _ACTIVE:
                self._paused = not self._paused
                self._cv.notify()
            elif self._order:
                index = self._state.index
                if index not in self._order:
                    index = random.choice(self._order) if self._state.mode == "shuffle" else self._order[0]
                self._start(index)

    def _advance(self, direction, automatic=False):
        with self._cv:
            order = self._order
            i = self._state.index
            if automatic and self._state.next_index < 0:
                self.stop()
                return
            if self._state.mode == "shuffle" and self._shuffle:
                if direction < 0 and self._cursor == 0:
                    return
                self._cursor += direction
                self._start(self._shuffle[self._cursor], reset=False)
                return
            if self._state.mode == "shuffle" and order and i not in order:
                self._start(random.choice(order))
                return
            offset = order.index(i) + direction if i in order else (0 if direction > 0 else -1)
            if automatic:
                self._start(self._state.next_index)
            elif order:
                self._start(order[offset % len(order)])

    def next(self):
        self._advance(1)

    def previous(self):
        self._advance(-1)

    def seek(self, seconds):
        with self._cv:
            if (self._state.state in ("playing", "paused") and self._state.duration > 0
                    and math.isfinite(seconds)):
                self._seek = max(0., min(float(seconds), self._state.duration))
                self._cv.notify()

    def linked_tracks(self, directory):
        with self._cv:
            if (directory is not None and self._state.directory is directory
                    and self._state.remote and not self._state.scanning):
                return self._tracks
            return ()

    def set_meter(self, visible):
        """The animated listening scene is the only consumer of audio peaks."""
        with self._cv:
            if self._meter_requested != visible:
                self._meter_requested = visible
                self._cv.notify()

    def set_volume(self, volume, muted=False):
        with self._cv:
            value = 0 if muted else max(0, min(100, int(volume)))
            if value != getattr(self, "_volume", None):
                self._volume = value
                self._cv.notify()

    def output_changed(self):
        """Reopen on the newly selected system output without reviving a stopped song."""
        with self._cv:
            if self._state.state in _ACTIVE:
                self._start(self._state.index, self._state.position, self._paused, reset=False)

    def stop(self):
        with self._cv:
            self._serial += 1
            self._confirmed = None
            if self._upcoming:
                self._upcoming.plan(None,None)
            if self._records:
                self._records.cancel(clear=self._closed)
            self._request = None
            self._priority.clear()
            self._shuffle.clear()
            self._cursor = 0
            self._publish(index=-1, state="stopped", position=0., duration=0., error="",
                          scanning=False, level=0., art=None, next_index=-1)

    def close(self, wait=False):
        with self._cv:
            decoding = self._decoding
            self._closed = True
            self.stop()
            self._reindex = False
            self._tracks = self._order = ()
            self._base_order = None
            self._publish(tracks=(), remote=False, directory=None, order=None, mode="order")
        if wait and self._worker is not None:
            # A stalled network read has no decoder to reap or output to
            # release. The daemon checks the cancellation token before spawn.
            self._worker.join(timeout=1.1 if decoding else .12)

    def _rescan(self, request):
        if request is None or self._request is not request:
            return
        remote = request[1] is not None
        message = ""
        results = request[1] if isinstance(request[1],tuple) else None
        try:
            confirmed = None
            if results:
                tracks = results[0]
                selected = results[1]
                if getattr(tracks[selected],"initial",None) is not None:
                    # Confirm exactly once. Never retain a temporary playback
                    # address on a long-lived queue entry.
                    chosen = tracks[selected]
                    clean = replace(chosen,initial=None)
                    tracks = tracks[:selected]+(clean,)+tracks[selected+1:]
                    confirmed = clean,chosen.initial
            elif remote:
                tracks = tuple(_library_call("load", request[1], lambda: self._request is not request))
                if not tracks or len(tracks) > LIMIT:
                    raise _MusicError("未找到可播放的曲目，请检查曲库链接")
            else:
                tracks = _scan()
            # Indexing, script-free offline metadata and disk reads stay off the UI lock.
            from music_catalog import Directory
            names = tuple(t.title for t in tracks)
            directory = Directory(names)
        except _MusicError as exc:
            message = str(exc) or "曲库连接失败"
        except (OSError, ValueError, KeyError, ImportError, TypeError):
            message = "曲库连接失败，请检查链接" if remote else "无法读取收件箱，请稍后刷新"
        with self._cv:
            if self._request is not request:
                return
            self._request = None
            if message:
                self._publish(scanning=False, error=message)
                return
            index = self._state.index
            if index >= 0:
                try:
                    index = tracks.index(self._tracks[index])
                except ValueError:
                    self.stop()
                    index = -1
            if tracks == self._tracks and self._state.directory is not None:
                names, directory = self._state.tracks, self._state.directory
            else:
                self._order = tuple(range(len(tracks)))
                self._base_order = None
                self._priority.clear()
            self._reindex = False
            self._tracks = tracks
            self._publish(tracks=names, scanning=False, index=index, remote=remote,
                          directory=directory,
                          next_index=self._successor(index, reset=directory is not self._state.directory))
            if results:
                self._order = tuple(range(len(tracks)))
                self._base_order = None
                self._start(results[1])
                self._confirmed = confirmed

    def _run(self):
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self._closed or self._state.scanning or self._reindex
                                  or self._state.state == "loading" or self._warm is not None)
                serial, state, volume = self._serial, self._state, self._volume
                request, closed = self._request, self._closed
                track = self._tracks[state.index] if state.state=="loading" and not closed else None
                if track is not None:
                    initial,self._confirmed = self._confirmed,None
            if self._warm and (self._warm.track is not track or self._warm.error):
                self._discard_warm()
            if closed:
                return
            if state.scanning:
                self._rescan(request)
                continue
            if self._reindex:
                self._index_queue()
                continue
            if track is None:
                continue
            try:
                def stale():
                    return self._serial!=serial
                prepared_from = None
                ready = initial[1] if initial and initial[0] is track else None
                initial = None
                if self._upcoming:
                    if ready is None:
                        ready = self._upcoming.take(track,stale)
                        if ready is not None:
                            prepared_from = track
                    self._upcoming.plan(None,None)
                if stale():
                    continue
                if hasattr(track,"resolve"):
                    from music_library import LibraryError
                    try:
                        if ready is not None:
                            import lx_personal
                            if lx_personal.active()!=track.item:
                                raise LibraryError("音源已切换，请重新选择歌曲")
                            track = ready
                        else:
                            track = track.resolve(stale)
                    except LibraryError as exc:
                        raise _MusicError(str(exc)) from None
                ready = None
                try:
                    self._play_track(track, serial, state.position, volume)
                except _RejectedReference:
                    # A short-lived signed URL might have expired. Ask the
                    # same enabled handler once. Never retry after any output.
                    if prepared_from is None or self._decoding or stale():
                        raise
                    try:
                        fresh = prepared_from.resolve(stale)
                    except LibraryError as exc:
                        raise _MusicError(str(exc)) from None
                    if stale() or fresh == track:
                        raise
                    track = fresh
                    self._play_track(track,serial,state.position,volume)
                finally:
                    prepared_from = None
                continue
            except _MusicError as exc:
                message = str(exc) or "曲目暂时无法播放"
            except (OSError, ValueError, KeyError, ImportError, subprocess.SubprocessError,
                    RuntimeError, OverflowError, AttributeError, TypeError):
                message = "无法播放，请检查音频文件和声音输出"
            finally:
                with self._cv:
                    self._decoding = False
                # The worker can sleep indefinitely before the next command.
                ready = fresh = prepared_from = None
                del track
            with self._cv:
                if serial == self._serial:
                    self._publish(state="error", error=message, level=0., art=None)

    def _play_track(self, track, serial, position, volume):
        def cancelled():
            return self._serial != serial
        with contextlib.ExitStack() as resources:
            if self._warm and self._warm.track is track:
                warm,self._warm = self._warm,None
                warm.cancelled = cancelled
                track = resources.push(warm)
            elif (not isinstance(track, _Track) and hasattr(os,"memfd_create")
                    and (track.ext in _FORMATS or getattr(track, "url", None))):
                from music_library import RemoteTrack, Track
                from music_stream import Transfer
                if isinstance(track, (Track, RemoteTrack)):
                    track = resources.enter_context(Transfer(track, cancelled))
            while not cancelled():
                with _player(track, volume, position, cancelled) as session:
                    if not isinstance(track, _Track) and track.ext:
                        session.ext = track.ext
                    with self._cv:
                        self._decoding = True
                    try:
                        position = self._drive(serial, session)
                    except (OSError, ValueError):
                        if not getattr(session,"stream",None) or session.loaded:
                            raise
                        # Decoder needs a seekable file. Reuse this exact transfer.
                        position = 0.
                    if position is None:
                        return
                    with self._cv:
                        if not cancelled():
                            self._publish(state="loading",position=position,level=0.)
                        volume = self._volume

    def _extract(self, serial, fd, ext, track, directory, preview=False, prior=None, labels=()):
        name = track.title
        art = None
        pending = None
        try:
            import music_art
            def cancelled():
                return serial != self._serial or self._state.state not in _ACTIVE
            if cancelled():
                return
            if preview:
                art = music_art.preview(fd, ext, cancelled)
                if not art.cover or not art.lyrics:
                    pending = (serial, bool(art.cover))
            elif prior:
                previous, embedded_cover = prior
                # A late tag can supersede a companion. Never decode the same
                # embedded image twice or look up unchanged names again.
                art = previous
                final = music_art.extract(fd, ext, cancelled, include_cover=not embedded_cover)
                art = music_art.merge(final, previous)
            else:
                art = music_art.extract(fd, ext, cancelled=cancelled)
            if cancelled():
                return
            art = music_art.describe(art, track)
            if not prior and (not art.cover or not art.lyrics):
                art = music_art.companions(art, track, labels, directory, cancelled)
            if (directory and not cancelled() and
                    (not prior or (art.title, art.artist) != (previous.title, previous.artist))):
                art = directory.supplement(art, name, cancelled)
            if not preview and not cancelled() and (not art.cover or not art.lyrics):
                # Publish existing metadata immediately. The optional LX helper
                # must never delay playback, embedded covers, or lyric display.
                with self._cv:
                    if not cancelled() and self._state.state in _ACTIVE:
                        previous = self._state.art
                        if self._records and previous and previous is not art:
                            art = music_art.merge(art,previous)
                        self._publish(art=art)
                import lx_personal
                art = lx_personal.supplement(art,track,cancelled)
            # Legacy entries without a recording ID can still use the exact
            # image from their earlier search. New rows have dedicated lanes.
            if (not prior and not art.cover and not cancelled() and getattr(track,"details",())
                    and not getattr(track,"song_id",None) and not hasattr(track,"record")):
                with self._cv:
                    if not cancelled() and art is not self._state.art:
                        self._publish(art=art)
                import music_search_art
                art = music_search_art.supplement(art,track,cancelled)
        except Exception:
            pass  # Optional metadata never interrupts playback.
        finally:
            with contextlib.suppress(OSError):
                os.close(fd)
            with self._cv:
                self._extracting = False
                if serial == self._serial and self._state.state in _ACTIVE and art is not None:
                    self._art_preview = pending
                    # An ID lookup may have completed while a late tag, image
                    # or personal library handler was being decoded. Preserve
                    # its other fields on the same recording, without ever
                    # replacing a newly found embedded image or timing.
                    previous = self._state.art
                    if self._records and previous and previous is not art:
                        art = music_art.merge(art,previous)
                    self._publish(art=art)
                else:
                    self._cv.notify()  # A newer track can use the extractor now.

    def _start_art(self, serial, session):
        # At most one extractor and one pending descriptor. Rapid changes of
        # track cannot queue a backlog of image decodes or stale covers.
        if self._extracting:
            return
        prior = None
        if self._state.art is not None:
            if session.art_fd is None:
                return
            if not self._art_preview or self._art_preview[0] != serial:
                _release_art(session)
                return
            prior = self._state.art, self._art_preview[1]
        preview = session.art_fd is None
        if preview:
            stream = getattr(session, "stream", None)
            if (not stream or not getattr(session, "ready", False) or getattr(session, "sampled", False)
                    or stream.done.is_set()):
                return
            # Audio has actually started. Duplicate the transfer's read-only
            # regular fd, never the pipe used by mpv. Pread preserves its offset.
            session.sampled = True
            try:
                fd = os.dup(stream.fd)
            except (OSError, AttributeError):
                return  # Completion will supply the normal, seekable descriptor.
        else:
            fd, session.art_fd = session.art_fd, None
        track = self._tracks[self._state.index]
        ext = (_extension(track.name) if isinstance(track,_Track) else
               getattr(session,"ext",None) or getattr(track,"ext",""))
        self._extracting = True
        try:
            threading.Thread(target=self._extract,
                             args=(serial, fd, ext, track, self._state.directory, preview, prior,
                                   self._state.tracks),
                             name="music-art", daemon=True).start()
        except (OSError, RuntimeError):
            self._extracting = False
            os.close(fd)

    def _discard_warm(self):
        # Never retry a close on a descriptor that might have been reused.
        warm, self._warm = self._warm, None
        with contextlib.suppress(OSError, RuntimeError):
            warm.__exit__(None, None, None)

    def _prepare_next(self,serial):
        # Runs only on the player worker and never holds the UI lock over I/O.
        if self._warm is not None:
            return
        with self._cv:
            i, successor = self._state.index,self._state.next_index
            if serial != self._serial or i < 0 or successor < 0 or successor == i:
                return
            current = self._tracks[i]
            if not getattr(current,"mirror",""):
                return
            track = self._tracks[successor]
        if getattr(track,"mirror",""):
            from music_stream import Transfer
            try:
                self._warm = Transfer(track,lambda:False).__enter__()
            except (OSError,RuntimeError):
                pass  # optional, the following track can still open normally

    def _prepare_reference(self, track, tail=False):
        # Only the existing, user-enabled resolver runs here. Opening media
        # and starting a decoder stay exclusively on the actual play path.
        if track is not None and hasattr(track,"resolve"):
            from lx_dispatch import Choice
            from music_online import Deferred
            search = isinstance(track,Choice)
            if search or (tail and isinstance(track,Deferred)):
                if not self._upcoming:
                    from music_upcoming import Upcoming
                    self._upcoming = Upcoming()
                if search:
                    # The script already limits a callback to 20 seconds.
                    # A skip promotes the in-flight call instead of racing it.
                    self._upcoming.plan(track,track.resolve,age=300.,wait=21.,renew=tail)
                else:
                    self._upcoming.plan(track,track.resolve)
                return
        if self._upcoming:
            self._upcoming.plan(None,None)

    def _drive(self, serial, session):
        attempted = None
        with self._cv:
            if self._serial!=serial:
                return
            entry = self._tracks[self._state.index]
        # Allow a single inserted search result to join a local playlist
        # without scanning the entire queue on each change of song.
        observed = None
        planned, in_tail = object(), False
        check_identity = True
        while True:
            with self._cv:
                if serial != self._serial:
                    return
                scan = self._request
                paused, volume = self._paused, self._volume
                session.want_meter = self._meter_requested
                session.sync_lines = bool(self._state.art and getattr(self._state.art,'lyrics',()))
                successor = self._state.next_index
                candidate = (self._tracks[successor] if successor >= 0 and
                             successor != self._state.index else None)
                seek = self._seek
                if not scan:
                    self._seek = None
            if check_identity or candidate is not observed:
                check_identity = False
                observed = candidate
                if not self._records and (hasattr(entry,"record") or getattr(entry,"song_id",None)
                                          or hasattr(candidate,"record")):
                    from music_record_data import RecordData
                    self._records = RecordData()
            if scan:
                self._rescan(scan)
                continue
            if self._reindex:
                self._index_queue()
            if seek is not None and getattr(session, "stream", None):
                return seek  # a pipe cannot seek, reopen its completed memfd
            session.step(paused, volume, seek)
            if self._warm and (self._warm.track is not candidate or self._warm.error):
                # Release failed partial transfers promptly, but don't retry on
                # every tick while this same track remains next in the queue.
                attempted = self._warm.track if self._warm.error else None
                self._discard_warm()
            if (candidate is not None and attempted is not candidate
                    and not paused and not session.eof and getattr(session,"position",0)>=3.):
                stream = getattr(session,"stream",None)
                if not stream or stream.done.is_set():
                    attempted = candidate
                    self._prepare_next(serial)
            with self._cv:
                if serial != self._serial:
                    return
                if session.eof:
                    if getattr(session,"stream",None) and session.stream.error:
                        raise _MusicError(session.stream.error)
                    if self._state.next_index == self._state.index:
                        if not session.loaded or not (session.position or session.duration):
                            raise _MusicError("曲目没有可播放的音频")
                        # Stay inside this transfer. Reopen its read-only file
                        # at zero and retain art, avoiding a new HTTP request.
                        return 0.
                    self._advance(1, automatic=True)
                    return
                if session.loaded:
                    self._publish(state="paused" if session.paused else "playing",
                                  position=session.position, duration=session.duration,
                                  level=0. if session.paused else session.level)
                    self._start_art(serial, session)
                    # Trust the existing shuffle/priority planner, not index+1.
                    # Wait for stable playback and recheck after seek/control I/O.
                    ahead = (candidate if not paused and session.position>=3 and
                             self._state.next_index==successor else None)
                    if self._records and self._state.art is not None:
                        local = self._state.art
                        full = self._records.tick(entry,local,ahead)
                        if full is not local:
                            self._publish(art=full)
                    # Reconsider a long-running selection just once near EOF.
                    # No per-frame timers, polling of URLs or extra shuffling.
                    # Preserve a matching in-memory reference on pause, but
                    # don't launch a new request or renewal until playback.
                    if paused and candidate is planned and self._state.next_index==successor:
                        ahead = planned
                    tail = in_tail if paused and ahead is planned else bool(ahead and session.duration and
                                0 < session.duration-session.position <= 20)
                    if ahead is not planned or tail != in_tail:
                        planned, in_tail = ahead,tail
                        self._prepare_reference(ahead,tail)
                if not session.loaded:
                    interval = .025
                elif paused:
                    interval = .25
                elif session.want_meter:
                    interval = .05 if session.meter else .08
                else:
                    # Back off steady-state polls, retaining fast EOF detection
                    # and immediate wakeups for pause, seek, stop and output changes.
                    remaining = session.duration - session.position
                    interval = .05 if session.duration and remaining <= .65 else .15
                if session.want_meter == self._meter_requested:
                    self._cv.wait(interval)
