"""Deterministic hand-offs with in-memory sentinels only."""
import threading
import unittest
from unittest.mock import patch

from music_upcoming import Upcoming


def live():
    return False


class UpcomingTests(unittest.TestCase):
    def setUp(self):
        self.up = Upcoming()
        self.addCleanup(self.up.plan, None, None)

    def gate(self):
        event = threading.Event()
        self.addCleanup(event.set)
        return event

    def test_identity_opaque_result_daemon_and_single_use(self):
        first, equal = [], []
        threads = []
        value = object()

        def resolve(cancelled):
            threads.append(threading.current_thread())
            return value

        self.up.plan(first, resolve)
        self.up.plan(first, resolve)
        self.assertIsNone(self.up.take(equal, live))
        self.assertIs(self.up.take(first, live), value)
        self.up.plan(first, resolve)
        self.assertIsNone(self.up.take(first, live))
        self.assertEqual(len(threads), 1)
        self.assertTrue(threads[0].daemon)
        self.assertIsNot(threads[0], threading.current_thread())
        self.up.plan(equal, lambda cancelled: 0)
        self.assertIs(self.up.take(equal, live), 0)

    def test_only_latest_queued_and_old_a_cannot_win_after_a_b_a(self):
        a, b = object(), object()
        entered, release, latest = self.gate(), self.gate(), self.gate()
        calls = []

        def old(cancelled):
            entered.set()
            release.wait(3)
            calls.append(("old", cancelled()))
            return "obsolete"

        def new(cancelled):
            calls.append(("new", cancelled()))
            latest.set()
            return "fresh"

        self.up.plan(a, old)
        self.assertTrue(entered.wait(2))
        self.up.plan(b, lambda cancelled: calls.append("intermediate"))
        self.up.plan(a, new)
        self.assertFalse(latest.is_set())
        release.set()
        self.assertTrue(latest.wait(2))
        self.assertEqual(self.up.take(a, live), "fresh")
        self.assertEqual(calls, [("old", True), ("new", False)])

    def test_queued_take_discards_unstarted_work_and_plan_none_cancels(self):
        entered, release, unwanted = self.gate(), self.gate(), self.gate()
        cancelled_checks, workers = [], []
        a, b = object(), object()

        def blocked(cancelled):
            cancelled_checks.append(cancelled)
            workers.append(threading.current_thread())
            entered.set()
            release.wait(3)

        self.up.plan(a, blocked)
        self.assertTrue(entered.wait(2))
        self.up.plan(None, None)
        self.assertTrue(cancelled_checks[0]())
        self.up.plan(b, lambda cancelled: unwanted.set())
        self.assertIsNone(self.up.take(b, live))
        release.set()
        workers[0].join(2)
        self.assertFalse(workers[0].is_alive())
        self.assertFalse(unwanted.is_set())

    def test_waiter_does_not_hold_lock_in_cancel_callback(self):
        a, b = object(), object()
        entered, release = self.gate(), self.gate()
        self.up.plan(a, lambda cancelled: "first")
        with self.up._cv:
            self.assertTrue(self.up._cv.wait_for(lambda: self.up._finished is not None, 2))
        answers = []

        def cancelled():
            entered.set()
            release.wait(3)
            return False

        waiter = threading.Thread(target=lambda: answers.append(self.up.take(a, cancelled)), daemon=True)
        waiter.start()
        self.assertTrue(entered.wait(2))
        self.up.plan(b, lambda check: "second")
        release.set()
        waiter.join(2)
        self.assertEqual(answers, [None])
        self.assertEqual(self.up.take(b, live), "second")

    def test_take_waits_for_same_inflight_request(self):
        track = object()
        waiting = self.gate()

        def resolve(cancelled):
            return "ready" if waiting.wait(2) else None

        self.up.plan(track, resolve)
        self.assertEqual(self.up.take(track, waiting.set), "ready")

    def test_cancel_timeout_and_late_completion(self):
        for cancel in (True, False):
            with self.subTest(cancel=cancel):
                up, track = Upcoming(), object()
                started, release, ended = self.gate(), self.gate(), self.gate()
                observed = []

                def resolve(cancelled):
                    started.set()
                    release.wait(3)
                    observed.append(cancelled())
                    ended.set()
                    return object()

                up.plan(track, resolve)
                self.assertTrue(started.wait(2))
                with patch.object(up, "_WAIT", .01):
                    self.assertIsNone(up.take(track, lambda: cancel))
                release.set()
                self.assertTrue(ended.wait(2))
                self.assertEqual(observed, [True])
                self.assertIsNone(up.take(track, live))

    def test_age_is_from_completion_and_expiry_does_not_retry(self):
        for age in (60., 60.01):
            track = object()
            # Use an exact origin. Adding 60 to a real uptime and subtracting
            # it again can round the deadline up to 60.00000000000001.
            with patch("music_upcoming.monotonic", return_value=128.0):
                self.up.plan(track, lambda cancelled: "value")
                with self.up._cv:
                    self.assertTrue(self.up._cv.wait_for(lambda: self.up._finished is not None, 2))
                    end = self.up._finished
            with patch("music_upcoming.monotonic", return_value=end + age):
                self.assertEqual(self.up.take(track, live), "value" if age == 60 else None)
            self.up.plan(track, lambda cancelled: "retry")
            self.assertIsNone(self.up.take(track, live))

    def test_failures_and_reset(self):
        track = object()
        with patch("music_upcoming.threading.Thread.start", side_effect=RuntimeError):
            self.up.plan(track, lambda cancelled: "unreachable")
        self.assertIsNone(self.up.take(track, live))
        self.up.plan(None, None)
        self.up.plan(track, lambda cancelled: 1 / 0)
        self.assertIsNone(self.up.take(track, live))
        self.up.plan(None, None)
        self.up.plan(track, lambda cancelled: "ok")
        self.assertEqual(self.up.take(track, live), "ok")



    def test_long_tracks_can_renew_once_without_replacing_recent_work(self):
        track=object()
        for age in (12.,75.):
            self.up.plan(None,None)
            self.up.plan(track,lambda stop:"early",age=300.,wait=21.)
            with self.up._cv:
                self.assertTrue(self.up._cv.wait_for(lambda:self.up._finished is not None,2))
                end=self.up._finished
            with patch("music_upcoming.monotonic",return_value=end+age):
                self.up.plan(track,lambda stop:"late",age=300.,wait=21.,renew=True)
                self.assertEqual(self.up.take(track,live),"late" if age>60 else "early")


if __name__ == "__main__":
    unittest.main()
