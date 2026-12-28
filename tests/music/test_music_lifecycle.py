"""Fault injections for player ownership and idle polling. No media or child processes."""
import contextlib
import io
import os
import threading
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import music_player as music
import music_stream
from test_music_player import FakeSession, ONE


class Lifecycle(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "linux", "Target uses Linux pollable pipes")
    def test_cancel_when_decoder_keeps_full_pipe_open(self):
        transfer = music_stream.Transfer(SimpleNamespace(ext="wav"), lambda: False)
        transfer.size = 2 << 20
        transfer.done.set()
        source = io.BytesIO(bytes(transfer.size))
        r, w = os.pipe()
        with os.fdopen(r, "rb", buffering=0) as stalled:
            output = os.fdopen(w, "wb", buffering=0)
            thread = threading.Thread(target=transfer._feed, args=(output,source), daemon=True)
            thread.start()
            self.assertTrue(music_stream.select.select([stalled], [], [], 2)[0])
            transfer.stop.set()
            thread.join(.4)
            self.assertFalse(thread.is_alive())
            self.assertTrue(output.closed and source.closed)

    def test_decoder_reaped_even_if_media_cleanup_fails_before_first_frame(self):
        @contextlib.contextmanager
        def bad_media(*args):
            yield 24, "wav"
            raise OSError("reader cleanup")

        channel, peer = MagicMock(), MagicMock()
        peer.fileno.return_value = 32
        launcher = SimpleNamespace(video_audio=lambda: contextlib.nullcontext({"env": {}}))
        with patch.dict(sys.modules, launcher=launcher), \
                patch.object(music.socket, "socketpair", return_value=(channel, peer)), \
                patch.object(music, "_media", bad_media), \
                patch.object(music.subprocess, "Popen") as spawn, \
                patch.object(music.os, "dup", return_value=42), \
                patch.object(music.os, "close") as close:
            proc = spawn.return_value
            proc.wait.side_effect = [music.subprocess.TimeoutExpired("test", .25), 0]
            with self.assertRaisesRegex(OSError, "reader cleanup"), music._player(ONE, 0, 0):
                self.fail("bad media should never reach the playback loop")
            proc.kill.assert_called_once()
            self.assertEqual(proc.wait.call_count, 2)
            close.assert_called_once_with(42)

    def drive(self, duration, mirror="", steps=1):
        # Run a bounded number of worker iterations without sleeping.
        p = music.MusicPlayer()
        self.addCleanup(p.close)
        p._tracks = tuple(SimpleNamespace(title=str(i), mirror=mirror) for i in range(2))
        p.set_order()
        p.play(0)
        session = FakeSession(p._tracks[0], 0, 12.)
        session.duration = duration
        intervals = []

        def wait(seconds):
            intervals.append(seconds)
            if len(intervals) >= steps:
                p.stop()

        with patch.object(p._cv, "wait", side_effect=wait):
            p._drive(p._serial, session)
        return p, intervals

    def test_unknown_duration_is_not_always_near_eof(self):
        _, normal = self.drive(100.)
        _, unknown = self.drive(0.)
        _, ending = self.drive(12.3)
        self.assertEqual(unknown, normal)
        self.assertLess(ending[0], normal[0])

    def test_failed_preload_released_once_without_retries(self):
        for error in (None, OSError("close failed")):
            warm = MagicMock(error="unavailable")
            warm.__exit__.side_effect = error
            def transfer(track, cancelled):
                warm.track = track
                warm.__enter__.return_value = warm
                return warm

            with self.subTest(error=error), patch.object(music_stream, "Transfer", side_effect=transfer) as start:
                p, intervals = self.drive(100., "fixture", 8)
                self.assertEqual(len(intervals), 8)
                start.assert_called_once()
                warm.__exit__.assert_called_once()
                self.assertIsNone(p._warm)


if __name__ == "__main__":
    unittest.main()
