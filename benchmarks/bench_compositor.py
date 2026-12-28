"""Exclusive RK3528 display test. Injects real touches into a disposable Slint desktop.

Stop the normal desktop first, arrange its automatic restart, and do not touch
the panel during the run. In a trusted test directory with matching assets:

    gcc -O2 -Wall bench_gestures.c -o gestures
    SLINT_BACKEND=linuxkms-software SLINT_BACKEND_LINUXFB=1 SLINT_SCALE_FACTOR=1.8 \
        timeout -k 3 55 /opt/slint_os/.venv/bin/python -uB bench_compositor.py coast

Repeat with anime for the video desktop. No app, network, audio, account,
preference, or service management code runs. KMS logs measure completed
present intervals, excluding gesture recognition and scene preparation.
"""
import argparse
from datetime import timedelta
import os
from pathlib import Path
import subprocess
import tempfile
import time
import traceback

from bench_dock_wall import SUMMARY, address, meters, processes, probe_device
from desktop import Desktop
from window_controller import Controller
from window_motion import Motion, HIDE, RESTORE, SWITCH, DRAG, LENS, LAUNCH


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def preflight():
    state = subprocess.check_output(["systemctl", "show", "--property=ActiveState", "--value",
                                     "slint-os.service"], text=True, timeout=3).strip()
    require(state in ("inactive", "failed") and not processes()[0] and not probe_device(),
            "stop the normal desktop and other display probes first")
    require(os.access("./gestures", os.X_OK) and os.access("/dev/uinput", os.W_OK),
            "require compiled ./gestures and uinput access")
    require(os.getenv("SLINT_BACKEND") == "linuxkms-software" and
            os.getenv("SLINT_BACKEND_LINUXFB") == "1" and os.getenv("SLINT_SCALE_FACTOR") == "1.8",
            "require reference LinuxFB backend and scale")


def measure(log, expected, video, check_launch=False):
    seen = []
    for line in log.splitlines():
        if not line.startswith("FX op="):
            print(line)
            continue
        fields = dict(kv.split("=", 1) for kv in line.split()[1:] if "=" in kv)
        op = int(fields["op"])
        frames, duration = int(fields["updates"]), float(fields["ms"])
        hz = (frames - 1) * 1000 / duration if duration > 0 else 0
        span = float(fields.get("full_ms", duration))
        full = (frames + int(fields.get("intro", 0)) - 1) * 1000 / span if span > 0 else 0
        print(line, f"present_hz={hz:.2f} full_hz={full:.2f}")
        if op == LAUNCH and check_launch:
            live = int(fields.get("content_step", 0))
            require(fields["end"] == "0" and 0 < live < frames and frames >= 12 and full > 0,
                    "launch missed the transition to the real application")
            seen.append(op)
        if op in (LENS, DRAG, SWITCH, HIDE, RESTORE):
            require(fields["end"] == "0" and hz > 0, "incomplete animation or no KMS timestamps")
            if op in (LENS, DRAG):
                require((int(fields["wall_frames"]) > 0) == video, "unexpected video plane cadence")
            seen.append(op)
    require(seen == expected, f"missing or extra effects: got {seen}, expected {expected}")


