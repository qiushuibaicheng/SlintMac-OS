"""Short-lived progressive reader for tracks accepted by music_library.

The only descriptor handed to a decoder during transfer is a read-only pipe.
A seek or a decoder that needs a seekable file can reopen the same bounded
anonymous file once the transfer completes. There is no second HTTP request.
"""
import contextlib
import os
import select
import threading
import time

import music_library as lib

_SLOTS = threading.BoundedSemaphore(2)


def _tag_offset(header):
    if not header.startswith(b"ID3"):
        return 0
    size = 0
    for digit in header[6:10]:
        size = (size << 7) | (digit & 127)
    return size + 10


def duration(ext, header, length):
    """Estimate seconds for the scrubber only. Decoder owns the media clock."""
    if len(header) < 44:
        return 0.
    if ext == "wav" and header[12:16] == b"fmt " and header[36:40] == b"data":
        rate = int.from_bytes(header[28:32], "little")
        size = int.from_bytes(header[40:44], "little")
        if rate and size + 44 == length:
            return size / rate
    elif ext == "flac" and header[4] & 127 == 0:
        data = int.from_bytes(header[18:26], "big")
        if data >> 44:
            return (data & ((1 << 36) - 1)) / (data >> 44)
    elif ext == "mp3":
        offset = _tag_offset(header)
        frame = header[offset:offset+160]
        if len(frame) >= 40 and frame[0] == 255 and frame[1] & 0xfe == 0xfa:
            # MPEG-1 Layer III. Prefer an explicit frame count to a CBR estimate.
            rate = (44100,48000,32000,0)[(frame[2] >> 2) & 3]
            for n in (21,36):
                if rate and frame[n:n+4] in (b"Xing", b"Info") and len(frame) >= n+12 and frame[n+7] & 1:
                    return int.from_bytes(frame[n+8:n+12], "big") * 1152 / rate
            kbps = (0,32,40,48,56,64,80,96,112,128,160,192,224,256,320,0)[frame[2] >> 4]
            if kbps and length:
                return (length - offset) / (125 * kbps)
    return 0.


def _ogg_clock(header):
    """Recognize a single Vorbis/Opus logical stream. No packet decoding."""
    if len(header) < 28 or not header.startswith(b"OggS\x00\x02"):
        return None
    packet = header[27 + header[26]:]
    if packet.startswith(b"OpusHead") and len(packet) >= 12:
        return header[14:18], 48000, int.from_bytes(packet[10:12], "little")
    if packet.startswith(b"\x01vorbis") and len(packet) >= 16:
        rate = int.from_bytes(packet[12:16], "little")
        if rate:
            return header[14:18], rate, 0


def _ogg_end(tail, clock):
    serial, rate, skip = clock
    index = tail.rfind(b"OggS\x00")
    if index >= 0 and tail[index+14:index+18] == serial and tail[index+5] & 4:
        value = (int.from_bytes(tail[index+6:index+14], "little") - skip) / rate
        if 0 < value < 86400:
            return value
    return 0.


