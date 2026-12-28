"""Offline next() to mock media open, excluding transport, decode and output.

Run with python -B bench_music_upcoming.py --steps 5 --delay-ms 300
Both trials use the same queue and shuffle seed. A synthetic resolver is
allowed to finish before a warm skip, so this measures a cache hit.
"""
import argparse
from contextlib import ExitStack
from dataclasses import replace
import random
from statistics import median
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

import lx_dispatch as lx
import music_catalog
import music_library as lib
import music_player as music
from test_music_player import FakeSession


def trial(mode, warm, steps, delay, position):
    item = SimpleNamespace(enabled=True, platforms=("kw",))
    catalog = SimpleNamespace(resolver=item, tracks=())
    queue = [lx.choice(catalog, "kw", ("Fixture", str(i), "", 100), i, ())
             for i in range(1, steps + 2)]
    player = music.MusicPlayer()
    opened, resolved, expected, times = [], [], [], []

    def reference(track):
        key = track.record.song_id
        return lib.RemoteTrack(track.title, "https://fixture.invalid/" + key,
                               item=item, platform="kw", song_id=key)

    def resolve(track, cancelled):
        sleep(delay)
        if cancelled():
            raise lib.LibraryError("cancelled")
        resolved.append(track.record.song_id)
        return reference(track)

    def open_track(track, serial, start, volume):
        opened.append((monotonic(), track.song_id))
        player._drive(serial, FakeSession(track, volume, start))

    def wait(predicate, description):
        deadline = monotonic() + delay + 2
        while not predicate():
            if monotonic() >= deadline or player.snapshot().state == "error":
                raise RuntimeError(f"{mode} warm={warm} failed at {description}")
            sleep(.002)

    with ExitStack() as stack:
        for obj, name, fn in (
                (music, "random", random.Random(23)),
                (music_catalog, "saved", lambda: ()),
                (lx.lx_personal, "active", lambda: item),
                (lx.Choice, "resolve", resolve),
                (player, "_start_art", lambda *_: None),
                (player, "_play_track", open_track)):
            stack.enter_context(patch.object(obj, name, fn))
        scripts = stack.enter_context(patch.object(lx.lx_host, "run", side_effect=AssertionError))
        dns = stack.enter_context(patch.object(lib, "_resolve", side_effect=AssertionError))
        if not warm:
            player._prepare_reference = lambda *_: None
        stack.callback(player.close, wait=True)
        queue[0] = replace(queue[0], initial=reference(queue[0]))
        player.set_mode(mode)
        player.play_results(queue, 0)
        wait(lambda: player.snapshot().state == "playing", "initial open")
        for n in range(1, steps + 1):
            player.seek(position)
            wait(lambda: player.snapshot().position == position, "seek")
            index = player.snapshot().next_index
            if index < 0:
                raise AssertionError("missing successor")
            expected.append(queue[index].record.song_id)
            if warm:
                wait(lambda: len(resolved) >= n, "advance resolution")
            if len(opened) != n or len(resolved) != n - 1 + int(warm):
                raise AssertionError("unexpected early open or resolution count")
            tap = monotonic()
            player.next()
            wait(lambda: player.snapshot().state == "playing", "next open")
            when, actual = opened[-1]
            if (when < tap or len(opened) != n + 1 or resolved != expected or
                    actual != expected[-1] or player.snapshot().index != index):
                raise AssertionError("wrong successor, early open or duplicate resolution")
            times.append((when - tap) * 1000)
        scripts.assert_not_called()
        dns.assert_not_called()
    print(f"mode={mode} warm={int(warm)} planned_matches={steps}/{steps} "
          f"early_opens=0 resolves={len(resolved)} median_ms={median(times):.3f} "
          f"max_ms={max(times):.3f}", flush=True)
    return expected


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--steps", type=int, default=5)
    parser.add_argument("--delay-ms", type=int, default=300)
    parser.add_argument("--position", type=int, default=85, help="seconds into a 100-second fixture")
    args = parser.parse_args()
    if not (1 <= args.steps <= 999 and 0 <= args.delay_ms <= 10000 and 1 <= args.position < 100):
        parser.error("expected 1..999 steps, 0..10000 ms delay and 1..99 s position")
    print(f"offline next_to_mock_open delay_ms={args.delay_ms} position_s={args.position}")
    for mode in ("order", "shuffle"):
        samples = [trial(mode, warm, args.steps, args.delay_ms / 1000, args.position)
                   for warm in (False, True)]
        if samples[0] != samples[1]:
            raise AssertionError("prefetch changed the queue order")
