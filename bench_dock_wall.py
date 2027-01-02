"""Sample the RK3528 wallpaper plane. Run on the unobstructed desktop.

    python3 -B bench_dock_wall.py --seconds 32
    python3 -B bench_dock_wall.py --gestures ./gestures

Only --gestures injects input, via a compiled bench_gestures.c. Counts observed
NV12 address changes, not screen refreshes, rendered UI frames or vblanks.
"""
import argparse
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import time


SUMMARY = Path("/sys/kernel/debug/dri/0/summary")
THERMAL = Path("/sys/class/thermal/thermal_zone0/temp")
PERIOD = .008
PLANE = re.compile(rb"(?im)^[ \t]*Esmart2-win0\s*:\s*ACTIVE\b")
END = re.compile(rb"(?im)^[ \t]*(?:\S+-win\d+|Video\s+Port\s*\d+)\s*:")
ADDR = re.compile(rb"buf\[0\]\s*:\s*addr\s*:\s*0x([0-9a-f]+)", re.I)
EVENT = struct.Struct("@llHHi")  # native Linux input_event, 64-bit RK3528


def address(data):
    p = PLANE.search(data)
    if p:
        end = END.search(data, p.end())
        block = data[p.end():end.start() if end else None]
        if b"NV12" in block:
            match = ADDR.search(block)
            if match:
                return int(match[1], 16)


def stat(pid):
    # Fields 4, 22, 14+15. Never read command lines or print process identifiers.
    fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[1].split()
    return int(fields[1]), fields[19], int(fields[11]) + int(fields[12])


def processes():
    # hardware_wall.Overlay launches one compositor directly from the desktop.
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                if (entry / "comm").read_bytes().strip() in (b"rkstage", b"rkcomp"):
                    parent, born, _ = stat(entry.name)
                    if Path(f"/proc/{parent}/comm").read_bytes().startswith(b"python"):
                        return (entry.name, born), (parent, stat(parent)[1])
            except (OSError, IndexError, ValueError):
                continue
    return None, None


def ticks(identity):
    if identity:
        try:
            _, born, used = stat(identity[0])
            if born == identity[1]:
                return used
        except (OSError, IndexError, ValueError):
            pass


def meters(ids):
    try:
        temp = int(THERMAL.read_bytes()) / 1000
    except (OSError, ValueError):
        temp = None
    return time.monotonic(), ticks(ids[0]), ticks(ids[1]), time.process_time(), temp


def probe_device():
    for event in Path("/sys/class/input").glob("event[0-9]*"):
        try:
            if (event / "device/name").read_bytes().strip() == b"SlintMac gesture probe":
                return "/dev/input/" + event.name
        except OSError:
            pass


def open_probe(path):
    import fcntl
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        # EVIOCSCLOCKID. Match the kernel's BTN_TOUCH timestamps to monotonic().
        fcntl.ioctl(fd, 0x400445a0, struct.pack("i", time.CLOCK_MONOTONIC))
    except BaseException:
        os.close(fd)
        raise
    return fd


def edges(fd, contact):
    try:
        for sec, us, kind, code, value in EVENT.iter_unpack(os.read(fd, 128 * EVENT.size)):
            if kind == 1 and code == 330 and value in (0, 1):  # EV_KEY, BTN_TOUCH
                contact.append((value, sec + us / 1e6))
    except BlockingIOError:
        pass


