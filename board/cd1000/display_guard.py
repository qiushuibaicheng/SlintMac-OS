"""One early boot retry for the CD1000's late HDMI panel. No modesetting."""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid


HDMI = Path("sys/class/drm/card0-HDMI-A-1")
FB = Path("sys/class/graphics/fb0")
DRI = Path("sys/kernel/debug/dri/0")
REGISTERED = Path("/etc/slint-display-guard.sha256")
RETRY = Path("var/lib/slint-display-guard/retry")
CHECKED = Path("run/slint-display-guard.checked")
NATIVE = ("2048,1536", "8192", "2048x1536p60")
FALLBACK = ("1280,720", "5120", "1280x720p60")


def read(path):
    return path.read_text(encoding="ascii").strip()


def panel_matches(root, expected):
    raw = (root / HDMI / "edid").read_bytes()
    return (len(raw) == 256 and raw[:8] == b"\0" + b"\xff" * 6 + b"\0"
            and raw[126] == 1 and sum(raw[:128]) % 256 == sum(raw[128:]) % 256 == 0
            and raw[54:64] == bytes.fromhex("1c5700e0800064603020")
            and hashlib.sha256(raw).hexdigest() == expected)


def mode(root):
    port, fb = root / HDMI, root / FB
    if (read(port / "status") != "connected" or read(port / "enabled") != "enabled"
            or read(fb / "name") != "rockchipdrmfb" or read(fb / "bits_per_pixel") != "32"):
        return None
    timing = re.findall(r"Display mode:\s*(\S+)", read(root / DRI / "summary"))
    if len(timing) == 1:
        return read(fb / "virtual_size"), read(fb / "stride"), timing[0]
    return None


def early_failure(log):
    # A few DDC timeouts *after* a native mode set are normal on this panel.
    first = re.search(r"rockchip-vop2 .*?Update mode to (\S+?)[,\s]", log + "\n")
    if not first or first[1] != FALLBACK[2]:
        return False
    before = log[:first.start()]
    return ("EDID block 0 is all zeroes" in before
            and "dwhdmi-rockchip ff8d0000.hdmi: failed to get edid" in before
            and "Update mode to 2048x1536" not in log)


def early(root):
    return 0 < float(read(root / "proc/uptime").split()[0]) < 60


def stable_panel(root, expected, pause, probe):
    # Give a delayed EDID a short grace period. Never trust a single sample.
    # Sysfs may still have an empty cache before the desktop opens KMS.
    if not (root / HDMI / "edid").read_bytes() and probe is not None:
        probe()
    for _ in range(6):
        if panel_matches(root, expected):
            pause(0.8)
            modes = read(root / HDMI / "modes").splitlines()
            return (panel_matches(root, expected) and mode(root) == FALLBACK
                    and "1280x720" in modes and "2048x1536" not in modes
                    and any("SingWon-CTP" in read(p)
                            for p in (root / "sys/class/input").glob("input*/name")))
        pause(0.5)
    return False


def persist(path, boot_id):
    # Fail closed if another attempt won the race or the filesystem is full.
    with path.open("x", encoding="ascii") as f:
        f.write(boot_id + "\n")
        f.flush()
        os.fsync(f.fileno())
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def evaluate(root, expected, *, boot=False, pause=time.sleep, kernel_log, idle, restart, probe=None):
    """The default is a read-only check. Machine actions are explicitly injected."""
    try:
        compatibles = (root / "proc/device-tree/compatible").read_bytes().split(b"\0")
        if not {b"rockchip,cd1000", b"rockchip,rk3528"}.issubset(compatibles):
            return "different-board"
        retry = root / RETRY
        if boot:
            if not early(root):
                return "outside-boot"
            (root / CHECKED).touch(exist_ok=False)
        current = mode(root)
        if current == NATIVE:
            if boot and retry.exists() and panel_matches(root, expected):
                retry.unlink()
                return "recovered"
            return "native"
        if current != FALLBACK or retry.exists():
            return "skip-mode-or-already-tried"
        if not early_failure(kernel_log()):
            return "unrelated-720p"
        if not stable_panel(root, expected, pause, probe if boot else None):
            return "panel-not-confirmed"
        if not boot:
            return "would-retry"
        if not early(root) or not idle():
            return "in-use"
        boot_id = str(uuid.UUID(read(root / "proc/sys/kernel/random/boot_id")))
        persist(retry, boot_id)
        if not early(root) or mode(root) != FALLBACK or not panel_matches(root, expected):
            return "display-changed"
        return "requested" if restart() else "request-failed"
    except FileExistsError:
        return "already-checked"
    except (OSError, ValueError, IndexError, subprocess.SubprocessError) as exc:
        return "skipped-" + type(exc).__name__


def output(*args):
    return subprocess.check_output(args, text=True, errors="replace", timeout=1.5).strip()


def before_login():
    ctl = "/usr/bin/systemctl"
    return (output(ctl, "show", "-p", "SystemState", "--value") == "starting"
            and output(ctl, "show", "-p", "ActiveState", "--value", "slint-os.service") == "inactive"
            and not output(ctl, "list-units", "--plain", "--no-pager", "--no-legend", "session-*.scope"))


def reprobe():
    # Connectors only. No -s, -P, -w or other display writes.
    subprocess.run(["/usr/bin/modetest", "-M", "rockchip", "-c"], timeout=6,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)


def reboot():
    print("Confirmed late CD1000 panel. Requesting one orderly boot retry.", flush=True)
    return subprocess.run(["/usr/bin/systemctl", "--no-block", "--no-ask-password", "reboot"],
                          timeout=3, check=False).returncode == 0


if __name__ == "__main__":
    result = evaluate(Path("/"), read(REGISTERED), boot=sys.argv[1:] == ["--boot"],
                      kernel_log=lambda: output("/usr/bin/dmesg", "--kernel", "--color=never"),
                      idle=before_login, restart=reboot, probe=reprobe)
    print("HDMI startup check:", result)
