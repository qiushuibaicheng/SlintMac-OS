"""Short-lived X11 browser. Only the launcher side runs with privileges."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time

from browser_media import TV_MODES, platform_profile

ROOT = Path(__file__).resolve().parent
MODES = TV_MODES + ("2048x1536",)
BIN = "/usr/bin/"


@contextmanager
def _credentials(uid, gid, silent):
    """Keep server authorization out of the mac-writable XDG runtime."""
    import bt_audio
    import secrets
    with tempfile.TemporaryDirectory(dir="/run", prefix="slint-browser-server-") as server, \
         tempfile.TemporaryDirectory(dir="/run", prefix="slint-browser-client-") as client:
        authority = Path(server) / "Xauthority"
        authority.touch(mode=0o600, exist_ok=False)
        subprocess.run([BIN + "xauth", "-q", "-f", str(authority)],
                       input=f"add :0 MIT-MAGIC-COOKIE-1 {secrets.token_hex(16)}\n",
                       text=True, timeout=4, check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        cookie = authority.read_bytes()
        if not cookie:
            raise RuntimeError("Browser X authorization failed")
        runtime = Path(client)
        config = bt_audio.alsa_config("null") if silent else bt_audio.alsa_config()
        for name, data in (("Xauthority", cookie), ("asound.conf", config.encode("ascii"))):
            if data:
                path = runtime / name
                with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
                    out.write(data)
                os.chown(path, uid, gid)
        os.chown(runtime, uid, gid)
        yield authority, runtime


def run_browser(mode=None, *, volume=100, muted=False, brightness=100):
    """Block until xinit releases its display. Never pass a URL or user command."""
    import pwd
    user = pwd.getpwnam("mac")
    if not user.pw_uid or not user.pw_gid:
        raise PermissionError("Invalid browser account")
    level = 0 if muted else max(0, min(100, int(volume)))
    profile = platform_profile()
    if (profile.display == "rk-vop" and mode in profile.tv_modes
            and (ROOT / "web-xorg/drivers/fbdev_drv.so").is_file()
            and not Path("/run/slint-os/no-browser-vop").exists()):
        from tv_framebuffer import visible_tv
        with visible_tv(mode) as ready:
            if ready:
                result = _start_x(user, mode, level, brightness, True)
                if result is not None:
                    return result
    return _start_x(user, mode, level, brightness, False)


def _start_x(user, mode, level, brightness, direct):
    with _credentials(user.pw_uid, user.pw_gid, not level) as (auth, runtime):
        env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LANG": "C",
               "XAUTHORITY": str(auth), "BROWSER_RUN": str(runtime),
               "BROWSER_MODE": mode if mode in MODES else "",
               "BROWSER_DECODER": platform_profile().decoder,
               "SLINT_BROWSER_VOP": "1" if direct else "0",
               "BROWSER_BRIGHTNESS": str(max(20, min(100, int(brightness)))),
               "SLINT_BROWSER_VOLUME": str(level)}
        # The X server stays in its original namespace. Only the single
        # client tree needs private decoder nodes. Keep the real X cursor.
        cmd = [BIN + "xinit", BIN + "unshare", "--mount", "--propagation", "private",
               "/bin/bash", str(ROOT / "browser_xsession.sh"), "--", BIN + "Xorg",
               ":0", "vt1", "-config", str(ROOT / ("browser-fbdev.conf" if direct else "native-xorg.conf")),
               "-nolisten", "tcp", "-auth", str(auth)]
        code = subprocess.run(cmd, cwd=ROOT, env=env, check=False).returncode
        if direct and not (runtime / "mapped").exists():
            print("TV browser display unavailable, retrying modesetting", flush=True)
            return None
        return code


# Everything below runs as mac, under a fresh session bus and X server.
_WM = """<openbox_config xmlns="http://openbox.org/3.4/rc">
  <desktops><number>1</number></desktops>
  <keyboard>
    <keybind key="F12"><action name="Exit"><prompt>no</prompt></action></keybind>
    <keybind key="W-Escape"><action name="Exit"><prompt>no</prompt></action></keybind>
  </keyboard>
  <applications>
    <application class="*" type="normal"><decor>no</decor><maximized>yes</maximized></application>
  </applications>
