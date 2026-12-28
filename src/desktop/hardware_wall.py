"""RK3528 compositor. Only the built-in video mode receives a media path."""
from pathlib import Path
import os
import subprocess
import socket
import time

ROOT = Path(__file__).resolve().parent
PLAYER = ROOT / "rkstage"
COMPOSITOR = ROOT / "rkcomp"
SOURCE = ROOT / "assets" / "anna30.mp4"


class Overlay:
    def __init__(self, brightness, *, effects_only=False):
        self.process = self.channel = None
        self.video = not effects_only
        self.ready = False
        self.dock_ready = False
        self.record_ready = False
        self.record_epoch = 0
        self.failed = False
        self.brightness = brightness
        self.active = True
        self.started = time.monotonic()
        peer=None
        try:
            extra={}
            env={"PATH":"/usr/bin:/bin","LANG":"C"}
            if self.video:
                env["LD_LIBRARY_PATH"] = str(ROOT / "rk-lib")
            if self._can_animate():
                self.channel,peer=socket.socketpair(socket.AF_UNIX,socket.SOCK_SEQPACKET)
                self.channel.setblocking(False)
                env.update(SLINT_FX_FD=str(peer.fileno()),OMP_WAIT_POLICY="PASSIVE",OMP_DYNAMIC="FALSE")
                extra["pass_fds"]=(peer.fileno(),)
            elif effects_only:
                self.failed = True
                return
            command = [str(COMPOSITOR), "--effects"] if effects_only else [str(PLAYER), str(SOURCE)]
            self.process = subprocess.Popen(
                [*command, str(brightness)], cwd=ROOT,
                env=env, **extra,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
            os.set_blocking(self.process.stdout.fileno(), False)
            os.set_blocking(self.process.stdin.fileno(), False)
        except OSError:
            self.failed = True
        finally:
            if peer is not None:
                peer.close()

    @staticmethod
    def _can_animate():
        return (os.name == "posix" and hasattr(socket, "SOCK_SEQPACKET")
                and os.environ.get("SLINT_NO_FX") != "1")

    @staticmethod
    def _backend():
        return (os.name == "posix" and os.environ.get("SLINT_BACKEND_LINUXFB") == "1"
                and os.environ.get("SLINT_WALL_SOFTWARE") != "1")

    @classmethod
    def available(cls):
        return cls._backend() and PLAYER.is_file() and SOURCE.is_file()

    @classmethod
    def effects_available(cls):
        return cls._backend() and cls._can_animate() and COMPOSITOR.is_file()

    def poll(self, active, brightness):
        p = self.process
        if p is None or p.poll() is not None:
            self.failed = True
            return
        try:
            error = None
            if not self.ready:
                hello = p.stdout.read(64)
                if hello:
                    status, _, error = hello.partition(b"\n")
                    if status not in (b"ready", b"ready dock", b"ready record", b"ready dock record"):
                        self.failed = True
                        return
                    self.record_ready = b"record" in status
                    self.dock_ready = b"dock" in status
                    self.ready = True
                elif time.monotonic() - self.started > 5:
                    self.failed = True
            elif self.dock_ready or self.record_ready:
                error = p.stdout.read(64)
            if error:
                if b"dock-off" in error:
                    self.dock_ready = False
                if b"music-reset" in error:
                    self.record_epoch += 1
                if b"music-off" in error:
                    self.record_ready = False
            if brightness == self.brightness and (not self.video or active == self.active):
                return
            send = bytearray()
            if brightness != self.brightness:
                send.append(max(20, min(int(brightness), 100)))
            if self.video and active != self.active:
                send.append(2 if active else 1)
            if send and p.stdin.write(send) == len(send):
                self.active, self.brightness = active, brightness
        except OSError:
            self.failed = True

    def close(self):
        if self.channel is not None:
            self.channel.close()
            self.channel=None
        p, self.process = self.process, None
        if p is None:
            return
        try:
            # EOF releases planes before X11 or mpv can acquire DRM master.
            p.stdin.close()
            p.wait(timeout=.55)
        except (OSError, subprocess.TimeoutExpired):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=.35)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(timeout=1)
        finally:
            p.stdout.close()
