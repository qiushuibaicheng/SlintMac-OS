#!/usr/bin/env python3
import contextlib
import glob
import json
import os
import select
import signal
import struct
import subprocess
import tempfile
import time

import bt_audio

PLAY_FILE = "/run/slint-os/slint_play_video.json"
RELOAD_FILE = "/run/slint-os/slint_reload_tab.json"
SLEEP_FILE = "/run/slint-os/slint_sleep.json"
PYTHON = "/opt/slint_os/.venv/bin/python"
MAIN_PY = "/opt/slint_os/main.py"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

INPUT_EVENT = struct.Struct("llHHi")


def find_touch_device():
    # USB re-enumeration can change event numbers. Never sleep on an unrelated
    # keyboard just because it now happens to be /dev/input/event2.
    with open("/proc/bus/input/devices") as f:
        blocks = f.read().split("\n\n")
    for name in ("singwon", "touchscreen", "touch screen", "multi-touch"):
        for block in blocks:
            if name not in block.lower():
                continue
            for line in block.splitlines():
                if not line.startswith("H: Handlers="):
                    continue
                handlers = line.split("=", 1)[1].split()
                # SingWon exposes a second HID keyboard under the same name.
                if not any(h.startswith("mouse") for h in handlers):
                    continue
                for token in handlers:
                    if token.startswith("event") and token[5:].isdigit():
                        return f"/dev/input/{token}"
    raise OSError("Touch input unavailable")


def wait_for_press(fd, player=None):
    # A newly opened evdev fd only receives new events. Ignore releases and
    # motion from the launching finger, but accept the very next press.
    while player is None or player.poll() is None:
        ready, _, _ = select.select([fd], [], [], None if player is None else 0.1)
        if not ready:
            continue
        data = os.read(fd, INPUT_EVENT.size * 32)
        if not data:
            raise OSError("Touch device disconnected")
        for _, _, kind, code, value in INPUT_EVENT.iter_unpack(data):
            if kind == 1 and code in (330, 272) and value == 1:  # BTN_TOUCH/LEFT
                return
            if kind == 3 and code == 57 and value >= 0:  # ABS_MT_TRACKING_ID
                return

@contextlib.contextmanager
def audio_env():
    # Even the fallback ALSA "default" must stay on this exact headset.
    # The file is private to this session, and never changes the system mixer.
    config = bt_audio.alsa_config()
    if not config:
        yield {}
        return
    with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", dir="/run/slint-os",
                                     prefix="pcm-", suffix=".conf") as out:
        out.write(config)
        out.flush()
        yield {"env": dict(os.environ, ALSA_CONFIG_PATH=out.name)}


PLAYER = "/opt/slint_os/rkplay"
PLAYER_SESSION = "/opt/slint_os/rkplay_session.sh"


def _brightness(value):
    if isinstance(value, bool):
        return 100
    try:
        return max(20, min(100, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 100


def _player_options(options, brightness):
    # Extend only the per-session environment prepared by video_audio().
    return dict(options, env=dict(options["env"], SLINT_BRIGHTNESS=str(brightness)))


def _mpv_dim(brightness):
    if brightness == 100:
        return []
    # Match rkstage's black overlay in the decoded YUV space. lutyuv builds
    # one table per component at filter setup, before scaling to the panel.
    gain = f"{1 - (100 - brightness) * 0.0078:.4f}"
    y = f"minval+(val-minval)*{gain}+0.5"
    uv = f"(minval+maxval)*0.5+(val-(minval+maxval)*0.5)*{gain}+0.5"
    return [f"--vf=lavfi=[lutyuv=y={y}:u={uv}:v={uv}]"]


@contextlib.contextmanager
def video_audio():
    # The ordinary player account can read this one root-owned PCM file, not
    # the launcher's private request directory. Never inherit a desktop profile.
    import pwd
    env = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "LANG": "C"}
    config = bt_audio.alsa_config()
    with tempfile.TemporaryDirectory(prefix="slint-video-", dir="/run") as work:
        if config:
            path = os.path.join(work, "asound.conf")
            with open(path, "x", encoding="ascii") as f:
                f.write(config)
            os.chown(path, 0, pwd.getpwnam("mac").pw_gid)
            os.chmod(path, 0o640)
            os.chmod(work, 0o711)
            env["ALSA_CONFIG_PATH"] = path
        yield {"env": env}


def _wait_player(touch, proc):
    try:
        wait_for_press(touch.fileno(), proc)
        return proc.poll()
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def _play_direct(touch, url, volume, options):
    if not (os.access(PLAYER, os.X_OK) and os.access(PLAYER_SESSION, os.X_OK)):
        return False
    # Keep the signed URL off the command line. Do not replay from the start
    # after a tap, a headset disconnect, or an error after presentation.
    cmd = ["/usr/bin/unshare", "--mount", "--propagation", "private",
           PLAYER_SESSION, str(volume)]
    with tempfile.TemporaryFile(dir="/run/slint-os") as result:
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=result,
                                    stderr=subprocess.DEVNULL, **options)
        except OSError:
            return False
        try:
            with proc.stdin as pipe:
                pipe.write(url.encode("utf-8") + b"\n")
        except BrokenPipeError:
            pass
        status = _wait_player(touch, proc)
        result.seek(0)
        lines = result.read(512).splitlines()
        for line in lines:
            if line.startswith(b"rkplay status="):
                print(line.decode("ascii", "replace"), flush=True)
        return status in (None, 0) or b"playing" in lines