</openbox_config>
"""

_IME = """[Groups/0]
Name=Default
Default Layout=us
DefaultIM=pinyin

[Groups/0/Items/0]
Name=keyboard-us
Layout=

[Groups/0/Items/1]
Name=pinyin
Layout=

[GroupOrder]
0=Default
"""


def _profile(config):
    # Private per-login configuration, persistent site data in the separate
    # browser HOME. No autostart scripts or existing global shortcuts.
    ime = config / "fcitx5"
    ime.mkdir(parents=True, mode=0o700)
    (ime / "profile").write_text(_IME, encoding="utf-8")
    (ime / "config").write_text("[Hotkey/TriggerKeys]\n0=Control+space\n", encoding="utf-8")
    wm = config / "openbox.xml"
    wm.write_text(_WM, encoding="utf-8")
    return wm


def _signal(snapshot):
    """Read xrandr's active (*), not its preferred (+), rate for a single HDMI."""
    match = re.search(r"\bcurrent (\d+) x (\d+)", snapshot)
    screen = current = "x".join(match.groups()) if match else ""
    output = active = None
    rates = {}
    connected = reading = False
    for line in snapshot.splitlines():
        if not line.startswith((" ", "\t")):
            reading = False
            match = re.match(r"(\S+) connected (?:primary )?(\d+x\d+)\+", line)
            if match:
                if connected:
                    return screen, None, None, {}  # Leave multi-output layouts alone.
                connected = True
                if re.fullmatch(r"HDMI-(?:A-)?\d+", match[1]):
                    output, current = match.groups()
                    reading = True
        elif reading:
            fields = line.split()
            if not fields or not re.fullmatch(r"\d+x\d+i?", fields[0]):
                continue
            for token in fields[1:]:
                hz = token.rstrip("*+")
                if not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]+)?", hz) or float(hz) <= 0:
                    continue
                if "*" in token and fields[0].rstrip("i") == current:
                    active = hz
                if fields[0] in MODES and 59.8 <= float(hz) <= 60.2:
                    rates.setdefault(fields[0], []).append(hz)
    return current, output, active, rates


def _mode(snapshot, requested):
    """Only reuse advertised progressive timings from the verified display set."""
    current, output, active, rates = _signal(snapshot)
    if (not output or current not in MODES or requested not in rates
            or (active and float(active) > 60.2)
            or (current == requested and (not active or float(active) >= 59))):
        return current, None
    hz = min(rates[requested], key=lambda rate: abs(float(rate) - 60))
    return current, [BIN + "xrandr", "--output", output, "--mode", requested, "--rate", hz]


def _display(requested):
    probe = [BIN + "xrandr", "--current"]
    snapshot = subprocess.check_output(probe, timeout=4, text=True)
    _, change = _mode(snapshot, requested)
    if change:
        subprocess.run(change, timeout=6, check=False)
        # A successful request alone does not establish the resulting timing.
        snapshot = subprocess.check_output(probe, timeout=4, text=True)
    current, output, active, _ = _signal(snapshot)
    os.environ["SLINT_BROWSER_DISPLAY"] = current
    os.environ.pop("SLINT_BROWSER_HZ", None)
    if active:
        os.environ["SLINT_BROWSER_HZ"] = active
    subprocess.run([BIN + "xset", "s", "off", "-dpms", "s", "noblank"], timeout=3, check=False)
    width, height = map(int, (current or "0x0").split("x"))
    scale = 2 if width >= 2048 and height >= 1440 else 1
    os.environ["GDK_SCALE"] = str(scale)
    os.environ["GDK_DPI_SCALE"] = "1.25" if width >= scale * 1920 and height >= scale * 1080 else "1"
    return output if current in ("1360x768", "1280x720", "1920x1080") else None


