#!/usr/bin/env python3
import contextlib
import glob
import json
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import tempfile
import time

import bt_audio
from session_input import SessionInputs, find_touch_device  # Also used by LinkPad.

PLAY_FILE = "/run/slint-os/slint_play_video.json"
WEB_FILE = "/run/slint-os/slint_open_web.json"
RELOAD_FILE = "/run/slint-os/slint_reload_tab.json"
SLEEP_FILE = "/run/slint-os/slint_sleep.json"
PYTHON = "/opt/slint_os/.venv/bin/python"
MAIN_PY = "/opt/slint_os/main.py"
LINKPAD_XSESSION = "/opt/slint_os/linkpad_xsession.sh"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

def wait_for_press(inputs, player=None):
    while player is None or player.poll() is None:
        fds = inputs.fds()
        if not fds:
            return  # Lost the last controller. Never strand the user in sleep.
        ready, _, _ = select.select(fds, [], [], .5 if player is None else .1)
        if any(inputs.actions(fd) for fd in ready):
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


def _wait_player(inputs, proc):
    try:
        wait_for_press(inputs, proc)
        return proc.poll()
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def _play_direct(inputs, url, volume, options):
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
        status = _wait_player(inputs, proc)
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
    with SessionInputs() as inputs, (video_audio() if network else audio_env()) as options:
        if not inputs.fds():
            print("Video: no input available, returning to desktop", flush=True)
            return
        if network and _play_direct(inputs, url, volume, _player_options(options, brightness)):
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
            *bt_audio.mpv_audio_format(options),
            f"--volume={volume}", "--fs", "--no-terminal", "--cache=yes",
            "--demuxer-max-bytes=32M", "--referrer=https://www.bilibili.com",
            f"--user-agent={UA}", "--", url,
        ]
        proc = subprocess.Popen(cmd, stderr=subprocess.DEVNULL, **options)
        _wait_player(inputs, proc)


def play_feed(info):
    from feed_session import play, RESUME
    volume = max(0, min(100, int(info.get("volume", 80))))
    brightness = _brightness(info.get("brightness"))
    command = ["/usr/bin/unshare", "--mount", "--propagation", "private",
               PLAYER_SESSION, str(volume), "feed"]
    width = int((hdmi_mode() or "1360x768").split("x")[0])
    with SessionInputs(feed=True, width=width) as inputs, video_audio() as options:
        options = _player_options(options, brightness)
        resume, ok = play(info, command, options, inputs)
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
                resume, ok = play(info, command, options, inputs)
            else:
                resume["error"] = "高清视频暂时不可用，请稍后重试"
                ok = True
    if not ok and info["source"] == "cinema":
        # A public page or an unsupported playlist is never a generic mpv input.
        resume["error"] = "此节目暂不能直接播放，请扫码查看央视网原页"
    elif not ok:
        # Older single-video handoffs and streams unsupported by RKMPP can
        # still use the compatibility path. Never replay after a gesture.
        play_video(info["url"], volume, brightness)
        resume["error"] = "该视频使用兼容模式，轻触、点击或按键返回"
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
    with SessionInputs() as inputs:
        if not inputs.fds():
            print("Sleep: no wake input available, keeping display on", flush=True)
            return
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
                    wait_for_press(inputs)
                finally:
                    for path in nodes:
                        try:
                            _set_connector(path, "detect")
                        except OSError:
                            print(f"Unable to restore HDMI at {path}", flush=True)
                    _wait_for_display(nodes)
            else:
                print("Sleep: black frame, waiting for input", flush=True)
                wait_for_press(inputs)
        finally:
            signal.signal(signal.SIGTERM, previous)

def open_web_session(url):
    # xinit owns the server, the session script owns only its own X clients.
    with audio_env() as options:
        result = subprocess.run(
            ["xinit", LINKPAD_XSESSION, url, "--", ":0", "vt1", "-nocursor"],
            check=False, **options,
        )
    if result.returncode:
        print(f"X session exited with status {result.returncode}", flush=True)

TV_SCALES = {"1280x720": "1.0", "1360x768": "1.0", "1920x1080": "1.25"}