def swipe(program):
    # shell.slint Dock track spans 774 logical px, centred at physical x=1024.
    # At 1.8x/2x the right edge is x=1721/1798. Release well beyond it
    # horizontally; moving up instead would open the window overview.
    return subprocess.Popen([
        program, "--roi", "245", "1260", "1558", "276", "--tail-ms", "200",
        "path", "405", "1440", "1640", "1440", "1050", "405", "1440", "1050",
        "1640", "1440", "1050", "1940", "1440", "220", "1940", "1440", "120",
    ], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def measure(seconds, program):
    ids = processes()
    if program and (not ids[0] or probe_device()):
        raise RuntimeError("gesture preflight failed: require one idle desktop and no other probe")
    proc = fd = None
    samples, contact, counters = [], [], []
    start = target = time.monotonic()
    try:
        while True:
            wait = target - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            buf = address(SUMMARY.read_bytes())
            now = time.monotonic()
            samples.append((now, buf))
            finished = now >= start + seconds
            count = len(contact)
            if program and proc is None and now >= start + 1:
                if buf is None:
                    raise RuntimeError("no active NV12 wallpaper; gesture skipped")
                proc = swipe(program)
            if proc is not None and len(contact) < 2:
                if fd is None:
                    device = probe_device()
                    if device:
                        fd = open_probe(device)
                if fd is not None:
                    edges(fd, contact)
                if proc.poll() is not None and len(contact) < 2:
                    raise RuntimeError("missing gesture contact timestamps")
            if not counters or finished or len(contact) != count or now - counters[-1][0] >= .25:
                counters.append(meters(ids))
            if finished:
                break
            target += PERIOD
            if target < now:
                target = now + PERIOD
        if proc is not None:
            if proc.poll() != 0 or [v for v, _ in contact] != [1, 0]:
                raise RuntimeError("gesture did not finish cleanly")
    finally:
        if fd is not None:
            os.close(fd)
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    return samples, counters, [ts for _, ts in contact]


def report(label, start, end, samples, counters):
    rows = [(ts, buf) for ts, buf in samples if start <= ts <= end]
    elapsed = end - start
    if len(rows) < 2 or elapsed <= 0:
        raise RuntimeError("insufficient samples for phase")
    switches = [ts for (_, prev), (ts, buf) in zip(rows, rows[1:])
                if prev is not None and buf is not None and prev != buf]
    # Include both boundaries so even a completely frozen phase is visible.
    gaps = [b - a for a, b in zip([start] + switches, switches + [end])]
    poll = max(b[0] - a[0] for a, b in zip(rows, rows[1:]))
    lo, hi = [min(counters, key=lambda c: abs(c[0] - point)) for point in (start, end)]

    def cpu(i):
        if lo[i] is None or hi[i] is None or hi[0] <= lo[0]:
            return "NA"
        units = 1 if i == 3 else os.sysconf("SC_CLK_TCK")
        return f"{100 * (hi[i]-lo[i]) / units / (hi[0]-lo[0]):.1f}"

    temps = [c[4] for c in counters if lo[0] <= c[0] <= hi[0] and c[4] is not None]
    thermal = f"{temps[0]:.1f}/{max(temps):.1f}/{temps[-1]:.1f}" if temps else "NA"
    missing = sum(buf is None for _, buf in rows)
    print(f"{label} seconds={elapsed:.3f} samples={len(rows)} missing_nv12={missing} "
          f"changes={len(switches)} changes_hz={len(switches)/elapsed:.2f} "
          f"max_gap_ms={max(gaps)*1000:.1f} max_poll_ms={poll*1000:.1f} "
          f"rkstage_cpu_pct={cpu(1)} desktop_cpu_pct={cpu(2)} probe_cpu_pct={cpu(3)} "
          f"temp_C_start_peak_end={thermal}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=9)
    parser.add_argument("--gestures", metavar="EXECUTABLE", help="inject one real Dock sweep on a clear desktop")
    args = parser.parse_args()
    if not (8 if args.gestures else 1) <= args.seconds <= 600:
        parser.error("use 1–600 seconds, or at least 8 seconds with --gestures")
    samples, counters, contact = measure(args.seconds, args.gestures)
    start, end = samples[0][0], samples[-1][0]
    if contact:
        down, up = contact
        for label, a, b in (("before", start, down), ("held", down, up), ("after", up, end)):
            report(label, a, b, samples, counters)
    report("total", start, end, samples, counters)
    return 0 if any(buf is not None for _, buf in samples) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except OSError as exc:
        sys.exit(f"probe I/O error (errno {exc.errno})")
    except RuntimeError as exc:
        sys.exit(str(exc))
