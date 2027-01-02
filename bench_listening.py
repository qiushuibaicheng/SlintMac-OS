"""Silent, offline listening benchmark. A clock by default, or --decoder to
exercise tagged silence through the actual isolated player with null output.

On the box, stop the desktop with a restart guard and use its display backend:
    SLINT_BACKEND=linuxkms-software SLINT_BACKEND_LINUXFB=1 \
      timeout 30 python3 -B bench_listening.py --seconds 8
    python3 -B bench_listening.py --dry-run --seconds 3

With --kms, use FX op=13 (panel) or TV music vblank statistics for the record and lyrics.
TV runs should inherit launcher.display_env() through launcher.run_desktop().
--wall coast exercises the standalone compositor without video decoding.
Slint refresh_lazy counts only base UI repaints. Ignore the
first FPS sample at scene boundaries. Timer gaps measure UI responsiveness.
Dry runs exercise Panel and its artwork worker without opening a display.
"""
import argparse
from dataclasses import replace
from datetime import timedelta
import math
import os
from pathlib import Path
import signal
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

sys.dont_write_bytecode = True
import music_panel
from music_art import Art
from music_player import Snapshot
from music_theme import theme


TICK_MS = 16  # main.UI_POLL_MS, without importing the desktop
ARTIST = "演示封面"
TITLES = ("海风照相馆", "星轨俱乐部", "白色浮标", "玻璃植物园", "第七座灯塔", "蓝色信箱")
TRACKS = tuple(f"{ARTIST} - {name}" for name in TITLES)
LINES = ("观测站的小窗刚刚推开", "云层又薄了一点", "右边的浮标亮了两次",
         "相机记录下第一道光", "小艇绕过了堤岸", "远处的塔尖渐渐清晰",
         "海面还有一小片雾", "白色的帆从雾里露出来", "风向标转了半圈")


