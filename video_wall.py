"""Single-slot, silent video wallpaper decoder. No Slint or UI objects here."""
import os
from pathlib import PurePosixPath
import socket
import stat
import struct
import subprocess
import threading
import time


ANIME = PurePosixPath("/opt/slint_os/assets/anna.mp4")
INBOX = PurePosixPath("/home/mac/Downloads/Inbox")
SHAPE = (720, 960, 3)
FRAME_BYTES = 720 * 960 * 3
INTERVAL = 1 / 12
_BACKDROP = struct.pack("=12i", 18, *([0] * 11))


def _seal_frame(frame):
    """Worker only. The compositor receives pixels, never a path or decoder fd."""
    if not hasattr(os, "memfd_create"):
        return None
    fd = None
    try:
        import fcntl
        fd = os.memfd_create("wall-rgb", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
        if os.write(fd, frame) != FRAME_BYTES:
            raise OSError("incomplete wallpaper texture")
        seals = fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_WRITE | fcntl.F_SEAL_SEAL
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, seals)
        return fd
    except (ImportError, AttributeError, OSError):
        if fd is not None:
            os.close(fd)
        return None  # The ordinary software wallpaper remains usable.


def _backdrop(channel, fd=None):
    # An empty ancillary list explicitly restores the static background.
    try:
        rights = [] if fd is None else [(socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack("=i", fd))]
        return channel.sendmsg([_BACKDROP], rights, socket.MSG_DONTWAIT) == len(_BACKDROP)
    except (AttributeError, OSError):
        return False  # Never wait on the display process or retry a stale frame.


def _path(source):
    if source == "anime":
        return ANIME
    path = PurePosixPath(source)
    if path.parent != INBOX or path.suffix.lower() not in (".mp4", ".mov", ".m4v"):
        raise ValueError("请选择收件箱里的 MP4、MOV 或 M4V 视频")
    return path


def _open_file(path):
    # Walk from / with openat. Neither the inbox nor a parent directory can
    # be replaced by a symlink between a path check and the actual open.
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    directory = os.open("/", flags | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(path.name, flags | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or not info.st_size
                or (path != ANIME and info.st_nlink != 1)):
            raise ValueError("视频文件无效")
        return fd
    except Exception:
        os.close(fd)
        raise


def _command(fd, built_in):
    # The parent may os._exit() during a display handoff. The process death
    # signal also covers a paused decoder blocked on its full stdout pipe.
    cmd = ["/usr/bin/setpriv", "--pdeathsig", "KILL", "--no-new-privs",
           "/usr/bin/ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
           "-threads", "2", "-filter_threads", "1", "-max_pixels", "16777216",
           "-stream_loop", "-1", "-protocol_whitelist", "file", "-f", "mov",
           "-enable_drefs", "0", "-use_absolute_path", "0",
           "-i", f"/proc/self/fd/{fd}", "-map", "0:V:0", "-an", "-sn", "-dn"]
    if not built_in:
        # Crop first, so extreme aspect ratios never create a huge scaled image.
        cmd += ["-vf", "fps=12,crop='min(iw,ih*4/3)':'min(ih,iw*3/4)',"
                "scale=960:720:flags=fast_bilinear,setsar=1"]
    return cmd + ["-threads:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]


def _start(source):
    import pwd
    mac = pwd.getpwnam("mac")
    if not mac.pw_uid or not mac.pw_gid:
        raise PermissionError("Invalid desktop account")
    fd = _open_file(_path(source))
    try:
        return subprocess.Popen(
            _command(fd, source == "anime"), user=mac.pw_uid, group=mac.pw_gid,
            extra_groups=[], pass_fds=(fd,), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=65536,
            cwd="/", env={"LANG": "C", "PATH": "/usr/bin:/bin"})
    finally:
        os.close(fd)


def _read_frame(stream):
    view = memoryview(bytearray(FRAME_BYTES))
    offset = 0
    while offset < FRAME_BYTES:
        n = stream.readinto(view[offset:])
        if not n:
            raise EOFError
        offset += n
    return view.cast("B", shape=SHAPE)


def _kill(proc):
    if proc is not None:
        try:
            proc.kill()
        except OSError:
            pass


class VideoWall:
    def __init__(self):
        self.error = ""
        self._source = None
        self._active = self._closed = False
        self._generation = 0
        self._frame = self._proc = None
        self._compositor = None
        self._sent = False
        self._cv = threading.Condition()
        self._worker = threading.Thread(target=self._run, name="wallpaper", daemon=True)
        self._worker.start()

    def _reset_background(self):
        if self._sent:
            _backdrop(self._compositor)
            self._sent = False

    def set_compositor(self, channel):
        """Attach a borrowed, nonblocking compositor channel, or detach with None."""
        with self._cv:
            if self._closed or self._compositor is channel:
                return
            self._reset_background()
            self._compositor = channel
            self._cv.notify()

    def set_source(self, source):
        with self._cv:
            if self._closed or (self._source == source and not self.error):
                return
            self._reset_background()
            self._generation += 1
            self._source, self._frame, self.error = source, None, ""
            proc = self._proc
            self._cv.notify()
        _kill(proc)  # Interrupt a blocked read. Only the worker waits/reaps.

    def poll(self, active, quiet):
        if not self._cv.acquire(False):
            return None
        try:
            play = bool(active and quiet and not self._closed)
            changed = play != self._active
            self._active = play
            frame = None
            if play and self._frame is not None and self._frame[2] is self._compositor:
                frame, fd, channel = self._frame
                if fd is not None and _backdrop(channel, fd):
                    self._sent = True
                self._frame = None
            if frame is not None or changed:
                self._cv.notify()
            return frame
        finally:
            self._cv.release()

    def close(self):
        with self._cv:
            self._reset_background()
            self._compositor = None
            self._closed = True
            self._generation += 1
            self._frame = None
            proc = self._proc
            self._cv.notify()
        _kill(proc)

    def _offer(self, frame, generation):
        # The worker owns this descriptor, even during source changes or
        # shutdown. poll() borrows it only for its nonblocking sendmsg.
        while generation == self._generation:
            channel = self._compositor
            fd = _seal_frame(frame) if channel is not None else None
            try:
                with self._cv:
                    if generation != self._generation:
                        return
                    if channel is not self._compositor:
                        continue
                    self._frame = (frame, fd, channel)
                    self._cv.wait_for(lambda: self._frame is None or self._compositor is not channel)
                    if self._frame is None:
                        return
                    # The compositor changed before delivery. Prepare the
                    # same pending frame for its new owner without decoding.
                    self._frame = None
            finally:
                if fd is not None:
                    os.close(fd)

    def _run(self):
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self._closed or
                                  (self._active and self._source and not self.error))
                if self._closed:
                    return
                generation, source = self._generation, self._source
            proc = None
            try:
                proc = _start(source)
                due = 0
                while True:
                    with self._cv:
                        self._proc = proc
                        while generation == self._generation:
                            if not self._active:
                                self._cv.wait()
                                continue
                            delay = due - time.monotonic()
                            if delay <= 0:
                                break
                            self._cv.wait(delay)
                        if generation != self._generation:
                            break
                    due = time.monotonic() + INTERVAL
                    frame = _read_frame(proc.stdout)
                    self._offer(frame, generation)
                    del frame
            except Exception as exc:
                with self._cv:
                    if generation == self._generation:
                        self.error = (str(exc) if isinstance(exc, ValueError) else
                                      "视频解码失败，请检查文件或换一个 MP4 视频")
            finally:
                if proc is not None:
                    _kill(proc)
                    proc.stdout.close()
                    proc.wait()
                with self._cv:
                    self._proc = None
