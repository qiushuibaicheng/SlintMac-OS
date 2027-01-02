"""Browser-only video path. No display mode changes and no privileged codecs."""
from collections import deque
import os
from pathlib import Path
import socket
import struct
import subprocess
import time
from typing import Callable, NamedTuple

from browser_model import parse_stats
from browser_media import platform_profile

ROOT = Path(__file__).resolve().parent


class DecoderBackend(NamedTuple):
    plugin: str
    factories: dict
    start: Callable
    label: str


SOFTWARE = {
    "dav1d": ("av1", "gst-tv/libgstslintdav1d.so", "slintdav1ddec",
              {"SLINT_DAV1D_RGB": "1", "SLINT_DAV1D_720": "1"}),
}


def silent_output():
    """A muted or unavailable route must never open another speaker."""
    if os.getenv("SLINT_BROWSER_VOLUME") == "0":
        return True
    config = os.getenv("ALSA_CONFIG_PATH")
    if config:
        try:
            with open(config, "rb") as stream:
                return b'slave.pcm "null"' in stream.read(1024)
        except OSError:
            pass
    return False


class VideoEngine:
    """Expose an AU socket to WebKit, never the launcher's profile or devices."""
    def __init__(self, profile=None):
        self.profile = profile if profile is not None else platform_profile()
        self.guarded = frozenset()
        self.hardware_label = "硬解"
        self.process = None
        self.control = None
        self.pointer_available = False
        self.direct_available = False
        self.history = deque(maxlen=8)
        self.path = Path(os.environ["XDG_RUNTIME_DIR"]) / "codec"
        self.path.mkdir(mode=0o700)
        self.stats = self.path / "stats"
        self.stats.touch(mode=0o600)
        self.offset = 0
        # ShadowFB on this board. Avoid the unsupported GL texture import
        # path on Mali-450. MPP is independent of GTK compositing.
        if self.profile.software_compositor:
            os.environ["WEBKIT_DISABLE_DMABUF_RENDERER"] = "1"
            os.environ["WEBKIT_GST_DISABLE_GL_SINK"] = "1"
        cache = Path(os.environ["XDG_CACHE_HOME"]) / "gstreamer-1.0"
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.environ["GST_REGISTRY"] = str(cache / "registry.bin")
        mode = os.getenv("SLINT_BROWSER_DISPLAY")
        # ALSA's null PCM has no playback clock. A clocked fakeaudiosink
        # keeps autoaudiosink from spinning during preroll on muted TVs.
        muted = mode in self.profile.tv_modes and silent_output()
        os.environ["GST_AUDIO_SINK"] = "fakeaudiosink" if muted else "alsasink"
        ranks = ["fakeaudiosink:1024", "alsasink:0"] if muted else []
        if ranks:
            os.environ["GST_PLUGIN_FEATURE_RANK"] = ",".join(ranks)
        os.environ["SLINT_BROWSER_STATS"] = str(self.stats)
        backend = DECODERS.get(self.profile.decoder)
        if backend is None:
            return
        plugin = ROOT / backend.plugin
        active = self.profile.hardware.intersection(backend.factories)
        if not active or not plugin.is_file():
            return
        try:
            if not backend.start(self, mode):
                return
        except OSError:
            self.close()
            return
        self.hardware_label = backend.label
        self.guarded = self.profile.guard(mode, active)
        # A plugin can register several factories with nonzero default rank.
        # Explicitly disable any that this board cannot use.
        paths = [str(plugin.parent)]
        ranks.extend(f"{name}:{520 if codec in active else 0}"
                     for codec, name in backend.factories.items())
        extra = SOFTWARE.get(self.profile.fallback)
        if extra:
            codec, library, name, downscale = extra
            if codec in self.guarded and (ROOT / library).is_file():
                paths.append(str((ROOT / library).parent))
                ranks.append(name + ":520")
                if mode in self.profile.scale_to_720:
                    os.environ.update(downscale)
        os.environ["GST_PLUGIN_PATH_1_0"] = os.pathsep.join(paths)
        os.environ["GST_PLUGIN_FEATURE_RANK"] = ",".join(ranks)

    def _open_rkmpp(self, mode):
        if (os.environ.get("SLINT_BROWSER_MPP") != "1"
                or not os.access("/dev/mpp_service", os.R_OK | os.W_OK)
                or not os.access(ROOT / "slint_codec", os.X_OK)):
            return False
        path = str(self.path / "decode.sock")
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
            listener.bind(path)
            listener.listen(2)
            self._start(listener)
        os.environ["SLINT_MPP_SOCKET"] = path
        # On the GTK software sink the general NV12 converter cost almost
        # half the frames on the TCL. Prefer the NEON path where available.
        # Reduce large 16:9 and 9:16 frames on the two low-resolution TVs.
        os.environ["SLINT_MPP_RGB"] = "1"
        small = mode in self.profile.scale_to_720 and mode in self.profile.tv_modes
        os.environ["SLINT_MPP_720"] = "1" if small else "0"
        return True

    def _start(self, listener):
        env = {"PATH": "/usr/bin:/bin", "LANG": "C", "HOME": "/nonexistent"}
        args = [str(ROOT / "slint_codec")]
        opts = dict(stdin=listener, env=env, stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        if (self.profile.display != "rk-vop" or os.environ.get("SLINT_BROWSER_VOP") != "1"
                or os.environ.get("SLINT_BROWSER_DISPLAY") not in self.profile.tv_modes):
            self.process = subprocess.Popen(args, **opts)
            return
        # These handles are private to the two native processes. Neither
        # the web sandbox nor its GStreamer plugin receives the UI grant.
        with (self.path.parent / "vop.log").open("x+b", buffering=0) as report:
            self.control = os.memfd_create("slint-tv-grant")
            self.set_direct(False)
            env.update(SLINT_TV_CONTROL=str(self.control), SLINT_TV_REPORT=str(report.fileno()),
                       SLINT_TV_LEVEL=os.environ.get("SLINT_BROWSER_LEVEL", "100"))
            self.process = subprocess.Popen(args, pass_fds=(self.control, report.fileno()), **opts)
            deadline = time.monotonic()+1.2
            while time.monotonic()<deadline and self.process.poll() is None:
                ready = os.pread(report.fileno(), 16, 0)
                if ready:
                    self.direct_available = ready.startswith(b"0 ")
                    self.pointer_available = self.direct_available and os.pread(self.control, 1, 8) == b"\x01"
                    break
                time.sleep(.015)

    def set_direct(self, enabled):
        if self.control is not None:
            until = time.monotonic_ns()//1000+1600000 if enabled and self.direct_available else 0
            os.pwrite(self.control, struct.pack("=q", until), 0)
            if not enabled and self.pointer_available:
                os.pwrite(self.control, bytes(16), 16)

    def move_pointer(self, x, y):
        """One latest position, consumed by the next flip. Never renew video here."""
        if not self.pointer_available or self.control is None:
            return False
        try:
            state = os.pread(self.control, 1, 8)
            if state != b"\x02":
                self.pointer_available = state == b"\x01"
                return False
            stamp = time.monotonic_ns() // 1000
            return os.pwrite(self.control, struct.pack("=qii", stamp, x, y), 16) == 16
        except OSError:
            self.pointer_available = False
            return False

    def last_scanout(self):
        """F8 reveals the page, so report the preceding VOP interval separately."""
        if not self.direct_available:
            return None
        try:
            with (self.path.parent / "vop.log").open("rb") as log:
                log.seek(max(0, os.fstat(log.fileno()).st_size - 1024))
                lines = log.read(1024).splitlines()
            for row in reversed(lines):
                if len(row) > 160 or len(row.split()) != 10:
                    continue
                phase, end, start, frames, _, repeat, slow, _, _, skipped = map(int, row.split())
                if phase not in (1, 2) or frames < 2 or end-start < 500000 or start <= 0:
                    continue
                if not 0 <= time.monotonic()-end/1e6 < 60:
                    return None
                return (frames-1-repeat)*1e6/(end-start), frames, slow, skipped
        except (OSError, ValueError):
            return None

    def configure(self, context):
        context.set_sandbox_enabled(True)
        if not context.get_sandbox_enabled():
            raise RuntimeError("WebKit sandbox unavailable")
        context.add_path_to_sandbox(str(self.path), False)
        if os.environ.get("ALSA_CONFIG_PATH"):
            context.add_path_to_sandbox(os.environ["ALSA_CONFIG_PATH"], True)

    def sample(self):
        """Bound stats reads. The decoder appends one numeric line per second."""
        try:
            with self.stats.open("rb") as stream:
                end = os.fstat(stream.fileno()).st_size
                stream.seek(max(self.offset if self.offset <= end else 0, end - 2048))
                for line in stream.read(2048).splitlines():
                    row = parse_stats(line.decode("ascii", "replace"))
                    if row:
                        self.history.append(row)
                self.offset = stream.tell()
        except OSError:
            return None, None
        if not self.history or not 0 <= time.monotonic()-self.history[-1].timestamp < 2.5:
            return None, None
        last = self.history[-1]
        for prev in reversed(list(self.history)[:-1]):
            if last.timestamp == prev.timestamp or prev[1:5] != last[1:5]:
                continue
            dt = last.timestamp - prev.timestamp
            if .65 < dt <= 3 and last.hw >= prev.hw and last.sw >= prev.sw:
                return last, (last.hw-prev.hw + last.sw-prev.sw) / dt
        return last, None

    def close(self):
        if self.control is not None:
            self.set_direct(False)
            os.close(self.control)
            self.control = None
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()


# Private decoder adapters. A system-only board needs no registration here.
DECODERS = {
    "rkmpp": DecoderBackend("gst-slint/libgstslintmpp.so",
                             {"h264": "slintmpph264dec", "hevc": "slintmpph265dec"},
                             VideoEngine._open_rkmpp, "MPP 硬解"),
}