def hdmi_mode(summary=Path("/sys/kernel/debug/dri/0/summary"),
              connector=Path("/sys/class/drm/card0-HDMI-A-1")):
    """Read the active HDMI port, never a stale fb allocation or a second CRTC."""
    try:
        text = summary.read_text("ascii", errors="replace")
    except OSError:
        text = ""
    for port in re.split(r"(?m)^Video Port", text):
        if (re.match(r"\d+:\s*ACTIVE", port)
                and re.search(r"Connector:\s*HDMI-A-1\b", port)):
            match = re.search(r"Display mode:\s*(\d+x\d+)p\d+", port)
            if match:
                return match[1]
    return preferred_hdmi_mode(connector)


def preferred_hdmi_mode(connector=Path("/sys/class/drm/card0-HDMI-A-1")):
    # Slint normally chooses the preferred mode first. Ignore interlaced entries.
    try:
        if (connector / "status").read_text("ascii").strip() == "connected":
            modes = (connector / "modes").read_text("ascii").splitlines()
            return next((m for m in modes if re.fullmatch(r"\d+x\d+", m)), None)
    except (OSError, UnicodeError):
        pass
    return None


def display_env(*, preferred=False):
    # Re-probe after each handoff. The unit's generic 1.8 default is for the
    # panel only. Don't persist the inferred renderer/size in the launcher.
    env = os.environ.copy()
    env.pop("SLINT_TV_SIZE", None)
    env.pop("SLINT_TV_POINTER", None)
    auto = env.get("SLINT_BACKEND") in (None, "", "linuxkms")
    mode = preferred_hdmi_mode() if preferred else hdmi_mode()
    requested = env.get("SLINT_DRM_MODE", "").partition("@")[0]
    if re.fullmatch(r"\d+x\d+", requested):
        mode = requested
    if mode in TV_SCALES:
        # Any value (even "0") selects fbdev in Slint. It can still be
        # 2048x1536 with a 1360x768 scanout. Keep 2K-only overlays off too.
        env.pop("SLINT_BACKEND_LINUXFB", None)
        if auto and not preferred:
            env["SLINT_BACKEND"] = "linuxkms-skia-software"
            env.setdefault("SLINT_DRM_MODE", mode)
        try:
            scale = float(env.get("SLINT_SCALE_FACTOR", ""))
        except ValueError:
            scale = 0
        if scale == 1.8 or not 0.5 <= scale <= 4:
            env["SLINT_SCALE_FACTOR"] = TV_SCALES[mode]
            scale = float(TV_SCALES[mode])
        env["SLINT_TV_SIZE"] = "x".join(str(round(int(n) / scale)) for n in mode.split("x"))
        return env

    env.setdefault("SLINT_SCALE_FACTOR", "1.8")
    if auto and not preferred:
        env.pop("SLINT_BACKEND_LINUXFB", None)
        env["SLINT_BACKEND"] = "linuxkms-femtovg"
        if mode not in (None, "2048x1536"):
            return env
        from tv_framebuffer import panel_visible
        try:
            with open("/sys/class/graphics/fb0/virtual_size") as size, \
                 open("/sys/class/graphics/fb0/bits_per_pixel") as depth:
                if (size.read().strip() == "2048,1536" and depth.read().strip() == "32"
                        and os.access("/dev/fb0", os.R_OK | os.W_OK) and panel_visible()):
                    env["SLINT_BACKEND"] = "linuxkms-software"
                    env["SLINT_BACKEND_LINUXFB"] = "1"
        except OSError:
            pass
    return env


