"""Exercise next-up editing with silent in-memory sessions and no network."""
import contextlib
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import music_catalog
import music_library
import music_online
import music_player as music
from test_music_player import FakeSession, ONE, TWO, THREE


class NextUp(unittest.TestCase):
    def setUp(self):
        self.sessions = []
        self.player = music.MusicPlayer()
        self.enterContext(patch.object(music, "_player", self.spawn))
        self.enterContext(patch.object(music_catalog, "saved", return_value=()))
        self.addCleanup(self.player.close, wait=True)

    @contextlib.contextmanager
    def spawn(self, track, volume, start, cancelled):
        session = FakeSession(track, volume, start)
        self.sessions.append(session)
        try:
            yield session
        finally:
            session.closed = True

    def wait(self, check):
        end = time.monotonic() + 2
        while time.monotonic() < end:
            state = self.player.snapshot()
            if check(state):
                return state
            time.sleep(.005)
        self.fail(f"Timed out: {self.player.snapshot()}")

    def start(self, tracks=(ONE,TWO), index=0, mode="order"):
        self.player.set_mode(mode)
        self.player.play_results(tracks, index)
        return self.wait(lambda s: s.state == "playing")

    def finish(self):
        old = self.sessions[-1]
        with self.player._cv:
            old.eof = True
            self.player._cv.notify()
        return self.wait(lambda s: old.closed and s.state in ("playing", "stopped"))

    def test_pause_queue_immutability_and_background_index(self):
        p = self.player
        old = self.start()
        p.toggle()
        p.seek(15)
        self.wait(lambda s: s.state == "paused" and s.position == 15)
        entered, release = threading.Event(), threading.Event()
        original = music_catalog.Directory

        def build(names):
            self.assertIsNot(threading.current_thread(), threading.main_thread())
            entered.set()
            release.wait(2)
            return original(names, ())

        with patch.object(music_catalog, "Directory", side_effect=build) as index:
            try:
                self.assertTrue(p.play_next(THREE))
                self.assertTrue(entered.wait(1))
                self.assertEqual(old.tracks, (ONE.title,TWO.title))
                self.assertEqual(p.linked_tracks(old.directory), ())
                self.assertEqual(p.linked_tracks(None), ())
                self.assertTrue(p.play_next(THREE))
                self.assertEqual(p.snapshot().order, (0,2,1))
                self.assertFalse(p.play_next(ONE))
            finally:
                release.set()
            s = self.wait(lambda s: s.directory is not None)
            index.assert_called_once()
        self.assertEqual(p.linked_tracks(s.directory), (ONE,TWO,THREE))
        self.assertEqual(s.directory.local.search(THREE.title), (2,))
        self.assertEqual((s.state, s.position, s.index, s.next_index), ("paused",15,0,2))
        self.assertEqual(len(self.sessions), 1)
        self.assertFalse(self.sessions[0].closed)
        p.next()
        self.wait(lambda s: s.index == 2 and s.state == "playing")
        self.assertEqual(self.finish().index, 1)
        self.assertEqual(self.finish().state, "stopped")

    def test_newest_first_then_single_repeat(self):
        self.start(mode="one")
        p = self.player
        self.assertTrue(p.play_next(TWO))
        self.assertTrue(p.play_next(THREE))
        self.assertEqual(p.snapshot().next_index, 2)
        p.output_changed()
        self.wait(lambda s: s.state == "playing")
        self.assertEqual(self.finish().index, 2)
        self.assertEqual(self.finish().index, 1)
        self.assertEqual(self.finish().index, 1)
        self.assertEqual(p.snapshot().mode, "one")

    def test_shuffle_across_round_boundary_and_previous(self):
        self.start(mode="shuffle")
        s = self.finish()
        p = self.player
        self.assertTrue(p.play_next(THREE))
        self.assertEqual(p.snapshot().order, (*s.order,2))
        self.assertEqual(self.finish().index, 2)
        self.assertNotEqual(p.snapshot().next_index, 2)
        self.assertTrue(p.play_next(ONE))
        self.assertEqual(self.finish().index, 0)
        p.previous()
        s = self.wait(lambda s: s.state == "playing")
        self.assertEqual((s.index, s.next_index), (2,0))
        self.assertEqual(set(s.order), {0,1,2})

    def test_full_queue_allows_promotion_only(self):
        p = self.player
        self.assertFalse(p.play_next(ONE))
        self.start(index=1, mode="repeat")
        self.assertFalse(p.play_next("https://example.invalid/song"))
        with patch.object(music, "LIMIT", 2):
            self.assertFalse(p.play_next(THREE))
            self.assertTrue(p.play_next(ONE))
        self.assertEqual(p.snapshot().order, (1,0))
        self.assertEqual(self.finish().index, 0)
        self.assertEqual(self.finish().index, 1)
        p.stop()
        self.assertFalse(p.play_next(TWO))

    def test_resolver_runs_at_transition_and_supplies_real_art_format(self):
        p = self.player
        self.start((ONE,))
        deferred = music_online.Deferred("test", "mp3", "https://example.invalid/list", "",
                                         None, "local", "1", None)
        resolved = music_library.Track("test", "https://example.invalid/file.flac", "flac")
        with patch.object(music_online.Deferred,"resolve",return_value=resolved) as resolve, \
                patch.object(music.os,"memfd_create",create=True), \
                patch("music_stream.Transfer") as transfer:
            transfer.return_value.__enter__.return_value = SimpleNamespace(ext="flac")
            self.assertTrue(p.play_next(deferred))
            self.assertEqual(p.snapshot().next_index, 1)
            resolve.assert_not_called()
            self.assertEqual(self.finish().index, 1)
            resolve.assert_called_once()
            self.assertEqual(self.sessions[-1].ext, "flac")


if __name__ == "__main__":
    unittest.main()
