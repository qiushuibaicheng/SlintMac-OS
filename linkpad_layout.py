"""Pre-render the common letterbox controls at install time, never user data."""
import hashlib
from functools import lru_cache
import json
from pathlib import Path
import sys
import zlib

HERE = Path(__file__).resolve().parent
STORE = HERE / "linkpad-runtime" / "layouts"
VERSION = hashlib.sha256((HERE / "linkpad_bar.py").read_bytes() +
                         Path(__file__).read_bytes()).digest()[:12]
KEYBOARD_HEIGHT = 816  # leaves an exact 1280 x 720 desktop for a 16:9 stream
MODES = ("direct", "pad")
LEVELS = ("fast", "balanced", "sharp")


def composition_height(height):
    if height == KEYBOARD_HEIGHT:
        return 80
    return min(60, max(40, height // 4))


def two_rows(height):
    return height >= 300


def keyboard_header(height, chinese):
    if height == KEYBOARD_HEIGHT:
        return 176  # Keep all five key rows stationary across language and Shift.
    return (min(68, height//5) + composition_height(height)
            if chinese and two_rows(height) else composition_height(height))


def editor_rows(height, chinese):
    if height == KEYBOARD_HEIGHT:
        return keyboard_header(height, chinese) - composition_height(height)
    return (min(68, height//5) if chinese and two_rows(height) else composition_height(height))


def name(height, mode, quality, keyboard, control, shift, chinese=False, night=False):
    if keyboard and control and height == KEYBOARD_HEIGHT:
        return ("night-" if night else "") + ("upper" if shift else ("pinyin" if chinese else "lower"))
    if not keyboard and height == 192 and quality in LEVELS and mode in MODES:
        return ("view" if not control else mode) + "-" + quality
    return None


def read_cache(directory, key, height):
    if key:
        try:
            path = directory / key
            if path.stat().st_size <= 2 * 1024 * 1024:
                data = path.read_bytes()
                head, payload = data[44:].split(b"\n",1)
                if (data[:12] == VERSION and hashlib.sha256(data[44:]).digest() == data[12:44]
                        and len(head) < 8192):
                    decoder = zlib.decompressobj()
                    n = height * 8192
                    pixels = decoder.decompress(payload, n+1)
                    if len(pixels) == n and decoder.eof:
                        return pixels, tuple(tuple(b) for b in json.loads(head))
        except (OSError, ValueError, TypeError, zlib.error):
            pass
    return None


def load_layout(*args, directory=STORE):
    key = name(*args)
    cached = read_cache(directory, key and key+".bar", args[0])
    if cached:
        return cached
    from linkpad_bar import render_bar
    return render_bar(*args)


def header_name(h, local, enabled, composing, night=False):
    return ("night-" if night else "") + f"editor-{h}-{int(local)}{int(enabled)}{int(composing)}.hdr"


@lru_cache(maxsize=6)
def load_editor(*args, directory=STORE):
    cached = read_cache(directory, header_name(*args), args[0])
    if cached:
        return cached
    from linkpad_bar import render_editor
    return render_editor(*args)


def build(directory):
    from linkpad_bar import render_bar, render_editor
    directory.mkdir(parents=True, exist_ok=True)
    for quality in LEVELS:
        for control, mode in ((False, "direct"), (True, "direct"), (True, "pad")):
            save((192, mode, quality, False, control, False), render_bar, directory)
    h = editor_rows(KEYBOARD_HEIGHT, True)
    for night in (False, True):
        for shift, zh in ((False, False), (False, True), (True, False)):
            save((KEYBOARD_HEIGHT, "direct", "fast", True, True, shift, zh, night), render_bar, directory)
        for local, enabled, composing in ((False, False, False), (True, False, False),
                                          (True, False, True), (True, True, False),
                                          (True, True, True)):
            args = h, local, enabled, composing, night
            save(args, render_editor, directory, header_name(*args))


def save(args, render, directory, filename=None):
    rgba, buttons = render(*args)
    path = directory / (filename or name(*args) + ".bar")
    data = json.dumps(buttons, separators=(",",":")).encode() + b"\n" + zlib.compress(rgba,3)
    tmp = path.with_suffix(".new")
    tmp.write_bytes(VERSION + hashlib.sha256(data).digest() + data)
    tmp.replace(path)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