@contextmanager
def _tv_brightness(output, level):
    """Match the TV desktop's black overlay via the CRTC ramp, with no frame copies."""
    if not output or level >= 100:
        yield
        return
    def ramp(value):
        try:
            subprocess.run([BIN + "xrandr", "--output", output, "--brightness", value],
                           timeout=3, check=False, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            pass  # A driver without a gamma LUT can still run the browser.
    try:
        ramp(f"{1 - .0078 * (100 - max(20, level)):.4f}")
        yield
    finally:
        ramp("1")


def _stop(children):
    # xinit owns the server and dbus-run-session owns the bus. Only signal
    # our own children and allow the browser to flush its site data.
    for proc in reversed(children):
        if proc.poll() is None:
            proc.terminate()
    deadline = time.monotonic() + 2
    for proc in reversed(children):
        try:
            proc.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _client():
    if not os.geteuid() or not os.getegid():
        raise PermissionError("Refusing a privileged browser")
    if platform_profile().software_compositor:
        os.environ["LIBGL_ALWAYS_SOFTWARE"] = "1"
    Path.home().mkdir(mode=0o700, exist_ok=True)
    wm_config = _profile(Path(os.environ["XDG_CONFIG_HOME"]))
    mode = os.environ.pop("BROWSER_MODE", "")
    output = _display(mode)
    level = int(os.environ.pop("BROWSER_BRIGHTNESS", "100"))
    if os.environ.get("SLINT_BROWSER_VOP") == "1":
        if mode not in TV_MODES or os.environ.get("SLINT_BROWSER_DISPLAY") != mode:
            return 1
        # fbdev reports 0 Hz. The active KMS timing was checked by visible_tv
        # and the compositor will independently verify it before mapping.
        os.environ["SLINT_BROWSER_HZ"] = "60"
        os.environ["SLINT_BROWSER_LEVEL"] = str(level)
        return _run_apps(wm_config, preload=True)
    with _tv_brightness(output, level):
        return _run_apps(wm_config)


def _run_apps(wm_config, *, preload=False):
    conn = None
    app = None
    children = []
    closing = False

    def finish(*_):
        nonlocal closing
        closing = True

    def launch(args, stdin=subprocess.DEVNULL):
        # Browser diagnostics may include visited pages, typed text or cookies.
        child = subprocess.Popen(args, stdin=stdin, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        children.append(child)
        return child

    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, finish)
    try:
        command = [BIN + "python3", "-Es", str(ROOT / "browser.py")]
        if preload:
            # GTK/WebKit imports can overlap Xlib and the window manager. No
            # window may be mapped before Openbox owns the fresh X display.
            app = launch([*command, "--wait-wm"], stdin=subprocess.PIPE)
        from Xlib import X, display
        conn = display.Display()
        root = conn.screen().root
        wm_ready = conn.intern_atom("_NET_SUPPORTING_WM_CHECK")
        clients = conn.intern_atom("_NET_CLIENT_LIST")
        wm = launch([BIN + "openbox", "--config-file", str(wm_config)])
        launch([BIN + "fcitx5"])
        deadline = time.monotonic() + 8
        while not root.get_full_property(wm_ready, X.AnyPropertyType):
            if closing or wm.poll() is not None or time.monotonic() >= deadline:
                return 1
            time.sleep(.05)
        if preload:
            try:
                with app.stdin as ready:
                    ready.write(b"1")
            except BrokenPipeError:
                return 1
        else:
            app = launch(command)
        deadline = time.monotonic() + 45
        while not closing and wm.poll() is None and app.poll() is None:
            if deadline:
                mapped = root.get_full_property(clients, X.AnyPropertyType)
                if mapped is not None and len(mapped.value):
                    deadline = None
                elif time.monotonic() >= deadline:
                    return 1
            time.sleep(.12)
        return app.returncode or wm.returncode or 0
    finally:
        if preload and app is not None and not app.stdin.closed:
            app.stdin.close()
        _stop(children)
        if conn is not None:
            conn.close()


if __name__ == "__main__":
    if sys.argv[1:] != ["--client"]:
        raise SystemExit(2)
    raise SystemExit(_client())