def play_video(url, volume=80, brightness=100):
    if not isinstance(url, str) or not url or any(ch in url for ch in "\r\n\x00"):
        raise ValueError("Invalid media URL")
    volume = max(0, min(100, int(volume)))
    brightness = _brightness(brightness)
    network = url.startswith(("https://", "http://"))
    # On this RK3528 a successful EGL setup and page flips can still present
    # entirely black buffers. Neither path uses the unreliable GLES renderer.
    with open(find_touch_device(), "rb", buffering=0) as touch, \
            (video_audio() if network else audio_env()) as options:
        if network and _play_direct(touch, url, volume, _player_options(options, brightness)):
            return
        cmd = []
        if network:
            print("Video: using DRM compatibility player", flush=True)
            cmd += ["/usr/bin/setpriv", "--reuid=mac", "--regid=mac",
                    "--groups=audio,video,render", "--no-new-privs", "--bounding-set=-all"]
        cmd += [
            "mpv", "--no-config", "--load-scripts=no", "--ytdl=no",
            "--vo=drm", "--drm-mode=preferred", "--profile=fast", "--hwdec=no",
            *_mpv_dim(brightness),
            "--vd-lavc-threads=4", "--vd-lavc-fast", "--vd-lavc-skiploopfilter=nonref",
            "--sws-scaler=fast-bilinear", "--framedrop=vo",
            "--ao=alsa", "--audio-device=alsa/default", "--audio-fallback-to-null=yes",
            f"--volume={volume}", "--fs", "--no-terminal", "--cache=yes",
            "--demuxer-max-bytes=32M", "--referrer=https://www.bilibili.com",
            f"--user-agent={UA}", "--", url,
        ]
        proc = subprocess.Popen(cmd, stderr=subprocess.DEVNULL, **options)
        _wait_player(touch, proc)


def play_feed(info):
    from feed_session import play, RESUME
    volume = max(0, min(100, int(info.get("volume", 80))))
    brightness = _brightness(info.get("brightness"))
    command = ["/usr/bin/unshare", "--mount", "--propagation", "private",
               PLAYER_SESSION, str(volume), "feed"]
    with open(find_touch_device(), "rb", buffering=0) as touch, video_audio() as options:
        options = _player_options(options, brightness)
        resume, ok = play(info, command, options, touch)
        if not ok and info["source"] == "bili" and "\t" in info["url"]:
            # If a DASH track fails before presentation, retain all gestures
            # on the original progressive stream. Never pass two URLs to mpv.
            from bili_source import fetch_bili_play_url
            row = info["items"][info["index"]]
            try:
                fallback = fetch_bili_play_url(row["bvid"], row.get("cid"), progressive=True)
            except Exception:
                fallback = None
            if fallback:
                info = dict(info, url=fallback)
                resume, ok = play(info, command, options, touch)
            else:
                resume["error"] = "高清视频暂时不可用，请稍后重试"
                ok = True
    if not ok:
        # Older single-video handoffs and streams unsupported by RKMPP can
        # still use the compatibility path. Never replay after a gesture.
        play_video(info["url"], volume, brightness)
        resume["error"] = "该视频使用兼容模式，仅支持轻触返回"
    with open(RESUME, "w", encoding="utf-8") as f:
        json.dump(resume, f, ensure_ascii=False)


