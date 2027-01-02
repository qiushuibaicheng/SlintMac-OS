"""Isolated RK3528 test desktop only: python3 -B bench_tv_pointer.py --run

Report timestamps in CLOCK_MONOTONIC seconds. These are injected mouse
reports, not Slint redraws or DRM presentations. Never sends clicks.
"""
import argparse
import os
import signal
import struct
import subprocess
import time


def require_stopped():
    unit = subprocess.run(["systemctl", "show", "-p", "ActiveState", "--value",
                           "slint-os.service"], capture_output=True, timeout=3)
    if unit.returncode or unit.stdout.strip() not in (b"inactive", b"failed"):
        raise SystemExit("Refusing input unless slint-os.service is stopped")


def move(fd):
    event = struct.Struct("@llHHi")
    sync = event.pack(0, 0, 0, 0, 0)
    reports = [event.pack(0, 0, 2, 0, dx) + sync for dx in (2, -2)]  # REL_X
    # Four round trips of 78 reports per leg. Schedule from a single origin.
    start = time.monotonic()
    late = 0
    for i in range(624):
        target = start + i * .008
        remaining = target - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)
        late = max(late, time.monotonic() - target)
        report = reports[i // 78 % 2]
        if os.write(fd, report) != len(report):
            raise OSError("Incomplete uinput report")
        if i == 0:
            print(f"pointer_start={start:.9f}", flush=True)
    print(f"pointer_end={time.monotonic():.9f} reports=624 max_late_ms={late*1000:.3f}", flush=True)


def stop(signum, _frame):
    raise SystemExit(128 + signum)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--run", action="store_true", required=True)
    parser.parse_args()
    require_stopped()
    from fcntl import ioctl
    signal.signal(signal.SIGTERM, stop)
    with os.fdopen(os.open("/dev/uinput", os.O_WRONLY), "wb", buffering=0) as device:
        fd = device.fileno()
        # Linux uinput.h on arm64. BTN_LEFT is a capability for udev's mouse
        # classification only. The reports above contain REL_X and SYN_REPORT.
        ioctl(fd, 0x40045564, 1)  # UI_SET_EVBIT EV_KEY
        ioctl(fd, 0x40045565, 272)  # UI_SET_KEYBIT BTN_LEFT
        ioctl(fd, 0x40045564, 2)  # UI_SET_EVBIT EV_REL
        for axis in (0, 1):
            ioctl(fd, 0x40045566, axis)  # UI_SET_RELBIT REL_X, REL_Y
        setup = struct.pack("@HHHH80sI", 6, 1, 1, 1, b"Slint TV Pointer Bench", 0)
        ioctl(fd, 0x405c5503, setup)  # UI_DEV_SETUP
        ioctl(fd, 0x5501)  # UI_DEV_CREATE
        try:
            time.sleep(1.5)  # Allow udev/libinput to enumerate the new node.
            require_stopped()
            move(fd)
            time.sleep(1)  # Drain pending input before unplugging.
        finally:
            ioctl(fd, 0x5502)  # UI_DEV_DESTROY
    time.sleep(.5)


if __name__ == "__main__":
    main()
