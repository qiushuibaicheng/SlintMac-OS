#!/usr/bin/env python3
"""Manual RK3528 check. Stop the desktop before running this exclusive DRM test.

Run from the directory containing clips/first.mp4 (3s), clips/video.mp4
and clips/sound.m4a (22s each, fast-start). Only loopback URLs are sent.
"""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import select
import subprocess
import threading
import time


CUT = 132300
TRACKS = {"/" + name: Path("clips", name) for name in ("first.mp4", "video.mp4", "sound.m4a")}


class Loopback(ThreadingHTTPServer):
    def handle_error(self, *_):
        pass  # Retiring a clip can close an outstanding request.


class Media(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        path = TRACKS.get(self.path)
        if path is None:
            self.send_error(404)
            return
        size = path.stat().st_size
        start, end = 0, size - 1
        span = self.headers.get("Range")
        if span:
            m = re.fullmatch(r"bytes=(\d{1,19})-(\d{0,19})", span)
            if not m or int(m[1]) > min(end, int(m[2] or end)):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            start, end = int(m[1]), min(end, int(m[2] or end))
        self.send_response(206 if span else 200)
        if span:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        audio = self.path == "/sound.m4a"
        self.send_header("Content-Type", "audio/mp4" if audio else "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command == "HEAD":
            return
        cut = False
        if audio:
            with self.server.lock:
                self.server.audio_requests += 1
                if self.server.audio_requests == 1:
                    # Close inside an AAC packet, after advertising the full body.
                    cut = start == 0 and end >= CUT
                    end = min(end, CUT - 1)
                elif span == f"bytes={CUT}-":
                    self.server.resumed = True
        with path.open("rb") as src:
            src.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = src.read(min(left, 65536))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)
            if cut and not left:
                self.server.cut_sent = True

    do_HEAD = do_GET


def lines(proc, deadline):
    fd = proc.stdout.fileno()
    buf = b""
    while True:
        wait = deadline - time.monotonic()
        if wait <= 0 or not select.select([fd], [], [], wait)[0]:
            raise TimeoutError
        block = os.read(fd, 4096)
        if not block:
            return
        *complete, buf = (buf + block).split(b"\n")
        if len(buf) > 8192:
            raise RuntimeError("invalid player output")
        for line in complete:
            yield line.decode("ascii", "replace")


def exercise(proc, port):
    deadline = time.monotonic() + 40
    root = f"http://127.0.0.1:{port}"
    first = root + "/first.mp4"
    dash = root + "/video.mp4\t" + root + "/sound.m4a"
    items = {1: f"1 0 0 {first}", 2: f"2 1 0 {dash}", 3: f"3 1 0 {first}"}

    def send(command):
        proc.stdin.write((command + "\n").encode("ascii"))

    expected = [f"{event} {i}" for i in items for event in ("playing", "ended")]
    warm = False
    started = elapsed = 0
    durations = []
    send("play " + items[1])
    for line in lines(proc, deadline):
        if line.startswith(("stream_fault", "fail ")):
            raise RuntimeError("stream fault or clip preparation failure")
        if m := re.fullmatch(r"rkplay status=(-?\d+) frames=\d+ skipped=\d+ long=\d+ seconds=(-?\d+\.\d+)", line):
            if int(m[1]):
                raise RuntimeError(f"player status={m[1]}")
            durations.append(float(m[2]))
        elif re.fullmatch(r"prep 2 dir=1 warm=2 ready_ms=\d+ wait_ms=\d+", line):
            warm = True
            print(line, flush=True)
        elif re.fullmatch(r"(playing|ended) \d+", line):
            if not expected or line != expected.pop(0):
                raise RuntimeError("unexpected playback order")
            print(line, flush=True)
            event, serial = line.split()
            i = int(serial)
            if event == "playing":
                if i == 2:
                    started = time.monotonic()
                if i < 3:
                    send("warm " + items[i + 1])
            elif i < 3:
                if i == 2:
                    elapsed = time.monotonic() - started
                send("play " + items[i + 1])
            else:
                send("quit")
    rc = proc.wait(timeout=max(0, deadline - time.monotonic()))
    if rc:
        raise RuntimeError(f"player exit={rc}")
    if expected or not warm:
        raise RuntimeError(f"incomplete playback, warm={warm}")
    if elapsed < 20 or len(durations) < 2 or durations[1] < 20:
        raise RuntimeError("second clip shorter than 20 seconds")
    return elapsed, durations[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", type=Path, default=Path("/opt/slint_os/rkplay_session.sh"))
    args = parser.parse_args()
    if any(not p.is_file() or not p.stat().st_size for p in TRACKS.values()) or (
            TRACKS["/sound.m4a"].stat().st_size <= CUT):
        raise RuntimeError("missing or undersized clips")
    command = ["/usr/bin/unshare", "--mount", "--propagation", "private",
               str(args.session.resolve(strict=True)), "0", "feed"]
    with Loopback(("127.0.0.1", 0), Media) as server:
        server.lock = threading.Lock()
        server.audio_requests = 0
        server.cut_sent = server.resumed = False
        thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
        thread.start()
        try:
            with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, bufsize=0) as proc:
                try:
                    elapsed, presented = exercise(proc, server.server_port)
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=1)
                        except subprocess.TimeoutExpired:
                            proc.kill()
        finally:
            server.shutdown()
            thread.join()
        if not server.cut_sent or not server.resumed:
            raise RuntimeError(f"cut={server.cut_sent} exact_resume={server.resumed}")
        print(f"PASS resume={CUT} audio_requests={server.audio_requests} "
              f"elapsed={elapsed:.3f}s presented={presented:.3f}s")


if __name__ == "__main__":
    try:
        main()
    except (TimeoutError, subprocess.TimeoutExpired):
        raise SystemExit("FAIL timeout") from None
    except RuntimeError as exc:
        raise SystemExit(f"FAIL {exc}") from None
    except OSError as exc:
        raise SystemExit(f"FAIL OS error={exc.errno}") from None