def _exit_on_term(*_):
    # Unwind any display handoff before the service is started again.
    raise SystemExit(0)


def _set_connector(path, state):
    with open(path, "w") as f:
        f.write(state + "\n")


def _wait_for_display(nodes):
    # Allow slow hotplug detection without delaying an already-ready panel.
    deadline = time.monotonic() + 0.8
    while nodes and time.monotonic() < deadline:
        for path in nodes:
            try:
                with open(path) as f:
                    if f.read().strip() == "connected":
                        return
            except OSError:
                pass
        time.sleep(0.04)

def black_framebuffer(base="/sys/class/graphics/fb0", device="/dev/fb0"):
    """Keep a valid HDMI timing. A disconnected SingWon controller shows blue."""
    import mmap
    from pathlib import Path
    fb = Path(base)
    width, height = map(int, (fb / "virtual_size").read_text("ascii").split(","))
    stride = int((fb / "stride").read_text("ascii"))
    depth = int((fb / "bits_per_pixel").read_text("ascii"))
    if (depth != 32 or not 1 <= width <= 4096 or not 1 <= height <= 2160
            or not width * 4 <= stride <= 32768):
        raise ValueError("Unexpected framebuffer format")
    # The desktop and its overlay owner have exited. Clear the whole scanout,
    # including row padding, once. No extra video loop or saved desktop image.
    size = stride * height
    with open(device, "r+b", buffering=0) as f, mmap.mmap(f.fileno(), size,
            access=mmap.ACCESS_WRITE) as pixels:
        zeros = bytes(min(size, 256 * 1024))
        for off in range(0, size, len(zeros)):
            pixels.write(zeros[:size-off])


def sleep_until_touch():
    with open(find_touch_device(), "rb", buffering=0) as touch:
        previous = signal.signal(signal.SIGTERM, _exit_on_term)
        try:
            try:
                black_framebuffer()
            except (OSError, ValueError, OverflowError):
                # Only use the old signal-off method when black output is
                # unavailable. Never leave desktop contents visible on error.
                nodes = glob.glob("/sys/class/drm/card*-HDMI*/status")
                if not nodes:
                    raise
                print("Sleep: framebuffer unavailable, falling back to HDMI off", flush=True)
                try:
                    for path in nodes:
                        _set_connector(path, "off")
                    wait_for_press(touch.fileno())
                finally:
                    for path in nodes:
                        try:
                            _set_connector(path, "detect")
                        except OSError:
                            print(f"Unable to restore HDMI at {path}", flush=True)
                    _wait_for_display(nodes)
            else:
                print("Sleep: black frame, waiting for touch", flush=True)
                wait_for_press(touch.fileno())
        finally:
            signal.signal(signal.SIGTERM, previous)


def display_env():
    # This panel exposes a persistent 32-bit 2K framebuffer. Reusing the
    # previous frame makes Slint redraw only the regions touched by the UI.
    # The packaged unit sets generic "linuxkms", which leaves the renderer
    # unspecified. Keep explicit renderer overrides, e.g. linuxkms-femtovg.
    env = os.environ.copy()
    env.setdefault("SLINT_SCALE_FACTOR", "1.8")
    if env.get("SLINT_BACKEND") in (None, "", "linuxkms"):
        env["SLINT_BACKEND"] = "linuxkms-femtovg"
        try:
            with open("/sys/class/graphics/fb0/virtual_size") as size, \
                 open("/sys/class/graphics/fb0/bits_per_pixel") as depth:
                if (size.read().strip() == "2048,1536" and depth.read().strip() == "32"
                        and os.access("/dev/fb0", os.R_OK | os.W_OK)):
                    env["SLINT_BACKEND"] = "linuxkms-software"
                    env["SLINT_BACKEND_LINUXFB"] = "1"
        except OSError:
            pass
    return env


