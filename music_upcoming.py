"""One speculative reference for the next selection. No media I/O here."""
import threading
from time import monotonic


class Upcoming:
    """Coalesce changes by object identity. Consume before planning the successor.

    A ticket distinguishes A -> B -> A from an uninterrupted request for A.
    One early result can be renewed near the end of a long track.
    Never start a second worker for a request already in flight.
    """

    _WAIT = 2.0
    _AGE = 60.0

    def __init__(self):
        self._cv = threading.Condition()
        self._target = self._ticket = self._running = None
        self._resolver = self._result = self._finished = None
        self._age, self._wait = self._AGE, self._WAIT

    def _discard(self):
        self._ticket = self._resolver = self._result = self._finished = None
        self._cv.notify_all()

    def plan(self, track, resolver, *, age=None, wait=None, renew=False):
        """Schedule resolver(cancelled) without waiting for any previous call."""
        with self._cv:
            if track is self._target:
                # Only the transition into the tail may request a renewal.
                # Never discard a running lookup, or retry a recent failure.
                if (not renew or self._finished is None or
                        monotonic() - self._finished <= (self._AGE if self._result is not None else 20.)):
                    return
            self._target = track
            self._discard()
            if track is None or resolver is None:
                return
            self._age = self._AGE if age is None else age
            self._wait = self._WAIT if wait is None else wait
            self._ticket = object()
            self._resolver = resolver
            if self._running is not None:
                return
            self._running = self._ticket
        try:
            threading.Thread(target=self._work, name="music-upcoming", daemon=True).start()
        except (OSError, RuntimeError):
            with self._cv:
                self._running = None
                self._discard()

    def _work(self):
        while True:
            with self._cv:
                ticket = self._running = self._ticket
                if ticket is None:
                    return
                resolve, self._resolver = self._resolver, None
            try:
                result = resolve(lambda token=ticket: self._ticket is not token)
            except Exception:
                result = None
            with self._cv:
                if ticket is self._ticket:
                    self._result = result
                    self._finished = monotonic()
                    self._running = None
                    self._cv.notify_all()
                    return
            del result, resolve

    def take(self, track, cancelled):
        """Worker only. Return an opaque result once, or None for normal fallback."""
        with self._cv:
            ticket = self._ticket
            if ticket is None or track is not self._target:
                return None
            if self._running is not None and self._running is not ticket:
                # This target hasn't started. Don't wait behind an obsolete
                # job or race the caller's normal resolution once it finishes.
                self._discard()
                return None
            deadline = monotonic() + self._wait
        while True:
            # The caller may need a player lock held by a concurrent plan().
            try:
                stop = bool(cancelled())
            except Exception:
                stop = True
            with self._cv:
                if ticket is not self._ticket:
                    return None
                now = monotonic()
                if not stop and self._finished is None and now < deadline:
                    self._cv.wait(min(.05, deadline - now))
                    continue
                value, finished, age = self._result, self._finished, self._age
                self._discard()
                if not stop and finished is not None and finished <= deadline and now - finished <= age:
                    return value
                return None
