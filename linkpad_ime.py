"""Session-local composition. The worker never sends input to Windows."""
from collections import deque
import socket
import threading


class Composition:
    def __init__(self, factory=None, *, height=0):
        self._factory = factory
        self.reader, self._wake = socket.socketpair()
        self.reader.setblocking(False)
        self._wake.setblocking(False)
        self._condition = threading.Condition()
        self._job = self._result = None
        self._closed = self.failed = False
        self.generation = 0
        self.height = height
        self.night = False
        self.strip = None
        self.deferred = deque()
        self.clear()
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def _worker(self):
        dictionary = None
        try:
            if self._factory is None:
                from rime_engine import KeyboardDictionary
                self._factory = KeyboardDictionary
            from linkpad_bar import candidate_strip
            dictionary = self._factory()
            if not dictionary.available:
                raise ValueError("index")
            if self.height:
                # Prime the font and the empty-state hint as the keyboard opens.
                candidate_strip(self.height, 0, "a", [], 0)
            while True:
                with self._condition:
                    self._condition.wait_for(lambda: self._job or self._closed)
                    if self._closed:
                        return
                    generation, height, raw, page, night = self._job
                    self._job = None
                words = dictionary.lookup(raw)
                if not dictionary.available:
                    raise ValueError("index")
                if generation == self.generation:
                    self._notify((generation, words, candidate_strip(height, generation, raw, words, page, night)))
        except Exception:
            # No exception text or input in logs. Keep the English keyboard usable.
            self._notify(False)
        finally:
            if dictionary is not None:
                dictionary.close()

    def _notify(self, value):
        with self._condition:
            if self._closed:
                return
            self._result = value
            try:
                self._wake.send(b"!")
            except BlockingIOError:
                pass  # Already readable. The most recent result replaces any older one.

    def close(self):
        with self._condition:
            self._closed = True
            self._job = self._result = None
            self._condition.notify()
        self.reader.close()
        self._wake.close()
        self._thread.join(timeout=.25)

    def clear(self):
        self.deferred.clear()
        self._update("")

    def set_skin(self, night):
        if night != self.night:
            self.night = night
            if self.raw:
                self._update(self.raw, self.page)

    def _update(self, raw, page=0):
        self.generation += 1
        self.raw, self.page = raw, page
        self.strip = self.words = None
        with self._condition:
            self._job = (self.generation, self.height, raw, page, self.night) if raw else None
            if self._result is not False:
                self._result = None
            if raw:
                self._condition.notify()

    def poll(self):
        with self._condition:
            self.reader.recv(4096)
            result, self._result = self._result, None
        if result is False:
            self.failed = True
            self.clear()
            return []
        if result is None or result[0] != self.generation:
            return []
        _, self.words, self.strip = result
        out = []
        waiting, self.deferred = self.deferred, deque()
        for message in waiting:
            out.extend(self.feed(message))
        return out

    def _commit(self, text):
        self._update("")
        return [{"t": "text", "text": text}]

    def feed(self, message):
        """Return only committed text or ordinary host keys, in typing order."""
        kind = message["t"]
        if kind == "ime":
            if message.get("generation") != self.generation or not self.strip:
                return []
            choice = message["choice"]
            if choice == "clear":
                self.clear()
            elif choice in ("left", "right"):
                self._update(self.raw, self.page + (1 if choice == "right" else -1))
            elif choice.isdecimal() and int(choice) < len(self.words):
                return self._commit(self.words[int(choice)])
            return []
        key, char = message.get("key"), message.get("text", "")
        if key == "esc" and self.raw:
            self.clear()
            return []
        if self.deferred:
            # If Space beat the dictionary, never let the next word overtake it.
            if len(self.deferred) < 32:
                self.deferred.append(message)
            else:
                self.clear()
            return []
        if len(char) == 1 and ("a" <= char <= "z" or char == "'" and self.raw):
            if len(self.raw) < 32:
                self._update(self.raw + char)
            return []
        if not self.raw:
            return [message]
        if key == "backspace":
            self._update(self.raw[:-1])
        elif key == "enter":
            return self._commit(self.raw)
        elif key == "space" or char:
            if self.words is None:
                self.deferred.append(message)
            elif self.words:
                return self._commit(self.words[self.strip[2]] + char)
            # An incomplete syllable stays editable. Never send a partial word.
        else:
            self.clear()
            return [message]
        return []
