"""RK3528 local audio lifecycle probe. Synthetic silence only, no sound output.

Run with .venv/bin/python -B bench_music_soak.py --tracks 40 --seconds 12.
Report IPC counts, process-scoped CPU and memory, and open descriptors. Never
open the user's Inbox or change system volume, Bluetooth, or desktop settings.
"""
import argparse
import contextlib
import gc
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
import wave

import launcher
import music_player as music
import lx_personal
import music_catalog
import music_art
import music_panel


def resources():
    status = Path("/proc/self/status").read_text().splitlines()
    rss = int(next(s for s in status if s.startswith("VmRSS:")).split()[1])
    return rss, len(os.listdir("/proc/self/fd")), threading.active_count()


def cpu(pid):
    st = Path("/proc", str(pid), "stat").read_text().split()
    return (int(st[13]) + int(st[14])) / os.sysconf("SC_CLK_TCK")


def measure(count, seconds, lx=False, background=False):
    if not sys.platform.startswith("linux") or os.getuid() != 0:
        raise SystemExit("Use the box's normal isolated player launcher.")
    command, send, step = music._command, music._Session._send, music._Session.step
    totals = [0, 0]
    sessions = []
    short = False

    def muted(*args):
        args = ["--ao=null" if x == "--ao=alsa" else x for x in command(*args)
                if not x.startswith("--audio-device=")]
        if [x for x in args if x.startswith("--ao=")] != ["--ao=null"]:
            raise RuntimeError("Refusing real audio output")
        return args

    def trace(self, *args, **kw):
        if args == ("get_property", "af-metadata/meter"):
            totals[0] += 1
        send(self, *args, **kw)

    def trace_step(self, *args):
        totals[1] += 1
        if not sessions or self.proc is not sessions[-1]:
            if sessions and sessions[-1].poll() is None:
                raise RuntimeError("Previous decoder still alive")
            sessions[:] = [self.proc]
        step(self, *args)

    with contextlib.ExitStack() as stack:
        def silence(duration):
            f = stack.enter_context(tempfile.TemporaryFile(dir="/run"))
            with wave.open(f, "wb") as w:
                w.setparams((2, 2, 44100, 0, "NONE", "NONE"))
                for _ in range(int(duration * 4)):
                    w.writeframesraw(bytes(44100))
            f.flush()
            return f.fileno()

        long_fd, short_fd = silence(3*seconds+10), silence(1)

        @contextlib.contextmanager
        def media(track, cancelled):
            source = short_fd if short else long_fd
            with open(f"/proc/self/fd/{source}", "rb") as stream:
                yield stream.fileno(), "wav"

        script = None
        callbacks = []
        if lx:
            from test_lx_runtime import SCRIPT
            script = SimpleNamespace(platforms=("local",),code=SCRIPT)
            original_run = lx_personal.run
            def monitored(*args):
                t = time.monotonic()
                reply = original_run(*args)
                if reply.get("lyric",{}).get("lyric","").startswith("[00:00.01]Probe"):
                    callbacks.append(round((time.monotonic()-t)*1000))
                return reply
            stack.enter_context(patch.object(lx_personal,"run",monitored))
        tracks = tuple(music._Track(f"Probe {i}.wav", (i,)) for i in range(count))
        for obj, field, value in (
            (music, "_scan", lambda: tracks), (music, "_media", media),
            (music, "_command", muted), (music._Session, "_send", trace),
            (music._Session, "step", trace_step), (music_catalog, "saved", lambda: ()),
            (lx_personal,"active",lambda: script),
            (music_art, "enrich", lambda art, *a, **kw: art),
            (launcher.bt_audio, "alsa_config", lambda: ""),
        ):
            stack.enter_context(patch.object(obj, field, value))
        ui = SimpleNamespace(volume=0, muted=True, music_open=True, song_adding=False,
                             song_offset=0, motion=True)
        panel = music_panel.Panel(ui, SimpleNamespace(ListModel=list, Image=object))
        p = panel.player
        stack.callback(p.close, wait=True)

        def wait(check, limit=5):
            deadline = time.monotonic() + limit
            while True:
                panel.poll(time.monotonic())
                snap = p.snapshot()
                if snap.state == "error" or time.monotonic() >= deadline:
                    raise RuntimeError((snap.state, snap.index, 'probe timeout or error'))
                if check(snap):
                    return snap
                time.sleep(.016)

        def sample(label):
            proc = sessions[-1]
            before = totals[:]
            t, idle, dec = time.monotonic(), time.process_time(), cpu(proc.pid)
            wait(lambda s: time.monotonic()-t >= seconds, seconds+3)
            elapsed = time.monotonic()-t
            print(label, "peak/steps", totals[0]-before[0], totals[1]-before[1],
                  "seconds", round(elapsed, 2), "parent/decoder %core",
                  round(100*(time.process_time()-idle)/elapsed, 2),
                  round(100*(cpu(proc.pid)-dec)/elapsed, 2), flush=True)
            return totals[0]-before[0]

        # Exercise the original local queue in isolation from the combined library.
        panel.chosen = True
        panel.action("show", 0)
        wait(lambda s: len(panel.refs) == count and not s.scanning)
        panel.action("play", 0)
        wait(lambda s: s.state == "playing" and s.position > .1 and s.art is not None)
        if lx:
            wait(lambda s: s.art and s.art.lyrics)
        if background:
            # Exercise the same player and decoder while the desktop owns
            # the display. Nothing from the user's music folder is opened.
            panel.focus(False)
            wait(lambda s: s.state=="playing" and s.position>.35 and not panel._meter_requested)
            baseline = resources()
            print("background ready", baseline, flush=True)
            assert sample("hidden") == 0
            assert p.snapshot().state == "playing"
            p.close(wait=True)
            assert not p._worker.is_alive() and sessions[-1].poll() is not None
            print("background stopped", resources(), flush=True)
            return
        visible = sample("scene")
        panel.focus(False)
        wait(lambda s: not ui.music_open)
        hidden = sample("hidden")
        panel.focus(True)
        wait(lambda s: not s.scanning and ui.song_scene and not ui.song_scanning)
        resumed = sample("restored")
        assert visible and resumed
        if hasattr(p, "set_meter"):
            assert hidden == 0
        panel.focus(False)
        p.stop()
        wait(lambda s: not p._decoding and not p._extracting)
        short = True
        gc.collect()
        start = resources()
        print("Start rssKiB/fd/threads", start, flush=True)
        callbacks.clear()
        t = time.monotonic()
        p.play(0)
        for n in range(count):
            wait(lambda s: s.index == n and s.state == "playing")
            if n in (0, count-1) or (n+1) % 10 == 0:
                print("Track", n+1, resources(), flush=True)
        wait(lambda s: s.state == "stopped" and not p._decoding and not p._extracting)
        gc.collect()
        end = resources()
        print("End rssKiB/fd/threads", end, "auto playlist seconds",
              round(time.monotonic()-t, 2), flush=True)
        if lx:
            print("LX returned",len(callbacks),"of",count,"p50/ms",
                  sorted(callbacks)[len(callbacks)//2] if callbacks else "-")
            assert len(callbacks) == count
        assert end[1:] == start[1:] and sessions[-1].poll() is not None
        p.close(wait=True)
        assert not p._worker.is_alive()
        print("clean stop", resources(), flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--tracks", type=int, default=30)
    ap.add_argument("--seconds", type=int, default=10)
    ap.add_argument("--lx",action="store_true",help="Use the synthetic offline LX fixture in each song")
    ap.add_argument("--background", action="store_true",
                    help="Only silent background playback for a concurrent window or Dock probe")
    args = ap.parse_args()
    if not (2 <= args.tracks <= 1000 and 2 <= args.seconds <= 60):
        ap.error("use 2-1000 tracks and 2-60 seconds per sample")
    measure(args.tracks, args.seconds, args.lx, args.background)

