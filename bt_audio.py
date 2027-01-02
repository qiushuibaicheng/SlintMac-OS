"""BlueZ discovery and BlueALSA playback selection. All I/O runs off the UI thread."""
import contextlib
from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


PREFERENCE = Path("/opt/slint_os/bt_output")
ADDRESS = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")
AUDIO_SINK = "0000110b-0000-1000-8000-00805f9b34fb"
BLUEZ = "org.bluez"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
PROPERTIES = "org.freedesktop.DBus.Properties"
MANAGER = "org.freedesktop.DBus.ObjectManager"
HDMI_EDID = Path("/sys/class/drm/card0-HDMI-A-1/edid")


def mpv_audio_format(options):
    """Match the MT55's 16-bit LPCM sink without changing a private ALSA route."""
    if "ALSA_CONFIG_PATH" in options.get("env", os.environ):
        return ()
    try:
        data = HDMI_EDID.read_bytes()[:128]
    except OSError:
        return ()
    if (len(data) != 128 or data[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00"
            or data[8:10] != b"\x50\x6c" or sum(data) % 256):
        return ()
    for pos in (54, 72, 90, 108):
        descriptor = data[pos:pos+18]
        if (descriptor[:5] == b"\x00\x00\x00\xfc\x00"
                and descriptor[5:].rstrip(b" \n\0") == b"TCL MT55"):
            # mpv otherwise negotiates a 32-bit SAI path (24-bit HDMI).
            # rkplay already requests 16-bit stereo at 48 kHz on this route.
            return ("--audio-format=s16", "--audio-channels=stereo", "--audio-samplerate=48000")
    return ()


def preference():
    try:
        value = PREFERENCE.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return "auto"
    except (OSError, UnicodeError):
        return "unavailable"
    return value if value == "speaker" or ADDRESS.fullmatch(value) else "unavailable"


def select_output(target):
    if target != "speaker" and not ADDRESS.fullmatch(target):
        raise ValueError("Invalid audio destination")
    if target == preference():
        return
    fd, name = tempfile.mkstemp(prefix=".bt-", dir=PREFERENCE.parent)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as out:
            out.write(target + "\n")
        os.replace(name, PREFERENCE)
    finally:
        Path(name).unlink(missing_ok=True)


def speaker_view(previous):
    """Switch locally even while BlueZ is scanning or its bus is down."""
    select_output("speaker")
    powered, _, output, _ = State("", False, (), "speaker").view()
    if previous is None:
        return powered, True, output, []
    return previous[0], True, output, [dict(row, selected=False) for row in previous[3]]


def quick_outputs(rows):
    """New devices require explicit pairing in Settings. HID is never an output."""
    known = [r for r in rows if r.get("audio") and (r.get("ready") or r.get("paired"))]
    return sorted(known, key=lambda r: (not r["ready"], not r["selected"], not r["connected"]))


def output_key(view):
    """Device names are not unique. Compare actual playback routes instead."""
    if view[1]:
        return "speaker"
    return next((r["mac"] for r in view[3] if r.get("selected") and r.get("ready")), "null")


def test_output(volume):
    """One quiet, ramped 180 ms pulse, only on explicit request. No mixer writes."""
    import array
    import math
    import launcher
    if volume <= 0:
        return "已静音，未发送测试音"
    with launcher.video_audio() as options:
        config = options["env"].get("ALSA_CONFIG_PATH")
        if config and 'slave.pcm "null"' in Path(config).read_text("ascii"):
            return "耳机未就绪，未发送测试音"
        pcm = array.array("h")
        for i in range(8640):
            gain = min(i, 8639 - i, 720) / 720
            value = round(24 * min(100, volume) * gain * math.sin(math.tau * i / 80))
            pcm.extend((value, value))
        # Nonblocking open. Busy or missing sinks must never trigger a fallback.
        result = subprocess.run([
            "/usr/bin/setpriv", "--reuid=mac", "--regid=mac", "--groups=audio",
            "--no-new-privs", "--bounding-set=-all", "/usr/bin/aplay", "-q", "-N",
            "-D", "default", "-t", "raw", "-f", "S16_LE", "-r", "48000", "-c", "2"
        ], input=pcm.tobytes(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
           timeout=2, **options)
    return "测试音已发送" if not result.returncode else "输出被占用或暂不可用"


@dataclass(frozen=True)
class Device:
    path: str
    mac: str
    name: str
    paired: bool
    connected: bool
    audio: bool
    ready: bool

    def row(self, target):
        return dict(name=self.name, mac=self.mac, connected=self.connected,
                    paired=self.paired, audio=self.audio, ready=self.ready,
                    selected=self.mac == target)


@dataclass(frozen=True)
class State:
    adapter: str
    powered: bool
    devices: tuple
    target: str

    def find(self, mac):
        return next((d for d in self.devices if mac == d.mac), None)

    @property
    def pcm(self):
        if self.target == "speaker":
            return None  # Leave the system's HDMI default intact.
        device = self.find(self.target)
        if self.powered and device and device.ready:
            return f"bluealsa:DEV={device.mac},PROFILE=a2dp"
        return "null"  # A missing headset is never permission to play out loud.

    def view(self):
        device = self.find(self.target)
        speaker = self.target == "speaker"
        if speaker:
            output = "声音输出 · HDMI 扬声器"
        elif self.pcm == "null":
            output = "耳机未就绪 · 已暂停外放"
        else:
            output = "声音输出 · " + device.name
        return self.powered, speaker, output, [d.row(self.target) for d in self.devices]


def parse_state(objects, streams, choice):
    adapter = next((str(path) for path, props in objects.items() if ADAPTER in props), "")
    powered = bool(objects.get(adapter, {}).get(ADAPTER, {}).get("Powered"))
    # BlueALSA's local A2DP *source* exposes a playback PCM in *sink* mode.
    # Running becomes true only after a player has opened it. HFP, microphones
    # and a phone sending music to the box don't qualify.
    playback = set()
    for props in streams.values():
        pcm = props.get("org.bluealsa.PCM1", {})
        if pcm.get("Transport") == "A2DP-source" and pcm.get("Mode") == "sink":
            playback.add(str(pcm.get("Device", "")))
    devices = []
    for path, props in objects.items():
        if DEVICE not in props or not str(path).startswith(adapter + "/dev_"):
            continue
        data = props[DEVICE]
        mac = str(data.get("Address", "")).upper()
        if not ADDRESS.fullmatch(mac):
            continue
        paired = bool(data.get("Paired") or data.get("Bonded"))
        connected = powered and bool(data.get("Connected"))
        ready = connected and str(path) in playback
        audio = ready or AUDIO_SINK in data.get("UUIDs", ())
        name = " ".join(str(data.get("Alias") or data.get("Name") or "").split())[:60]
        if name.upper().replace("-", ":") == mac:
            name = ""
        if not (name or paired or connected or audio):
            continue
        devices.append(Device(str(path), mac, name or mac, paired, connected, audio, ready))
    devices.sort(key=lambda d: (not (d.paired or d.connected), not d.ready, not d.connected,
                                not d.audio, d.name.casefold(), d.mac))
    if choice == "auto":
        choice = next((d.mac for d in devices if d.ready), None) or next(
            (d.mac for d in devices if d.connected and d.audio), "speaker")
    return State(adapter, powered, tuple(devices), choice)


class Bluetooth:
    def __enter__(self):
        try:
            import dbus
        except ModuleNotFoundError:
            # The box venv uses the same interpreter as Ubuntu's python3-dbus.
            if sys.platform != "linux":
                raise
            packages = "/usr/lib/python3/dist-packages"
            if packages not in sys.path:
                sys.path.append(packages)
            import dbus
        self.dbus = dbus
        self.bus = dbus.SystemBus(private=True)
        return self

    def __exit__(self, *exc):
        self.bus.close()  # Also releases our discovery session on error.

    def _objects(self, service, path):
        obj = self.bus.get_object(service, path, introspect=False)
        return self.dbus.Interface(obj, MANAGER).GetManagedObjects(timeout=1.5)

    def state(self):
        objects = self._objects(BLUEZ, "/")
        try:
            streams = self._objects("org.bluealsa", "/org/bluealsa")
        except self.dbus.DBusException:
            streams = {}
        return parse_state(objects, streams, preference())

    def _interface(self, path, interface):
        obj = self.bus.get_object(BLUEZ, path, introspect=False)
        return self.dbus.Interface(obj, interface)

    def _set(self, path, interface, key, value):
        self._interface(path, PROPERTIES).Set(interface, key, self.dbus.Boolean(value, variant_level=1), timeout=3)

    def power(self, enable):
        if enable:
            subprocess.run(["rfkill", "unblock", "bluetooth"], timeout=3, check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._set(self.state().adapter, ADAPTER, "Powered", enable)

    def scan(self, stop, emit, duration=8):
        initial = self.state()
        if not initial.powered:
            return "请先开启蓝牙"
        emit(initial)
        if stop.is_set():
            return "已停止搜索"
        adapter = self._interface(initial.adapter, ADAPTER)
        adapter.SetDiscoveryFilter(self.dbus.Dictionary(
            {"Transport": "auto", "DuplicateData": False}, signature="sv"), timeout=2)
        adapter.StartDiscovery(timeout=3)
        try:
            deadline = time.monotonic() + duration
            previous = initial
            while time.monotonic() < deadline:
                if stop.wait(0.35):
                    return "已停止搜索"
                current = self.state()
                if current != previous:
                    emit(current)
                    previous = current
            return "搜索完成 · 点击设备连接"
        finally:
            with contextlib.suppress(self.dbus.DBusException):
                adapter.StopDiscovery(timeout=2)

    def _wait_audio(self, mac, timeout):
        deadline = time.monotonic() + timeout
        while True:
            device = self.state().find(mac)
            if device and device.ready:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.12)

    def ensure_audio(self, device, timeout=7):
        if device.ready:
            return True
        try:
            self._interface(device.path, DEVICE).ConnectProfile(AUDIO_SINK, timeout=timeout)
        except self.dbus.DBusException as e:
            # The link or service discovery can still be settling after Pair.
            if e.get_dbus_name() not in ("org.bluez.Error.AlreadyConnected",
                                         "org.bluez.Error.InProgress"):
                return self._wait_audio(device.mac, 0.6)
        return self._wait_audio(device.mac, 2.4)

    def connect(self, mac):
        device = self.state().find(mac)
        if not device:
            return "设备已离开，请重新搜索"
        if not device.paired:
            # Only unpaired devices need a temporary pairing agent. Avoid a
            # shell, leave other agents alone and check the resulting bond.
            subprocess.run(["bluetoothctl", "--agent", "NoInputNoOutput", "pair", mac],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            device = self.state().find(mac)
            if not device or not device.paired:
                return "配对失败，请让设备进入配对模式再试"
        self._set(device.path, DEVICE, "Trusted", True)
        if not device.audio:
            if not device.connected:
                self._interface(device.path, DEVICE).Connect(timeout=8)
            device = self.state().find(mac)
            if not device or not device.connected:
                return "未连接，请检查设备是否在附近"
            if not device.audio:
                return "设备已连接"
        select_output(mac)
        if not self.ensure_audio(device):
            return "音频未就绪，请检查耳机连接后重试"
        return "已切换到蓝牙音频"


def playback_device(recover=False):
    """Return None for system output, 'null' for protected silence, or the exact PCM."""
    if preference() == "speaker":
        return None
    try:
        with Bluetooth() as bt:
            state = bt.state()
            device = state.find(state.target)
            if (recover and state.pcm == "null" and device and device.connected
                    and device.audio and device.paired):
                if bt.ensure_audio(device, timeout=2):
                    state = bt.state()
            return state.pcm
    except Exception:
        return "null" if preference() != "auto" else None


def alsa_config(pcm=""):
    if pcm == "":
        pcm = playback_device(recover=True)
    if pcm is None:
        return ""
    if pcm != "null" and not re.fullmatch(rf"bluealsa:DEV={ADDRESS.pattern},PROFILE=a2dp", pcm):
        raise ValueError("Invalid PCM")
    return ('</usr/share/alsa/alsa.conf>\n'
            f'pcm.!default {{ type plug slave.pcm "{pcm}" }}\n')