class SilentClock:
    """Match the 250 ms position and 50 ms meter cadence in music_player."""
    meter = False

    def snapshot(self):
        return self.current

    def set_meter(self, enabled):
        self.meter = enabled

    def start(self, index, art, solo=False):
        self.sample = -1
        self.current = Snapshot(tracks=(TRACKS[index],) if solo else TRACKS, index=0 if solo else index, art=art, remote=True,
                                state="playing", duration=205., next_index=index + 1)

    def advance(self, elapsed):
        sample = int(elapsed * 20)
        if sample != self.sample:
            self.sample = sample
            level = .52 + .26 * math.sin(sample * .37) + .15 * math.sin(sample * 1.1)
            self.current = replace(self.current, position=36. + (sample // 5) * .25,
                                   level=level if self.meter else 0.)


class Decoder:
    """Private seekable FLAC with artwork and LRC. Never open Inbox or speakers."""
    def __init__(self, seconds):
        import contextlib
        import subprocess
        import tempfile
        import music_player as music
        import music_art, music_catalog, lx_personal, launcher

        self.stack = stack = contextlib.ExitStack()
        file = stack.enter_context(tempfile.TemporaryFile(dir="/run"))
        text = "\n".join(f"[{i//60:02}:{i%60:02}.00]{LINES[i%len(LINES)]}" for i in range(seconds+6))
        subprocess.run(["ffmpeg","-nostdin","-loglevel","error","-threads","1","-f","lavfi",
            "-i","anullsrc=r=44100:cl=stereo","-f","rawvideo","-pix_fmt","rgb24","-s","768x768",
            "-i","pipe:0","-map","0:a","-map","1:v","-c:a","flac","-t",str(seconds+6),
            "-c:v","png","-threads:v","1","-disposition:v","attached_pic","-metadata","lyrics="+text,
            "-metadata","artist="+ARTIST,"-metadata","title="+TITLES[0],"-f","flac","-y",f"/proc/self/fd/{file.fileno()}"],
            input=theme(TITLES[0], ARTIST).cover, pass_fds=(file.fileno(),), timeout=6, check=True)
        file.flush()
        command = music._command

        @contextlib.contextmanager
        def media(track, cancelled):
            with open(f"/proc/self/fd/{file.fileno()}","rb") as f:
                yield f.fileno(),"flac"

        def muted(*args):
            cmd = ["--ao=null" if x == "--ao=alsa" else x for x in command(*args)
                   if not x.startswith("--audio-device=")]
            if [x for x in cmd if x.startswith("--ao=")] != ["--ao=null"]:
                raise RuntimeError("expected null audio")
            return cmd

        for obj,field,value in (
            (music,"_command",muted),(music,"_media",media),(lx_personal,"active",lambda:None),
            (music_catalog,"saved",lambda:()),(music_art,"companions",lambda art,*a:art),
            (launcher.bt_audio,"alsa_config",lambda:"")):
            stack.enter_context(patch.object(obj,field,value))
        self.player = music.MusicPlayer(0,True)
        self.snapshot = self.player.snapshot
        self.set_meter = self.player.set_meter
        self.seek = self.player.seek
        self.tracks = (music._Track(TRACKS[0]+".flac",(0,)),)

    def start(self, index, art, solo):
        self.player.play_results(self.tracks,0)

    def advance(self, elapsed):
        pass

    def close(self):
        self.player.close(wait=True)
        self.stack.close()


def scenes(args):
    # Feed actual RGB covers through Panel's asynchronous palette extraction.
    for index, kind in enumerate(("lyrics", "plain")):
        if args.scene == "solo" and kind == "plain":
            kind = "solo"
        if args.scene not in ("both", kind):
            continue
        number = index + 1 if args.cover == "auto" else int(args.cover)
        cover = theme(TITLES[number - 1], ARTIST).cover
        lines = tuple((33. + i, LINES[i % len(LINES)]) for i in range(args.seconds + 7))
        yield kind, number, index, Art(TITLES[index], ARTIST, cover, lines if index == 0 else ())


def rss():
    try:
        fields = Path("/proc/self/status").read_text().split("VmRSS:", 1)[1].split()
        return f"{int(fields[0]) / 1024:.1f}"
    except (OSError, ValueError, IndexError):
        return "na"


def stats(label, values):
    ordered = sorted(values)
    if not ordered:
        return f"{label}_ms=na"
    p95 = ordered[math.ceil(len(ordered) * .95) - 1]
    return f"{label}_p95_ms={p95:.2f} {label}_max_ms={ordered[-1]:.2f}"


class Run:
    def __init__(self, args, ui, slint):
        self.ui = ui
        self.kms = args.kms
        self.seconds = args.seconds
        self.remaining = iter(list(scenes(args)))  # draw before measuring
        self.clock = Decoder(args.seconds) if args.decoder else SilentClock()
        with patch.object(music_panel, "MusicPlayer", return_value=self.clock):
            self.panel = music_panel.Panel(ui, slint)
        ui.active_tab = 3
        ui.light_mode, ui.brightness = False, 100
        ui.motion = ui.music_open = ui.song_scene = True
        ui.wall_style = 1 if args.wall == "coast" else 0
        ui.plane_ready = ui.stage_ready = False
        self.started = None
        self.status = 0

    def begin(self, scene):
        self.kind, number, index, art = scene
        self.clock.start(index, art,self.kind=='solo')
        self.panel.next_poll = 0
        self.gaps, self.costs = [], []
        self.last_line = self.cover_ms = None
        self.changes = 0
        self.mv_lines = set()
        print(f"begin scene={self.kind} cover={number} seconds={self.seconds}", flush=True)
        self.cpu = time.process_time()
        self.last = self.started = time.monotonic()

    def report(self, elapsed):
        cpu = (time.process_time() - self.cpu) * 100 / elapsed
        lyrics = self.kind == "lyrics"
        ok = (self.cover_ms is not None and self.ui.song_playing and self.ui.song_progress > 0
              and self.ui.song_show_lines == lyrics and (self.changes > 0) == lyrics)
        if self.kms:
            ok = ok and self.ui.song_disc and self.ui.song_masks == lyrics
            if lyrics:
                expected = min(36, max(1, self.seconds - 4))
                print(f"mv_lines={len(self.mv_lines)} expected_min={expected}",flush=True)
                ok = ok and len(self.mv_lines) >= expected
        if isinstance(self.clock, Decoder):
            s = self.clock.snapshot()
            tagged = bool(s.art and s.art.cover and len(s.art.lyrics) >= self.seconds)
            print(f"decoder state={s.state} tagged={int(tagged)} position={s.position:.2f} duration={s.duration:.1f}", flush=True)
            ok = ok and tagged
        if not ok:
            self.status = 1
        print(f"end scene={self.kind} ok={int(ok)} elapsed_s={elapsed:.2f} "
              f"cover_ready_ms={self.cover_ms} line_changes={self.changes} "
              f"ticks={len(self.gaps)} updates={len(self.costs)} "
              f"{stats('gap', self.gaps)} {stats('panel', self.costs)} "
              f"process_cpu_pct={cpu:.1f} rss_mib={rss()}", flush=True)

    def tick(self):
        now = time.monotonic()
        if self.started is not None:
            self.gaps.append((now - self.last) * 1000)
            if now - self.started >= self.seconds:
                self.report(now - self.started)
                self.started = None
        if self.started is None:
            scene = next(self.remaining, None)
            if scene is None:
                return False
            self.begin(scene)
            now = self.started
        self.last = now
        self.clock.advance(now - self.started)
        old = self.panel.previous
        before = time.perf_counter()
        self.panel.poll(now)
        if self.kms and self.ui.song_mv_active and self.panel._record.line:
            self.mv_lines.add(self.panel._record.line[1])
        if self.panel.previous is not old:
            self.costs.append((time.perf_counter() - before) * 1000)
            line = self.ui.song_lyric
            if self.last_line is not None and line != self.last_line:
                self.changes += 1
            self.last_line = line
        if self.cover_ms is None and self.ui.song_embedded:
            self.cover_ms = round((time.monotonic() - self.started) * 1000)
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--decoder",action="store_true",help="play generated tagged silence to null, lyrics scene only")
    parser.add_argument("--scene", choices=("both", "lyrics", "plain","solo"), default="both")
    parser.add_argument("--cover", choices=("auto", "1", "2"), default="auto")
    parser.add_argument("--seconds", type=int, default=8, help="seconds per scene (2 to 120)")
    parser.add_argument("--dry-run", action="store_true", help="no display, no renderer measurements")
    parser.add_argument("--kms", action="store_true", help="use RK3528 overlay (requires exclusive display)")
    parser.add_argument("--wall", choices=("coast", "anime"),default="anime")
    parser.add_argument("--brightness", type=int, default=58, choices=range(20,101), metavar="20-100")
    args = parser.parse_args()
    if args.decoder:
        if args.scene not in ("both","lyrics"):
            parser.error("--decoder only supports the lyrics scene")
        args.scene="lyrics"
    if args.kms and args.dry_run:
        parser.error("--kms requires the actual display")
    if not 2 <= args.seconds <= 120:
        parser.error("--seconds must be between 2 and 120")

    if args.dry_run:
        class Image:
            load_from_array = staticmethod(lambda pixels: pixels)

        print("dry-run: no renderer or FPS data", flush=True)
        ui = SimpleNamespace(volume=60, muted=False, song_adding=False)
        run = Run(args, ui, SimpleNamespace(Image=Image, ListModel=list, Color=str))
        while run.tick():
            time.sleep(TICK_MS / 1000)
        if args.decoder:
            run.clock.close()
        return run.status

    if hasattr(signal, "alarm"):
        signal.alarm(args.seconds * (2 if args.scene == "both" else 1) + 12)
    os.environ["SLINT_DEBUG_PERFORMANCE"] = "refresh_lazy,console"
    os.environ.setdefault("SLINT_SCALE_FACTOR", "1.8")
    import slint

    source = Path(__file__).resolve().with_name("app.slint")
    ui = slint.load_file(str(source), style="cupertino-dark").SlintOS()
    ui.tv_mode = bool(os.environ.get("SLINT_TV_SIZE"))
    run = Run(args, ui, slint)

    overlay = None
    if args.kms:
        from hardware_wall import Overlay
        from desktop import _load_wall_assets
        _load_wall_assets(ui, slint)
        ui.brightness = args.brightness
        overlay = Overlay(args.brightness, effects_only=args.wall == "coast")
        ui._desk = SimpleNamespace(overlay=overlay)

    def tick():
        if overlay:
            overlay.poll(False,args.brightness)
            if overlay.failed:
                overlay.close()
                if args.decoder:
                    run.clock.close()
                os._exit(2)
            if overlay.ready and not ui.stage_ready:
                ui.plane_ready = overlay.video
                ui.stage_ready = True
        if not run.tick():
            run.panel._record.stop(ui)
            if overlay:
                overlay.close()
            if args.decoder:
                run.clock.close()
            os._exit(run.status)  # KMS cannot re-enter the Python loop on shutdown

    tick()
    timer = slint.Timer()
    timer.start(slint.TimerMode.Repeated, timedelta(milliseconds=TICK_MS), tick)
    ui.run()
    return 1  # closed before finishing


if __name__ == "__main__":
    sys.exit(main())