def run_desktop(cmd, env):
    """Only use the TV framebuffer while its visible geometry is verified."""
    from tv_framebuffer import visible_tv

    auto = os.environ.get("SLINT_BACKEND") in (None, "", "linuxkms")
    mode = env.get("SLINT_DRM_MODE", "")
    if (auto and mode in TV_SCALES and env.get("SLINT_TV_SIZE")
            and not Path("/run/slint-os/no-tv-fb").exists()):
        previous = signal.signal(signal.SIGTERM, _exit_on_term)
        try:
            with visible_tv(mode) as ready:
                if ready:
                    fb = dict(env, SLINT_BACKEND="linuxkms-software", SLINT_BACKEND_LINUXFB="1")
                    pointer = Path(MAIN_PY).parent / "tv-pointer/slint/slint.abi3.so"
                    if fb.get("SLINT_STOCK_INPUT") != "1" and pointer.is_file():
                        result = subprocess.run(cmd, env=dict(fb, SLINT_TV_POINTER="1"))
                        if not result.returncode:
                            return
                        print("TV: retrying stock LinuxFB", flush=True)
                    if not subprocess.run(cmd, env=fb).returncode:
                        return
        finally:
            signal.signal(signal.SIGTERM, previous)
        print("TV: using DRM with software wallpaper", flush=True)

    result = subprocess.run(cmd, env=env)
    if (result.returncode and auto
            and (env.get("SLINT_BACKEND_LINUXFB") or env.get("SLINT_TV_SIZE"))):
        print("Display backend unavailable, retrying with DRM OpenGL", flush=True)
        if "SLINT_DRM_MODE" not in os.environ and env.get("SLINT_TV_SIZE"):
            # Dropping an inferred mode may also change the logical dimensions.
            env = display_env(preferred=True)
        env.pop("SLINT_BACKEND_LINUXFB", None)
        env["SLINT_BACKEND"] = "linuxkms-femtovg"
        subprocess.run(cmd, env=env)


def browser_handoff(request):
    """Consume a one-shot desktop gesture. Never pass a URL across this boundary."""
    marker = Path(request)
    try:
        with marker.open("rb") as body:
            command = body.read(9)
        marker.unlink()
    except FileNotFoundError:
        return False
    except OSError:
        print("Browser request unavailable", flush=True)
        return False
    if command != b"browser\n":
        return False
    try:
        state = json.loads(Path(MAIN_PY).with_name("state.json").read_text("utf8"))
        volume = max(0, min(100, int(state.get("volume", 80))))
        muted = bool(state.get("muted", False))
    except (OSError, ValueError, TypeError, AttributeError, OverflowError):
        volume, muted = 0, True
        state = {}
    try:
        brightness = max(20, min(100, int(state.get("brightness", 100))))
    except (ValueError, TypeError, OverflowError):
        brightness = 100
    try:
        from browser_session import run_browser
        code = run_browser(hdmi_mode(), volume=volume, muted=muted, brightness=brightness)
        print("Browser session returned", int(code), flush=True)
    except Exception as exc:
        print("Browser session unavailable", type(exc).__name__, flush=True)
    return True


def main():
    from native_session import XAUTHORITY
    from desktop import BROWSER_REQUEST, REQUEST
    from feed_session import RESUME
    os.makedirs("/run/slint-os", mode=0o700, exist_ok=True)
    os.chmod("/run/slint-os", 0o700)
    XAUTHORITY.unlink(missing_ok=True)
    # Do not replay handoffs interrupted by a service restart.
    from workspace import SESSION
    for path in (REQUEST, BROWSER_REQUEST, SLEEP_FILE, WEB_FILE, PLAY_FILE, RELOAD_FILE, RESUME, SESSION):
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
    next_tab = -1
    next_subtab = 0
    while True:
        env = display_env()
        cmd = [PYTHON, MAIN_PY, f"--tab={next_tab}", f"--subtab={next_subtab}"]
        run_desktop(cmd, env)
        next_subtab = 0

        # In this desktop profile an old or externally written request must
        # never start X11 on a subsequent player, sleep or theme handoff.
        for stale in (REQUEST, WEB_FILE):
            try:
                os.unlink(stale)
            except FileNotFoundError:
                pass

        if browser_handoff(BROWSER_REQUEST):
            next_tab = -1
            continue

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
                    next_tab = {"douyin": 8, "cinema": 5}.get(info.get("source"), 1)
                    if next_tab == 5 and not info.get("items"):
                        continue
                    if info.get("items") and info.get("source") in ("bili","douyin","cinema"):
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