def run(args):
    preflight()
    import slint
    layout = Path("app.slint").resolve()
    require((layout.parent / "shell.slint").samefile("shell.slint"),
            "the resolved app.slint would import a different Dock than the staged shell.slint")
    module = slint.load_file(str(layout), style="cupertino-dark")
    video = args.wall == "anime"

    class Demo(module.SlintOS):
        @slint.callback
        def wm(self, command: str, argument: int):
            if command in ("go", "min", "dock") and argument in (2, 5):
                self._motion.command(command, argument)

        @slint.callback
        def wm_box(self, tab: int, x: float, y: float, w: float, h: float, snap: int):
            self._motion.commit(tab, x, y, w, h, snap)

        @slint.callback
        def wm_lens(self, x: int, light: bool):
            return self._motion.lens(x, light)

        @slint.callback
        def wm_prime(self):
            self._motion.prime()

        @slint.callback
        def wm_track(self, tab: int, x: float, y: float, w: float, h: float):
            return self._motion.track(tab, x, y, w, h)

    ui = Demo()
    ui._state = {"wallpaper": args.wall}
    ui.brightness, ui.motion = 58, True
    # Controller consumes and removes its one-shot workspace during construction.
    with tempfile.TemporaryDirectory() as folder:
        windows = Controller(ui, slint, module, -1, file=Path(folder) / "empty.json")
    ui._motion = motion = Motion(windows)
    ui._windows = windows
    # Only the test compositor inherits this anonymous log descriptor.
    log = os.memfd_create("compositor-counters")
    saved = os.dup(2)
    try:
        os.dup2(log, 2)
        ui._desk = desk = Desktop(ui, slint, None)
    finally:
        os.dup2(saved, 2)
        os.close(saved)
    current = None
    expected = []

    def wait(seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            yield

    def touch(name, op, target, *points):
        nonlocal current
        require(ui.fx_ready and not motion.link and not motion.lens_channel,
                "effect unavailable or previous action unfinished")
        require((address(SUMMARY.read_bytes()) is not None) == video, "unexpected NV12 layer")
        print("gesture", name, flush=True)
        current = subprocess.Popen(["./gestures", "--roi", "0", "0", "1", "1", "--step-ms", "8",
                                    "--tail-ms", "500", *map(str, points)], stdout=subprocess.DEVNULL)
        while current.poll() is None:
            yield
        require(current.returncode == 0, "touch injection failed")
        current = None
        yield from wait(.18)
        require(ui.active_tab == target, f"{name}: unexpected active tab {ui.active_tab}")
        if op:
            expected.append(op)

    def sweep(target, first=395):
        # Exit horizontally before release. Never open a hovered app.
        yield from touch("dock", LENS, target, "path", first, 1440, 1640, 1440, 1200,
                         395, 1440, 1200, 1640, 1440, 1200, 1940, 1440, 210, 1940, 1440, 100)

    def scenario():
        yield from wait(1.6)
        require(ui.stage_ready and ui.plane_ready == video and desk.overlay.video == video
                and desk.overlay.dock_ready,
                "compositor, wallpaper or Dock startup failed")
        require(ui.screen_w == 1138 and ui.screen_h == 853 and ui.active_tab == -1,
                "unexpected screen geometry or workspace")
        ids = processes()
        require(ids[0] and int(ids[0][0]) == desk.overlay.process.pid and int(ids[1][0]) == os.getpid(),
                "unexpected display owner")
        start = meters(ids)
        if not args.cold:
            yield from sweep(-1)
        yield from touch("apps", LAUNCH if args.check_launch or args.cold else None,
                         5, "tap", 560, 1430, 86 if args.cold else 105)
        yield from touch("dock-minimize", HIDE, -1, "tap", 560, 1430, 105)
        require(windows.ws.order[5].hidden and ui.running[5] == 2, "Dock closed the app")
        if args.cold:
            # Start on an app, not the Home slot, then change intent mid-press.
            # A pending desktop capture must not block lens or video commits.
            yield from sweep(-1, first=560)
        yield from touch("restore", RESTORE, 5, "tap", 560, 1430, 105)
        yield from touch("clock", SWITCH, 2, "tap", 1179, 1430, 105)
        yield from touch("back", SWITCH, 5, "tap", 560, 1430, 105)
        yield from touch("drag", DRAG, 5, "path", 1024, 157, 1220, 340, 490, 814, 190, 680,
                         1220, 327, 680, 997, 211, 490, 997, 211, 100)
        x, y, width, _ = windows.ws.frame(5)
        require(width <= 841 and windows.visible == {2, 5}, "floating window did not move")
        if not args.quick:
            yield from sweep(5)
            frame = windows.ws.frame(5)
            yield from touch("dock-minimize-pair", HIDE, 2, "tap", 560, 1430, 105)
            require(windows.ws.order[5].hidden and windows.visible == {2}, "wrong window minimized")
            yield from touch("restore-pair", RESTORE, 5, "tap", 560, 1430, 105)
            require(windows.ws.frame(5) == frame, "Dock restore lost window geometry")
            yield from touch("yellow-button", HIDE, 2, "tap", round((x + 69) * 1.8),
                             round((y + 25) * 1.8), 105)
            yield from touch("restore-yellow", RESTORE, 5, "tap", 560, 1430, 105)
        require(not motion.link and ui.fx_ready and desk.overlay.dock_ready, "effect did not release")
        end = meters(ids)
        scale = 100 / os.sysconf("SC_CLK_TCK") / (end[0] - start[0])
        for label, i in (("rkstage" if video else "rkcomp", 1), ("desktop", 2)):
            status = Path(f"/proc/{ids[i-1][0]}/status").read_text().splitlines()
            peak = next(row.split()[1] for row in status if row.startswith("VmHWM:"))
            print(f"{label} cpu_pct={(end[i]-start[i])*scale:.1f} peak_rss_KiB={peak}")
        print(f"wall={args.wall} seconds={end[0]-start[0]:.2f} temp_start_end_C={start[4]}/{end[4]}")

    case = scenario()

    def tick():
        try:
            motion.tick()
            desk.poll(ui)
            require(desk.overlay and not desk.overlay.failed, "KMS path lost")
            ready = motion.channel() is not None
            if ui.fx_ready != ready:
                ui.fx_ready = ready
            next(case)
            return
        except StopIteration:
            result = 0
        except BaseException:
            traceback.print_exc()
            result = 1
        try:
            if current and current.poll() is None:
                current.terminate()
                current.wait(timeout=1)
            desk.close()
            measure(os.pread(log, 65536, 0).decode("utf8", "replace"), expected, video, args.check_launch or args.cold)
            if not result:
                print(f"PASS wall={args.wall} effects={len(expected)}")
        except BaseException:
            traceback.print_exc()
            result = 1
        os.close(log)
        import sys
        sys.stdout.flush()
        os._exit(result)

    timer = slint.Timer()
    timer.start(slint.TimerMode.Repeated, timedelta(milliseconds=16), tick)
    ui.run()
    return 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wall", choices=("coast", "anime"))
    parser.add_argument("--cold", action="store_true",
                        help="require an 86 ms launch tap with no preceding Dock warm-up")
    parser.add_argument("--check-launch", action="store_true",
                        help="require a real window takeover during the desktop launch")
    parser.add_argument("--quick", action="store_true", help="skip the second sweep and pair minimize/restore")
    raise SystemExit(run(parser.parse_args()))
