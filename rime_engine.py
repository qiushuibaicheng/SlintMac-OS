"""One local Rime worker per input context. All calls belong on the IME worker."""
import os
from pathlib import Path
import re
import select
import subprocess
import tempfile
import time

HELPER = Path(__file__).resolve().with_name("rime_query")
SCHEMA = Path("/usr/share/rime-data/build/luna_pinyin_simp.schema.yaml")


def installed():
    return (os.name == "posix" and HELPER.is_file() and os.access(HELPER, os.X_OK)
            and SCHEMA.is_file())


class Rime:
    def __init__(self):
        self.proc = self.work = None
        self.cold = True
        if not installed():
            return
        try:
            self.work = tempfile.TemporaryDirectory(prefix="slint-ime-", dir="/dev/shm")
            self.proc = subprocess.Popen(
                [str(HELPER), self.work.name], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, bufsize=0, cwd=self.work.name,
                env={"HOME": self.work.name, "LANG": "C.UTF-8", "PATH": "/usr/bin:/bin"})
        except OSError:
            self.close()

    @property
    def available(self):
        return self.proc is not None and self.proc.poll() is None

    def close(self):
        p, self.proc = self.proc, None
        if p:
            p.stdin.close()
            p.stdout.close()
            try:
                p.wait(timeout=.12)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        if self.work:
            self.work.cleanup()
            self.work = None

    def lookup(self, raw):
        if not self.available or not isinstance(raw, str):
            return []
        raw = raw.lower().replace("ü", "v").replace(" ", "'")
        if not 1 <= len(raw) <= 32 or not re.fullmatch("[a-z]+(?:'[a-z]+)*", raw):
            return []
        try:
            end = time.monotonic() + (1.6 if self.cold else .32)
            self.proc.stdin.write((raw + "\n").encode("ascii"))
            fd = self.proc.stdout.fileno()
            data = bytearray()
            while not data.endswith(b"\n"):
                if len(data) >= 4096 or not select.select([fd], [], [], max(0, end-time.monotonic()))[0]:
                    raise TimeoutError
                block = os.read(fd, 4096-len(data))
                if not block:
                    raise EOFError
                data.extend(block)
            self.cold = False
            words = data[:-1].decode("utf8").split("\t")
            return list(dict.fromkeys(w for w in words if 0 < len(w) <= 32 and
                                      all("\u3400" <= c <= "\u9fff" for c in w)))[:24]
        except (OSError, EOFError, ValueError):
            self.close()
            return []


class KeyboardDictionary:
    """Prefer whole-phrase Rime results. Retain the existing read-only fallback."""
    def __init__(self):
        self.rime = Rime()
        self.index = None
        if not self.rime.available:
            self._fallback()

    def _fallback(self):
        if self.index is None:
            from linkpad_pinyin import Pinyin
            self.index = Pinyin()
        return self.index

    @property
    def available(self):
        return self.rime.available or self._fallback().available

    def lookup(self, raw):
        return self.rime.lookup(raw) or self._fallback().lookup(raw)

    def close(self):
        self.rime.close()
        if self.index:
            self.index.close()
