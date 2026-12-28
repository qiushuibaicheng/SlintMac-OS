"""Exercise the regular rkplay feed protocol as an unprivileged DRM client."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import re
import select
import signal
import subprocess
import sys
import threading
import time


def encode(*tracks):
    # Seekable, RAM-only output gives us an ordinary fast-start MP4.
    fd = os.memfd_create("swipe-test")
    try:
        subprocess.run([
            "/usr/bin/ffmpeg", "-nostdin", "-loglevel", "error", "-y",
            *tracks, "-movflags", "+faststart",
            "-f", "mp4", f"/proc/self/fd/{fd}",
        ], pass_fds=(fd,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
           timeout=25, check=True)
        size = os.fstat(fd).st_size
        if not 0 < size <= 2 * 1024 * 1024:
            raise ValueError
        return os.pread(fd, size, 0)
    finally:
        os.close(fd)


def video(color, marker=None):
    if marker is None:
        source = f"color=c={color}:s=720x1280:r=30:d=4"
    else:
        source = (f"color=c={color}:s=1920x1080:r=30:d=4,"
                  f"drawbox=x={160 + marker * 400}:y=390:w=300:h=300:color=0x495e76:t=9")
    return encode("-f", "lavfi", "-i", source, "-an", "-pix_fmt", "yuv420p",
                  "-c:v", "libx264", "-preset", "ultrafast", "-threads", "2", "-g", "30", "-bf", "0")


def dash_tracks():
    silent = encode("-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "4",
                    "-vn", "-c:a", "aac", "-b:a", "96k", "-threads", "1")
    tracks = {}
    for i, color in enumerate(("0x102439", "0x331628", "0x112f28", "0x2e2143")):
        tracks[f"/{i+1}.mp4"] = video(color, i)
        tracks[f"/{i+1}.m4a"] = silent
    return tracks


class Media(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        data = self.server.clips.get(self.path)
        if not data:
            self.send_error(404)
            return
        start, end = 0, len(data) - 1
        partial = self.headers.get("Range")
        if partial:
            match = re.fullmatch(r"bytes=(\d{1,10})-(\d{0,10})", partial)
            if not match or int(match[1]) > min(end, int(match[2] or end)):
                self.send_error(416)
                return
            start, end = int(match[1]), min(end, int(match[2] or end))
        if self.command == "GET" and self.server.delay:
            time.sleep(self.server.delay)
        self.send_response(206 if partial else 200)
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
        self.send_header("Content-Type", "audio/mp4" if self.path.endswith(".m4a") else "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(memoryview(data)[start:end + 1])

    do_HEAD = do_GET


class Loopback(ThreadingHTTPServer):
    delay = 0

    def handle_error(self, *_):
        pass  # A retired decoder can close an outstanding range request.


def lines(proc, timeout):
    pending = b""
    while True:
        deadline = time.monotonic() + timeout
        while b"\n" not in pending:
            fd = proc.stdout.fileno()
            if not select.select([fd], [], [], max(0, deadline - time.monotonic()))[0]:
                raise TimeoutError
            chunk = os.read(fd, 4096)
            if not chunk or len(pending) > 8192:
                raise BrokenPipeError
            pending += chunk
        line, pending = pending.split(b"\n", 1)
        yield line.decode("ascii", "replace")


def exercise(proc, port, args):
    output = lines(proc, args.timeout)
    cases = [("first", 0, False), ("warm_up", 1, True), ("warm_down", -1, True),
             ("cold_up", 1, False), ("cold_down", -1, False)]
    for serial, (name, direction, warm) in enumerate(cases, 1):
        uri = f"http://127.0.0.1:{port}/{serial % 2}.mp4"
        command = f" {serial} {direction} 1 {uri}\n".encode("ascii")
        start = play = time.monotonic()
        proc.stdin.write((b"warm" if warm else b"play") + command)
        ready = playing = None
        slide = hit = wait = "NA"
        while True:
            line = next(output)
            stamp = time.monotonic()
            if stamp - start > args.timeout:
                raise TimeoutError
            if line == f"ready {serial}" and ready is None:
                ready = (stamp - start) * 1000
                if warm:
                    play = time.monotonic()
                    proc.stdin.write(b"play" + command)
            elif line == f"playing {serial}" and ready is not None:
                playing = (stamp - play) * 1000
            elif line.startswith(f"switch {serial} "):
                value = line.split()[-1]
                if playing is None or not value.isdigit():
                    raise ValueError
                print(f"case={name} ready_ms={ready:.1f} play_to_playing_ms={playing:.1f} "
                      f"switch_ms={int(value)} slide_steps={slide} warm_hit={hit} wait_ms={wait}", flush=True)
                break
            elif line.startswith(f"fail {serial} "):
                raise RuntimeError
            elif match := re.fullmatch(r"slide steps=(\d+)", line):
                slide = int(match[1])
            elif match := re.fullmatch(fr"prep {serial} dir={direction} warm=([012]) ready_ms=\d+ wait_ms=(\d+)", line):
                hit, wait = int(match[1]), int(match[2])
        time.sleep(args.settle_ms / 1000)


def exercise_dash(proc, port, args):
    """Time actual play dispatches, including when warm is still in flight."""
    events, pending = {}, b""
    fd = proc.stdout.fileno()

    def send(verb, serial, direction):
        clip = 2 if serial == 5 else serial
        base = f"http://127.0.0.1:{port}/{clip}"
        command = f"{verb} {serial} {direction} 0 {base}.mp4\t{base}.m4a\n"
        stamp = time.monotonic()
        proc.stdin.write(command.encode("ascii"))
        return stamp

    def collect(deadline, until=None):
        nonlocal pending
        while until is None or "switch" not in events.get(until, {}):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                if until is not None:
                    raise TimeoutError
                return
            chunk = os.read(fd, 4096)
            stamp = time.monotonic()
            if not chunk or len(pending) > 8192:
                raise BrokenPipeError
            *batch, pending = (pending + chunk).split(b"\n")
            for raw in batch:
                line = raw.decode("ascii", "replace")
                if match := re.fullmatch(r"(ready|playing) (\d+)", line):
                    events.setdefault(int(match[2]), {})[match[1]] = stamp
                elif match := re.fullmatch(r"switch (\d+) (\d+)", line):
                    events.setdefault(int(match[1]), {})["switch"] = int(match[2])
                elif match := re.fullmatch(r"slide steps=(\d+)", line):
                    if until is not None:
                        events.setdefault(until, {})["slide"] = int(match[1])
                elif match := re.fullmatch(r"prefix (\d+) video=([01]) audio=([01]) peek=([01])", line):
                    events.setdefault(int(match[1]),{}).update(
                        prefix=match[2]+match[3], peek=match[4])
                elif match := re.match(r"prep (\d+) ", line):
                    row = events.setdefault(int(match[1]), {})
                    for key, value in re.findall(r"\b(warm|ready_ms|wait_ms)=(\d+)\b", line):
                        row[key] = int(value)
                elif re.fullmatch(r"fail \d+ -?\d+", line):
                    raise RuntimeError

    previous = None
    for serial, direction in ((1, 0), (2, 1), (3, 1), (5, -1)):
        warm_at = None
        if previous is not None:
            if direction > 0:
                warm_at = send("warm", serial, 1)
                collect(warm_at + 0.04)
                send("peek", serial + 1, 1)  # Fire and forget, even on old builds.
            collect(previous + args.gap_ms / 1000)
        play = send("play", serial, direction)
        if serial == 1:
            send("peek", 2, 1)
        collect(play + args.timeout, serial)
        row = events[serial]
        if not {"playing", "ready", "slide"} <= row.keys() or row["playing"] < max(play, row["ready"]):
            raise ValueError
        previous = row["playing"]
        observed_wait = max(0, row["ready"] - play) * 1000
        wait = row.get("wait_ms", observed_wait)
        gap = (play - warm_at) * 1000 if warm_at else 0
        print(f"case=dash_{serial} dir={direction} warm_lead_ms={gap:.1f} "
              f"ready_ms={(row['ready'] - (warm_at or play))*1000:.1f} "
              f"wait_ms={wait:.1f} wait_source={'player' if 'wait_ms' in row else 'observed'} "
              f"play_to_playing_ms={(previous-play)*1000:.1f} switch_ms={row['switch']} "
              f"slide_steps={row['slide']} warm_hit={row.get('warm','NA')} "
              f"prefix={row.get('prefix','NA')} peek={row.get('peek','NA')}", flush=True)
    time.sleep(args.settle_ms / 1000)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--mux", dest="dash", action="store_false", help="original silent 720x1280 test (default)")
    mode.add_argument("--dash", dest="dash", action="store_true", help="1080p30 + silent AAC, 380 ms per GET")
    parser.set_defaults(dash=False)
    parser.add_argument("--gap-ms", type=int, default=480, help="DASH playing to next play (default 480)")
    parser.add_argument("--brightness", type=int, help="pass a desktop brightness of 20..100 to rkplay")
    parser.add_argument("--player", default="/opt/slint_os/rkplay")
    parser.add_argument("--settle-ms", type=int, default=300)
    parser.add_argument("--timeout", type=float, default=8.0)
    args = parser.parse_args()
    if not 0 <= args.settle_ms <= 2500 or not 1 <= args.timeout <= 30 or not 100 <= args.gap_ms <= 2500:
        parser.error("settle-ms 0..2500, timeout 1..30, gap-ms 100..2500")
    if args.brightness is not None and not 20 <= args.brightness <= 100:
        parser.error("brightness 20..100")
    if os.geteuid() == 0:
        print("ok=0 error=requires_normal_user")
        return 2
    env = {"LANG": "C", "PATH": "/usr/bin:/bin",
           "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", "/opt/slint_os/rk-lib")}
    if args.brightness is not None:
        env["SLINT_BRIGHTNESS"] = str(args.brightness)
    with Loopback(("127.0.0.1", 0), Media) as server:
        server.delay = 0.380 if args.dash else 0
        server.clips = dash_tracks() if args.dash else {"/1.mp4": video("0x102439"), "/0.mp4": video("0x331628")}
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        try:
            with subprocess.Popen([args.player, "0", "feed"], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
                                  env=env) as proc:
                try:
                    runner = exercise_dash if args.dash else exercise
                    runner(proc, server.server_port, args)
                finally:
                    try:
                        proc.communicate(b"quit\n", timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                if proc.returncode:
                    raise ChildProcessError
        finally:
            server.shutdown()
    print("ok=1 transitions=3" if args.dash else "ok=1 transitions=4")
    return 0


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        sys.exit(main())
    except (Exception, KeyboardInterrupt) as exc:
        # Don't relay media addresses, environment contents or subprocess output.
        print(f"ok=0 error={type(exc).__name__}")
        sys.exit(1)