def run_desktop(cmd, env):
    # Only the desktop process loads the private copy. Other backends,
    # helpers and the virtual environment keep their original Slint build.
    pointer = os.path.join(os.path.dirname(MAIN_PY), "pointer", "slint", "slint.abi3.so")
    if (env.get("SLINT_BACKEND") == "linuxkms-software"
            and env.get("SLINT_BACKEND_LINUXFB") == "1"
            and env.get("SLINT_STOCK_INPUT") != "1" and os.path.isfile(pointer)):
        result = subprocess.run(cmd, env=dict(env, SLINTMAC_POINTER="1"))
        if not result.returncode:
            return result
        # Always retry in a fresh interpreter, never mix two PyO3 bindings.
        print("Optimized LinuxFB process failed, retrying stock Slint", flush=True)
    return subprocess.run(cmd, env=env)


def main():
    from native_session import XAUTHORITY
    from desktop import REQUEST
    from feed_session import RESUME
    os.makedirs("/run/slint-os", mode=0o700, exist_ok=True)
    os.chmod("/run/slint-os", 0o700)
    XAUTHORITY.unlink(missing_ok=True)
    # Do not replay handoffs interrupted by a service restart.
    from workspace import SESSION
    for path in (REQUEST, SLEEP_FILE, PLAY_FILE, RELOAD_FILE, RESUME, SESSION):
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
    next_tab = -1
    next_subtab = 0
    while True:
        env = display_env()
        cmd = [PYTHON, MAIN_PY, f"--tab={next_tab}", f"--subtab={next_subtab}"]
        env.pop("SLINTMAC_POINTER", None)
        result = run_desktop(cmd, env)
        if result.returncode and env.get("SLINT_BACKEND_LINUXFB") and os.environ.get("SLINT_BACKEND") in (None, "", "linuxkms"):
            print("Framebuffer unavailable, retrying with DRM OpenGL", flush=True)
            env.pop("SLINT_BACKEND_LINUXFB", None)
            env["SLINT_BACKEND"] = "linuxkms-femtovg"
            subprocess.run(cmd, env=env)
        next_subtab = 0

        # Ignore stale application requests across media and sleep handoffs.
        with contextlib.suppress(FileNotFoundError):
            os.unlink(REQUEST)

        if os.path.exists(SLEEP_FILE):
            try:
                with open(SLEEP_FILE, "r", encoding="utf-8") as f:
                    info = json.load(f)
                os.remove(SLEEP_FILE)
                next_tab = int(info.get("tab", 0))
                next_subtab = int(info.get("subtab", 0))
                sleep_until_touch()
                continue
            except Exception:
                try:
                    os.remove(SLEEP_FILE)
                except Exception:
                    pass

        if os.path.exists(RELOAD_FILE):
            try:
                with open(RELOAD_FILE, "r", encoding="utf-8") as f:
                    info = json.load(f)
                os.remove(RELOAD_FILE)
                next_tab = int(info.get("tab", 4))
                next_subtab = int(info.get("subtab", 2))
                continue
            except Exception:
                try:
                    os.remove(RELOAD_FILE)
                except Exception:
                    pass

        if os.path.exists(PLAY_FILE):
            try:
                with open(PLAY_FILE, "r", encoding="utf-8") as f:
                    info = json.load(f)
                os.remove(PLAY_FILE)
                url = info.get("url")
                vol = info.get("volume", 80)
                if isinstance(url, str) and url.startswith(("https://", "http://")):
                    next_tab = 8 if info.get("source") == "douyin" else 1
                    if info.get("items") and info.get("source") in ("bili","douyin"):
                        play_feed(info)
                    else:
                        play_video(url, vol, info.get("brightness", 100))
                    continue
            except Exception as exc:
                print("Playback session:", type(exc).__name__, flush=True)
                try:
                    os.remove(PLAY_FILE)
                except Exception:
                    pass
        time.sleep(0.5)

if __name__ == "__main__":
    main()