class Transfer:
    def __init__(self, track, cancelled):
        self.ext = track.ext
        self.cancelled = cancelled
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.done = threading.Event()
        self.condition = threading.Condition()
        self.error = ""
        self.rejected = False
        self.length = self.size = self.seconds = 0
        self.track = track
        self.streaming = False
        self.pump = None
        self.clock = None
        self.threshold = 65536
        self.offset = 0

    def _cancelled(self):
        return self.stop.is_set() or self.cancelled()

    def __enter__(self):
        self.writer = os.memfd_create("personal-stream", os.MFD_CLOEXEC)
        self.fd = None
        try:
            self.fd = os.open(f"/proc/self/fd/{self.writer}", os.O_RDONLY)
            self.worker = threading.Thread(target=self._download, name="music-fetch", daemon=True)
            self.worker.start()
        except BaseException:
            if self.fd is not None:
                os.close(self.fd)
            os.close(self.writer)
            raise
        return self

    def __exit__(self, *_):
        self.stop.set()
        os.close(self.fd)
        with self.condition:
            self.condition.notify_all()
        if self.pump:
            self.pump.join(.15)
        # The HTTP cancellation monitor shuts down a stalled read in <=200ms.
        # The downloader owns a separate writer until it exits, even on cancellation.
        self.worker.join(.35)

    def begin_audio(self, length):
        if getattr(self.track,"mirror","") and (not length or length > 12 << 20):
            raise lib.LibraryError("公开曲目的大小异常")
        self.length = length

    def write(self, block):
        if os.write(self.writer, block) != len(block):
            raise OSError
        self.size += len(block)
        if self.size >= 12 and self.size-len(block) < 12:
            first = os.pread(self.writer, 12, 0)
            if not self.ext:
                self.ext = lib.detect_ext(first)
            if not self.ext or not lib._matches(self.ext, first):
                raise lib.LibraryError(lib._FORMAT)
            if self.ext == "mp3":
                self.offset = _tag_offset(first)
                self.threshold = self.offset + 32768
        remote = isinstance(self.track, lib.RemoteTrack)
        if (not self.ready.is_set() and (self.length and self.length > 256*1024 or remote)
                and self.size >= self.threshold):
            header = os.pread(self.writer, 512, self.offset)
            if self.ext in ("ogg", "opus"):
                self.clock = _ogg_clock(header)
            known = max(0, self.length - self.offset) if self.length else 0
            value = duration(self.ext, header, known)
            if self.clock or 0 < value < 86400:
                self.seconds = value
                self.ready.set()
            elif remote:
                # A network stream without a duration hint can start anyway;
                # the decoder reports its duration once it probes the stream.
                self.length = None
                self.ready.set()
            else:
                self.length = None  # unusual tags/container, keep the seekable path
        if self.ready.is_set():
            with self.condition:
                self.condition.notify()

    def _fetch(self, track, cancelled):
        deadline = time.monotonic() + 90
        if isinstance(track, lib.RemoteTrack):
            lib.fetch_remote(track.url, self, cancelled, deadline)
        else:
            p = lib._track_url(track, cancelled, deadline)
            try:
                lib._fetch(p, track._ip, self, True, cancelled, deadline)
            except (lib.LibraryError,OSError):
                if self.size or cancelled() or not getattr(track,"mirror",""):
                    raise
                # No redirects. Only the pinned revision in the bundled CC0 index
                # has a backup, never fall back across hosts for user sources.
                lib._fetch(lib.web_url(track.mirror),"",self,True,cancelled,deadline)
        if self.size < 12:
            raise lib.LibraryError(lib._FORMAT)
        if self.clock:
            tail = os.pread(self.writer, 65536, max(0,self.size-65536))
            self.seconds = _ogg_end(tail, self.clock)

    def _download(self):
        try:
            while not _SLOTS.acquire(timeout=.1):
                if self._cancelled():
                    return
            try:
                lib._safe(self._fetch, self.track, self._cancelled)
            finally:
                _SLOTS.release()
        except lib.LibraryError as exc:
            self.rejected = not self.size and isinstance(exc,lib.ReferenceRejected)
            self.error = str(exc)
        finally:
            os.close(self.writer)
            self.done.set()
            self.ready.set()
            with self.condition:
                self.condition.notify_all()

    def _feed(self, output, source):
        with output, source:
            try:
                # A stalled decoder may still hold the read end after cancel.
                # Keep write backpressure, but let this worker release its own
                # two descriptors without waiting for the decoder to exit.
                os.set_blocking(output.fileno(), False)
                writable = select.poll()
                writable.register(output, select.POLLOUT)
                while not self._cancelled():
                    with self.condition:
                        self.condition.wait_for(lambda: self.done.is_set() or self.stop.is_set()
                                                or source.tell() < self.size)
                    if self.error or self._cancelled():
                        break
                    chunk = source.read(65536)
                    if not chunk:
                        break
                    view = memoryview(chunk)
                    while view and not self._cancelled():
                        written = output.write(view)
                        if written is None:
                            writable.poll(75)
                        else:
                            view = view[written:]
            except (BrokenPipeError, OSError):
                pass  # decoder pressed Stop, switched outputs or requested a seek

    def reader(self):
        return open(f"/proc/self/fd/{self.fd}", "rb", buffering=0)

    @contextlib.contextmanager
    def media(self, require_file=False):
        event = self.done if require_file else self.ready
        while not event.wait(.05):
            if self._cancelled():
                raise InterruptedError
        if self._cancelled():
            raise InterruptedError
        if self.error:
            if self.rejected:
                raise lib.ReferenceRejected(self.error)
            raise lib.LibraryError(self.error)
        self.streaming = not self.done.is_set()
        if not self.streaming:
            with self.reader() as f:
                yield f.fileno()
            return
        with contextlib.ExitStack() as stack:
            source = stack.enter_context(self.reader())
            read, write = os.pipe()
            with os.fdopen(read, "rb", buffering=0):
                output = stack.enter_context(os.fdopen(write, "wb", buffering=0))
                self.pump = threading.Thread(target=self._feed, args=(output,source),
                                             name="music-pipe",daemon=True)
                self.pump.start()
                stack.pop_all()  # feeder owns both files until EOF or decoder exit
                yield read

