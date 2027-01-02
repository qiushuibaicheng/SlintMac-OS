"""One low-privilege LinkPad session. No network, codecs or touch in the UI loop."""
import contextlib
from functools import lru_cache
import fcntl
import json
import os
import select
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from linkpad_client import LinkPadClient, LinkPadError
from linkpad_draft import Draft
from linkpad_touch import FULL_CROP, LinkTouch, LOCAL_ACTIONS
from linkpad_layout import (KEYBOARD_HEIGHT, composition_height, editor_rows, keyboard_header, load_editor,
                            load_layout, two_rows)
from rime_engine import installed as rime_installed

ROOT = Path(__file__).resolve().parent
MAX_BAR_ROWS = KEYBOARD_HEIGHT + 44  # RKLINK_BAR_MAX includes the warning strip
CLOCK = time.monotonic
QUALITY = ("fast", "balanced", "sharp")
RATE_KEYS = ("capture", "sent", "encoded", "rtt", "loss", "nack", "nackPerK", "pli", "encodeMs", "queueMs",
             "kbps", "capKbps", "hw")
RECEIVER_KEYS = ("submitted", "decoded", "shown", "dropped", "decode_us", "present_us",
                 "late", "lost", "repaired", "packets", "jitter_us", "latency_ms", "refreshes")
EXT_INPUT_ADDR = "\0rk_linkpad_ext"
_EXT_KEYS = frozenset("esc tab enter backspace space left right up down delete copy "
                      "paste cut undo redo selectAll switch desktop play mute volUp "
                      "volDown prev next".split())


def publish(kind, value=""):
    print(json.dumps([kind, value], ensure_ascii=False), flush=True)


@lru_cache(maxsize=1)
def first_keyboard():
    # One immutable 16:9 layout. A session ends with its receiver process.
    return load_layout(KEYBOARD_HEIGHT, "direct", "fast", True, True, False, True)


def warm_keyboard():
    # Keep Pillow and CJK font imports off the input path. SDP negotiation
    # already runs for several seconds before the first picture is available.
    with contextlib.suppress(Exception):
        import linkpad_ime
        first_keyboard()
        load_editor(editor_rows(KEYBOARD_HEIGHT, True), True, False, False, False)
        load_editor(editor_rows(KEYBOARD_HEIGHT, True), True, True, False, False)
        from linkpad_bar import warm_editor
        warm_editor()


def video_rect(width, height):
    if not (32 <= width <= 1920 and 32 <= height <= 1920):
        raise LinkPadError("电脑分辨率超出解码范围")
    w = min(2048, int(1536 * width / height + .5)) & ~1
    h = min(1536, int(2048 * height / width + .5)) & ~1
    return (2048-w)//2, (1536-h)//2, w, h


def panel_layout(rect, keyboard, warning=False, compact=False):
    # Match remote_fit in rklink_overlay.h, including even-pixel rounding.
    # Always start with video_rect, never the last resized destination.
    x, y, w, h = rect
    rows = KEYBOARD_HEIGHT if keyboard else max(128, y)
    if compact:
        rows = min(2*y-44, 340) if keyboard and 112 <= y < 340 else y
    offset = 44 if warning and 64 <= rows <= MAX_BAR_ROWS - 44 else 0
    available = 1536-rows-offset
    if h > available:
        w, h = (w * (available & ~1) // h) & ~1, available & ~1
        x = (2048-w)//2
    return (x, min(y, available-h), w, h), rows


def jitter_floor(rtt, jitter_us):
    # Never infer a quiet path from missing reports or a stationary desktop.
    if rtt >= 0 and jitter_us >= 0:
        for max_rtt, max_jitter, window in ((15, 1000, 12), (30, 2500, 20),
                                             (50, 4000, 28), (80, 6000, 36)):
            if rtt <= max_rtt and jitter_us <= max_jitter:
                return window
    return 42


class Session:
    def __init__(self, client, touch_fd, brightness):
        self.client, self.fd, self.brightness = client, touch_fd, brightness
        self.cancel = threading.Event()
        self.granted = threading.Event()
        self.raw = self.touch = self.rect = self.cursor = None
        self.screen = self.preview = self.source_size = None
        self.crop_enabled = False
        self.crop_serial = 0
        self.crop_pending = None
        self.applied_crop = FULL_CROP
        self.preview_until = 0.
        self.ready = self.control = self.opened = self.shown = self.requested = False
        self.native_touch = self.touch_failed = self.finger_down = False
        self.motion_capable = self.motion_requested = self.motion_open = False
        self.stroke = self.sequence = 0
        self.checkpoint = 0.
        self.shift = self.keyboard = self.bar_pending = False
        self.compact = False
        self.chinese = rime_installed() or (ROOT / "pinyin-index.sqlite3").is_file()
        self.local_input = True
        self.draft = Draft()
        self.ime = self.last_base = None
        self.editor_state = None
        self.mode, self.quality = "direct", QUALITY[0]
        self.bar_generation = self.waiting_bar = 0
        self.beat = self.last_pong = 0.
        self.stats_time = 0.
        self.metrics = Path("/run/slint-linkpad-metrics").is_file()
        self.rates = {}
        self.roundtrip = -1
        self.last_late = self.last_lost = self.last_packets = 0
        self.good_seconds = self.worst_floor = self.legacy_seconds = self.quiet = 0
        self.latency = 42
        self.last_rates = self.last_refresh = 0.
        self.motion = False
        self.input_suspended = False
        self.warning = ""
        self.warning_until = 0.
        self.cache = {}
        self.last_decode = self.last_submit = 0
        self.stuck = 0
        self.barfd = -1
        self.bar_capacity = 768
        self.night = False
        self.grabbed = False
        self.ext_sock = None

    def commands(self):
        for line in sys.stdin.buffer:
            if line == b"show\n":
                self.granted.set()
            elif line == b"stop\n":
                break
        self.cancel.set()

    def command(self, op, **fields):
        data = json.dumps(dict(op=op, **fields), separators=(",", ":")).encode() + b"\n"
        view = memoryview(data)
        while view:
            try:
                n = os.write(self.raw.stdin.fileno(), view)
            except BlockingIOError:
                if not select.select([], [self.raw.stdin], [], .35)[1]:
                    raise LinkPadError("接收器无响应，已断开")
                continue
            if not n:
                raise LinkPadError("接收器已关闭")
            view = view[n:]

    def send(self, message):
        self.command("send", data=message)

    def open_ext_input(self):
        if self.ext_sock is not None:
            return
        try:
            sock = socket.socket(
                socket.AF_UNIX,
                socket.SOCK_DGRAM | socket.SOCK_NONBLOCK | socket.SOCK_CLOEXEC,
            )
            sock.bind(EXT_INPUT_ADDR)
            self.ext_sock = sock
        except OSError:
            self.ext_sock = None

    def handle_ext_input(self):
        if self.ext_sock is None:
            return
        now = CLOCK()
        can_send = self.control and self.shown and not self.input_suspended and now - self.last_pong < 2.8
        for _ in range(32):
            try:
                raw = self.ext_sock.recv(2048)
            except BlockingIOError:
                break
            except OSError:
                break
            if not can_send or not raw:
                continue
            try:
                m = json.loads(raw.decode("utf-8", "ignore"))
            except Exception:
                continue
            if not isinstance(m, dict):
                continue
            kind = m.get("t")
            if kind == "move":
                dx, dy = m.get("dx"), m.get("dy")
                if not (isinstance(dx, (int, float)) and isinstance(dy, (int, float))):
                    continue
                msg = {"t": "move", "dx": max(-8192, min(8192, dx)), "dy": max(-8192, min(8192, dy))}
                self.send(msg)
                if self.mode == "pad":
                    self.preview_move(msg, now)
            elif kind == "click":
                btn = m.get("button", "left")
                if btn not in ("left", "right", "middle"):
                    continue
                if self.ime and self.ime.raw:
                    self.ime.clear()
                    self.draw(feedback=True)
                self.send({"t": "click", "button": btn})
            elif kind in ("down", "up", "release"):
                if kind == "down" and self.ime and self.ime.raw:
                    self.ime.clear()
                    self.draw(feedback=True)
                self.send({"t": kind})
            elif kind == "wheel":
                dy = m.get("dy")
                if not isinstance(dy, (int, float)):
                    continue
                self.send({"t": "wheel", "dy": max(-1200, min(1200, round(dy)))})
            elif kind == "key":
                key = m.get("key")
                if isinstance(key, str) and key in _EXT_KEYS:
                    self.send({"t": "key", "key": key})
            elif kind == "text":
                text = m.get("text")
                if isinstance(text, str) and 0 < len(text) <= 512:
                    self.send({"t": "text", "text": text})

    def release(self):
        releases = self.touch.cancel() if self.touch else []
        if self.finger_down and self.motion_requested:
            self.command("contact", x=-1, y=-1)
        if self.finger_down and not releases:
            # A dropped end (e.g. heartbeat expiry) may have already left the
            # local recognizer idle while the host still owns a pressed finger.
            releases = [{"t": "release"}]
        self.finger_down = False
        for msg in releases:
            self.send(msg)

    def set_native_touch(self, enabled):
        previous = self.native_touch
        self.native_touch = enabled and self.control and not self.touch_failed
        if self.touch:
            if previous and not self.native_touch and (self.finger_down or self.touch.direct_gesture):
                self.release()
            self.touch.native_touch = self.native_touch

    def update_crop(self):
        # touch.crop is the latest gesture target. Keep a single outstanding
        # display request, even on a 120 Hz panel or a stalled KMS commit.
        if self.crop_pending or self.touch.crop == self.applied_crop:
            return
        self.crop_serial = self.crop_serial % 2_000_000_000 + 1
        self.crop_pending = (self.crop_serial, self.touch.crop)
        x, y, w, h = self.touch.crop
        self.preview, self.preview_until = None, 0.
        point = self.touch.cursor(self.cursor) if self.mode == "pad" else None
        px, py = point or (-1, -1)
        self.command("crop", id=self.crop_serial, x=x, y=y, w=w, h=h, px=px, py=py)

    def crop_result(self, message):
        if not self.touch:
            return
        if message["event"] == "crop_reset":
            # A stream resolution or keyboard change exceeded the scaler's
            # limits. The receiver has already returned to the full source.
            self.applied_crop = FULL_CROP
            # An outstanding request can still get an ACK. Set the desired
            # view to full below, so that even a late success is undone.
        else:
            if not self.crop_pending or message.get("id") != self.crop_pending[0]:
                return
            _, requested = self.crop_pending
            self.crop_pending = None
            if message.get("ok") is True:
                self.applied_crop = requested
                self.update_crop()
                if self.mode == "pad" and not self.crop_pending:
                    # Remote cursor echoes were held during the flip.
                    self.restore_cursor()
                return
            if self.touch.crop == FULL_CROP and requested != FULL_CROP:
                self.update_crop()
                return
        # Keep the coordinates of the last successful scanout on rejection.
        # No click or drag is allowed to finish on an unconfirmed view.
        if self.control:
            self.release()
        else:
            self.touch.cancel()
        self.touch.crop = self.applied_crop
        self.restore_cursor()

    def restore_cursor(self):
        self.preview = None
        self.preview_until = 0.
        if self.touch and self.mode == "pad":
            x, y = self.touch.cursor(self.cursor) or (-1, 0)
            self.command("cursor", x=x, y=y)

    def wait_time(self):
        # Only a final cursor correction needs an early wakeup.
        # Evdev always wakes select immediately.
        wait = .14 if self.shown else .045
        if self.preview:
            remaining = self.preview_until - CLOCK()
            if remaining <= 0:
                self.restore_cursor()
            else:
                wait = min(wait, remaining)
        return wait

    def preview_move(self, message, now):
        # The host applies the *same* deltas in physical display pixels. Never
        # send predictions back to Windows or use the encoded video dimensions.
        point = self.preview or self.cursor
        if not self.screen or not point:
            return
        w, h = self.screen
        self.preview = {"x": min(1, max(0, point["x"] + message["dx"] / (w-1))),
                        "y": min(1, max(0, point["y"] + message["dy"] / (h-1)))}
        x, y = self.touch.cursor(self.preview) or (-1, 0)
        self.command("cursor", x=x, y=y)
        # Ignore position echoes from earlier moves for one RTT plus the
        # host's sampling interval. Settle even if the final echo never comes.
        rtt = self.roundtrip if self.roundtrip >= 0 else 60
        self.preview_until = now + min(220, max(40, rtt + 30)) / 1000

    def warn(self, reason):
        if reason in ("blocked", "dictionary"):
            if self.input_suspended or not self.control:
                return
            self.warning_until = CLOCK()+2.6
        if self.warning != reason:
            if reason and self.preview:
                self.restore_cursor()
            self.warning = reason
            self.draw(feedback=True)

    def draw(self, feedback=False):
        if not self.touch:
            return
        # The strip never changes key positions. Avoid losing a second thumb
        # or a fast follow-up tap while reporting a failed Windows input.
        rect, height = panel_layout(self.rect, self.keyboard, self.warning, self.compact)
        if not feedback or self.input_suspended or (self.finger_down and self.touch.rect != rect):
            self.release()
            self.touch.buttons = ()
            if self.ime:
                self.ime.clear()
        self.bar_generation += 1
        if self.bar_pending:
            return
        self.waiting_bar = self.bar_generation
        self.touch.rect = rect
        if height < 64:
            self.last_base = None
            self.command("bar", fd=self.barfd, height=0)
            return
        # Keep a compact-compatible fd for the small toolbar. Resize only on
        # transitions, never while the receiver is reading a pending update.
        capacity = MAX_BAR_ROWS if height == KEYBOARD_HEIGHT else 768
        if self.barfd >= 0 and self.bar_capacity != capacity:
            os.ftruncate(self.barfd, 8192 * capacity)
            self.bar_capacity = capacity
        night = self.night and height == KEYBOARD_HEIGHT and self.keyboard
        chinese = self.keyboard and self.control and self.chinese and not self.shift and height >= 144
        if chinese:
            if not self.ime:
                from linkpad_ime import Composition
                self.ime = Composition(height=height)
            self.ime.height = height
            self.ime.set_skin(night)
        # The keyboard has no quality label. Keep its cached bitmap and
        # candidates stable when the video changes tier behind it.
        quality = "fast" if self.keyboard else self.quality
        key = (height, self.mode, quality, self.keyboard, self.control, self.shift, chinese, night)
        if key not in self.cache:
            if len(self.cache) >= 3:
                self.cache.pop(next(iter(self.cache)))
            self.cache[key] = (first_keyboard() if chinese and height == KEYBOARD_HEIGHT and not night
                               else load_layout(*key))
        rgba, buttons = self.cache[key]
        self.new_buttons = tuple(buttons)
        base = key, self.warning
        # The static base is already in the inherited memfd between keystrokes.
        # Only replace the narrow candidate strip; keep all other hit areas live.
        offset = 0
        if self.warning and height <= MAX_BAR_ROWS - 44:
            from linkpad_bar import warning_strip
            warning = warning_strip(self.warning)
            if os.pwrite(self.barfd, warning, 0) != len(warning):
                raise LinkPadError("工具栏未能启动")
            offset = len(warning)
        patch = 0
        if base != self.last_base:
            if os.pwrite(self.barfd, rgba, offset) != len(rgba):
                raise LinkPadError("工具栏未能启动")
            self.last_base = base
            self.editor_state = None
        elif height == KEYBOARD_HEIGHT and self.keyboard:
            patch = offset//8192 + keyboard_header(height, chinese)
        if self.keyboard and self.control and height >= 144:
            self.draw_editor(height, chinese, rgba, offset)
        self.bar_pending = True
        self.command("bar", fd=self.barfd, height=height + offset//8192, patch=patch)

    def draw_editor(self, height, chinese, rgba, offset):
        candidates = self.ime.strip if chinese else None
        night = self.night and height == KEYBOARD_HEIGHT
        if candidates and height == KEYBOARD_HEIGHT:
            # Candidates temporarily replace the punctuation rail, including its hit map.
            top = 1536 - height + keyboard_header(height, chinese)
            self.new_buttons = tuple(b for b in self.new_buttons if b[1] >= top)
        stacked = chinese and two_rows(height)
        rows = 0
        if stacked or not candidates:
            active = bool(chinese and self.ime.raw)
            state = self.draft.revision, self.local_input, active
            if self.editor_state != state:
                if not self.local_input or not self.draft.text:
                    pixels, buttons = load_editor(editor_rows(height, chinese), self.local_input,
                                                  False, active and self.local_input, night)
                else:
                    from linkpad_bar import editor_strip
                    pixels, buttons = editor_strip(height, chinese, True, self.draft, active, night)
                self.editor_rows = len(pixels)//8192
                if os.pwrite(self.barfd, pixels, offset) != len(pixels):
                    raise LinkPadError("输入栏未能启动")
                self.editor_buttons = tuple((x, y-height+self.editor_rows, w, h, k)
                                            for x, y, w, h, k in buttons)
                self.editor_state = state
            rows = self.editor_rows
            self.new_buttons += self.editor_buttons
        else:
            self.editor_state = None  # compact keyboards share this row with candidates
        if candidates:
            pixels, buttons, _ = candidates
            self.new_buttons += tuple((x, y+rows, w, h, k) for x, y, w, h, k in buttons)
        elif stacked:
            pixels = memoryview(rgba)[rows*8192:keyboard_header(height, chinese)*8192]
        else:
            return
        if len(pixels) != composition_height(height)*8192 or (
                os.pwrite(self.barfd, pixels, offset+rows*8192) != len(pixels)):
            raise LinkPadError("候选栏未能启动")

    def type_keys(self, messages):
        if self.local_input:
            for key in messages:
                self.draft.edit(key)
        else:
            for key in messages:
                self.send(key)

    def compose(self, message=None):
        ime = self.ime
        was_active = bool(ime.raw)
        committed = ime.poll() if message is None else ime.feed(message)
        if ime.failed:
            ime.close()
            self.ime, self.chinese = None, False
            if self.keyboard and self.control and not self.input_suspended:
                self.warning, self.warning_until = "dictionary", CLOCK()+2.6
                self.draw()
            return
        if not (self.shown and self.control and self.keyboard and self.chinese and not self.shift
                and not self.input_suspended and CLOCK()-self.last_pong < 2.8):
            ime.clear()
            return
        self.type_keys(committed)
        if (message is None and ime.strip) or (was_active and not ime.raw) or (
                committed and self.local_input):
            self.draw(feedback=True)

    def input(self, m):
        kind = m["t"]
        if kind == "exit":
            self.cancel.set()
            return
        if kind in ("crop", "fit"):
            # Local inspection also works for a view-only connection. Never
            # forward crop coordinates or zoom controls to the host.
            if not self.touch:
                return
            if not (self.crop_enabled and self.shown) or self.input_suspended:
                self.touch.crop = self.crop_pending[1] if self.crop_pending else self.applied_crop
                return
            self.touch.crop = (FULL_CROP if kind == "fit" else
                               (m["x"], m["y"], m["w"], m["h"]))
            self.update_crop()
            return
        if self.input_suspended:
            return
        if self.crop_pending and kind in ("click", "point", "down", "move", "wheel"):
            return
        if self.crop_pending and kind == "finger" and m.get("phase") == "start":
            return
        if (self.mode == "pad" and self.applied_crop != FULL_CROP
                and kind in ("click", "down") and not self.touch.cursor(self.preview or self.cursor)):
            # A pointer outside the magnified region must never click unseen
            # content. Keep relative motion, release and local navigation live.
            return
        now = CLOCK()
        if kind == "quality":
            # Capture constraints only change on an explicit user choice.
            self.send(dict(t="quality", mode=QUALITY[(QUALITY.index(self.quality)+1) % len(QUALITY)]))
        elif self.control and self.shown and now-self.last_pong < 2.8:
            if kind == "mode":
                self.mode = self.touch.mode = "pad" if self.mode == "direct" else "direct"
                self.preview, self.preview_until = None, 0.
                x, y = self.touch.cursor(self.cursor) or (-1, 0)
                self.command("cursor", x=x if self.mode == "pad" else -1, y=y)
                self.draw()
            elif kind == "skin" and self.keyboard:
                self.night = not self.night
                self.draw(feedback=True)
            elif kind in ("keyboard", "shift", "language"):
                if kind == "keyboard":
                    self.keyboard, self.shift = not self.keyboard, False
                elif kind == "language":
                    self.chinese, self.shift = not self.chinese or self.shift, False
                else:
                    self.shift = not self.shift
                self.draw()
            elif self.keyboard and kind in ("draft", "clearDraft", "sendDraft"):
                if kind == "draft":
                    self.local_input = not self.local_input
                    self.draw()
                elif self.local_input:
                    if kind == "sendDraft":
                        # Never send incomplete pinyin or let an async lookup
                        # send after the user has moved focus or disconnected.
                        if not self.draft.text or (self.ime and self.ime.raw):
                            return
                        self.send(dict(t="text", text=self.draft.text))
                    if self.ime:
                        self.ime.clear()
                    self.draft.clear()
                    self.draw(feedback=True)
            elif (self.keyboard and self.chinese and not self.shift and self.ime
                  and kind in ("ime", "key", "text")):
                self.compose(m)
            elif self.keyboard and kind in ("key", "text"):
                self.type_keys([m])
                if self.local_input:
                    self.draw(feedback=True)
            elif kind == "finger":
                if not self.native_touch or self.mode != "direct":
                    return
                phase = m.get("phase")
                # A contact that began before the first frame or while inputs
                # were gated must never turn into a new tap on recovery.
                if self.finger_down:
                    if phase not in ("move", "end", "cancel"):
                        return
                elif phase != "start":
                    return
                if phase == "start" and self.ime and self.ime.raw:
                    self.ime.clear()
                    self.draw(feedback=True)
                self.send_finger(m, now)
                self.finger_down = phase in ("start", "move")
            elif kind not in LOCAL_ACTIONS:
                if self.ime and self.ime.raw and kind in ("click", "point", "down"):
                    self.ime.clear()
                    self.draw(feedback=True)
                self.send(m)
                if kind == "move" and self.mode == "pad":
                    self.preview_move(m, now)

    def send_finger(self, message, now):
        if not self.motion_requested:
            self.send(message)
            return
        if message["phase"] == "start":
            self.stroke += 1
            self.sequence = 0
        else:
            self.sequence += 1
        update = dict(message, stroke=self.stroke, seq=self.sequence)
        # Deliver a reliable position at least every 80 ms during movement.
        # Taps, final positions and cancellation never wait on the optional lane.
        if self.motion_open and message["phase"] == "move" and now-self.checkpoint < .080:
            self.command("motion", data=update)
        else:
            self.send(update)
            self.checkpoint = now
        # Visual confirmation is local. Never send predicted or synthetic
        # positions to the host, and never wait on KMS before sending input.
        point = self.touch.cursor(message) if message["phase"] in ("start", "move") else None
        x, y = point or (-1, -1)
        self.command("contact", x=x, y=y)

    def data(self, msg):
        t = msg.get("t")
        if t == "ready":
            redraw = self.ready and self.control != (msg.get("control") is True)
            self.ready, self.control = True, msg.get("control") is True
            if self.touch:
                self.touch.view_only = not self.control
            self.set_native_touch(msg.get("nativeTouch") is True)
            if (self.native_touch and self.motion_capable and not self.motion_requested
                    and msg.get("motionV1") is True):
                self.motion_requested = True
                self.send(dict(t="motionV1"))
            self.last_pong = CLOCK()
            dims = msg.get("screenW"), msg.get("screenH")
            self.screen = dims if all(type(n) is int and 2 <= n <= 32768 for n in dims) else None
            if msg.get("mode") in QUALITY:
                self.quality = msg["mode"]
            if redraw and self.rect:
                if not self.control:
                    self.keyboard = self.shift = False
                    self.draft.clear()
                    self.local_input = True
                self.draw()
        elif t == "touchUnavailable":
            # Never replay the rejected gesture. A fresh connection can
            # negotiate native touch again if the host becomes available.
            self.touch_failed = True
            self.set_native_touch(False)
        elif t == "pong":
            now = CLOCK()
            if msg.get("paused"):
                raise LinkPadError("电脑已暂停共享")
            if type(msg.get("at")) is int:
                delay = round(now*1000)-msg["at"]
                if not 0 <= delay < 2800:
                    return
                self.roundtrip = delay
            self.last_pong = now
            if self.input_suspended:
                self.release()
                self.input_suspended = False
                self.warn("")
        elif t == "notice" and msg.get("text") == "操作未生效，请检查焦点和窗口权限":
            self.warn("blocked")
        elif t == "rates":
            self.last_rates = CLOCK()
            self.motion = type(msg.get("sent")) is int and msg["sent"] >= 5
            if self.metrics:
                self.rates = {k: msg[k] for k in RATE_KEYS
                              if type(msg.get(k)) is int and 0 <= msg[k] < 2**32}
        elif t == "quality" and msg.get("mode") in QUALITY and msg["mode"] != self.quality:
            self.quality = msg["mode"]
            if not self.keyboard:
                self.draw(feedback=True)
        elif t == "cursor":
            # The first (and sometimes only) sample can precede the video lease.
            p = msg.get("p")
            self.cursor = ({k: p[k] for k in ("x", "y")} if isinstance(p, dict)
                           and all(type(p.get(k)) in (int, float) and 0 <= p[k] <= 1
                                   for k in ("x", "y")) else None)
            if not self.crop_pending and (not self.cursor or not self.preview or CLOCK() >= self.preview_until):
                self.restore_cursor()

    def transport(self, m):
        # A jitterbuffer with sync=false downstream primarily controls how long
        # to wait for missing packets. It is not the latency of every frame.
        now = CLOCK()
        late, lost = m.get("late", 0), m.get("lost", 0)
        packets, jitter = m.get("packets", 0), m.get("jitter_us", -1)
        rtt = self.roundtrip if now-self.last_pong < 2.8 else -1
        errors = max(0, late-self.last_late) + max(0, lost-self.last_lost)
        active = m["submitted"]-self.last_submit >= 5 and packets-self.last_packets >= 8
        self.last_late, self.last_lost, self.last_packets = late, lost, packets
        window = self.latency
        if errors or jitter >= 0 or m["submitted"] <= self.last_submit:
            self.legacy_seconds = 0
        if errors:
            # Leave room for one repair. An isolated loss should not keep
            # ratcheting the buffer up forever on a mildly lossy network.
            window = min(84, max(42, rtt+8, window + (14 if errors >= 4 else 0)))
            self.good_seconds = self.worst_floor = 0
        elif active and jitter >= 0:
            target = jitter_floor(rtt, jitter)
            self.worst_floor = max(self.worst_floor, target)
            self.good_seconds += 1
            # Require a full run of clean motion samples before shortening.
            if target > window:
                window = target
                self.good_seconds = self.worst_floor = 0
            elif self.good_seconds >= 5:
                window = max(self.worst_floor, window-14)
                self.good_seconds = self.worst_floor = 0
        else:
            self.good_seconds = self.worst_floor = 0
            if jitter < 0 and m["submitted"] > self.last_submit:
                # Older receiver binaries only support the original 42..84 ms range.
                self.legacy_seconds += 1
                if self.legacy_seconds >= 30:
                    window = max(42, window-7)
                    self.legacy_seconds = 0
        if window != self.latency:
            self.command("latency", ms=window)
            self.latency = window
        # An idle desktop isn't stuck. Ask for a fresh video frame only when
        # the sender reports motion and nothing is reaching the decoder.
        if self.shown and self.motion and now-self.last_rates < 1.6 and m["submitted"] == self.last_submit:
            self.quiet += 1
            if self.quiet >= 2 and now-self.last_refresh > 8:
                self.send(dict(t="quality", mode=self.quality))
                self.last_refresh = now
        else:
            self.quiet = 0

    def event(self, m):
        kind = m.get("event")
        if kind == "answer":
            self.client.answer(m["sdp"])
        elif kind == "open":
            self.opened = True
            self.motion_capable = m.get("motionV1") is True
        elif kind == "motion":
            self.motion_open = self.motion_requested and m.get("ok") is True
        elif kind == "data":
            self.data(m["data"])
        elif kind == "frame":
            rect = video_rect(m["width"], m["height"])
            self.source_size = (m["width"], m["height"])
            if self.touch:
                self.touch.source_size = self.source_size
            if rect == self.rect:
                if self.mode == "pad" and not self.crop_pending and self.applied_crop != FULL_CROP:
                    self.restore_cursor()
                return
            self.rect = rect
            if self.touch:
                self.draw()
        elif kind == "shown":
            self.shown = True
            self.crop_enabled = m.get("viewportV1") is True
            publish("shown")
        elif kind in ("crop", "crop_reset"):
            self.crop_result(m)
        elif kind == "bar" and self.bar_pending:
            self.bar_pending = False
            if not m.get("ok"):
                # An older receiver or a plane that rejects scaling must not
                # disconnect the session. Retry once with the letterbox layout.
                if not self.compact and (self.keyboard or self.rect[1] < 128):
                    self.compact = True
                    self.last_base = None
                    self.draw()
                    return
                raise LinkPadError("无法显示远控工具栏，已返回桌面")
            if self.waiting_bar != self.bar_generation:
                # The original structural draw has already cancelled touches.
                # Coalesced candidate updates must not cancel a second thumb.
                self.draw(feedback=True)
            else:
                self.touch.buttons = self.new_buttons
                if self.mode == "pad":
                    self.restore_cursor()
        elif kind == "stats":
            self.transport(m)
            # Static Windows desktops may legitimately emit no new pictures.
            if m["submitted"] > self.last_submit and m["decoded"] == self.last_decode:
                self.stuck += 1
            else:
                self.stuck = 0
            self.last_submit, self.last_decode = m["submitted"], m["decoded"]
            if self.metrics:
                values = {k: m[k] for k in RECEIVER_KEYS if type(m.get(k)) is int}
                # Temporary diagnostics contain only transport and frame counters.
                print("rklink-metrics", json.dumps(dict(**values, **self.rates,
                      ping=self.roundtrip, target_ms=self.latency)),
                      file=sys.stderr, flush=True)
            if self.stuck >= 5:
                raise LinkPadError("解码超时，重新连接可恢复")
            if CLOCK()-self.stats_time >= 4:
                self.stats_time = CLOCK()
                publish("stats", [int(m[k]) for k in ("submitted", "decoded", "shown", "dropped")])
        elif kind == "error":
            reason = m.get("reason")
            raise LinkPadError({"codec-h264":"电脑未提供 H.264，请先使用单屏模式",
                                "kms-frame":"硬件显示暂不可用", "kms-open":"显示层正在使用",
                                "video-size":"请将电脑分辨率调至 1080p 或以下",
                                "disconnected":"电脑已结束共享"}.get(reason, "连接中断，请检查电脑与网络"))

    def run(self):
        threading.Thread(target=warm_keyboard, daemon=True).start()
        sdp = self.client.connect(on_code=lambda code: publish("code", code),
                                  cancel=self.cancel, auto=True)
        if self.cancel.is_set():
            return
        publish("status", "正在连接电脑…")
        self.barfd = os.memfd_create("linkpad-toolbar", os.MFD_CLOEXEC)
        os.ftruncate(self.barfd, 2048*self.bar_capacity*4)
        self.raw = subprocess.Popen([str(ROOT/"rklink")], stdin=-1, stdout=-1,
                                    pass_fds=(self.barfd,), bufsize=0)
        os.set_blocking(self.raw.stdin.fileno(), False)
        self.command("offer", sdp=sdp, ip=self.client.local_ip, latency=self.latency)
        until = CLOCK()+14
        rest = b""
        while not self.cancel.is_set():
            now = CLOCK()
            if not self.shown and now >= until:
                raise LinkPadError("未收到电脑画面，请检查网络与 H.264 编码")
            if self.ready and now-self.last_pong > 7:
                raise LinkPadError("网络超时，已释放控制")
            if self.ready and now-self.last_pong >= 2.8 and not self.input_suspended:
                self.input_suspended = True
                self.warn("offline")
            if self.warning in ("blocked", "dictionary") and now >= self.warning_until:
                self.warn("")
            if self.opened and self.ready and now-self.beat >= .85:
                self.beat = now
                self.send(dict(t="ping", at=round(now*1000), background=False))
            if self.rect and self.ready and self.opened and not self.requested:
                self.requested = True
                publish("frame")
            if self.requested and self.granted.is_set() and not self.touch:
                fcntl.ioctl(self.fd, 0x40044590, 1)
                self.grabbed = True
                # Discard touches from *before* the handover (e.g. the connect tap).
                for _ in range(64):
                    if not select.select([self.fd],[],[],0)[0]:
                        break
                    if not os.read(self.fd, 4096):
                        raise LinkPadError("触控屏已断开")
                self.touch = LinkTouch(self.fd, self.rect, native_touch=self.native_touch)
                self.touch.view_only = not self.control
                self.touch.source_size = self.source_size
                self.command("show", brightness=self.brightness)
                self.open_ext_input()
                self.draw()
            reads = [self.raw.stdout]
            if self.touch:
                reads.append(self.fd)
            if self.ime:
                reads.append(self.ime.reader)
            if self.ext_sock is not None:
                reads.append(self.ext_sock)
            for stream in select.select(reads, [], [], self.wait_time())[0]:
                if stream == self.fd:
                    block = os.read(stream, 4096)
                    if not block:
                        raise LinkPadError("触控屏已断开")
                    messages = self.touch.feed(block)
                    if self.touch.last_hit and not self.bar_pending and not self.input_suspended:
                        x, y, w, h, _ = self.touch.last_hit
                        self.command("flash", x=x, y=y, w=w, h=h)
                    for msg in messages:
                        self.input(msg)
                        if self.cancel.is_set():
                            return
                elif self.ime and stream is self.ime.reader:
                    self.compose()
                elif self.ext_sock is not None and stream is self.ext_sock:
                    self.handle_ext_input()
                else:
                    block = os.read(stream.fileno(),65536)
                    if not block:
                        raise LinkPadError("接收器已关闭")
                    lines = (rest + block).split(b"\n")
                    rest = lines.pop()
                    if len(rest) > 131072:
                        raise LinkPadError("接收数据异常")
                    for line in lines:
                        self.event(json.loads(line))

    def close(self):
        if self.ext_sock is not None:
            with contextlib.suppress(OSError):
                self.ext_sock.close()
            self.ext_sock = None
        self.draft.clear()
        if self.ime:
            self.ime.close()
            self.ime = None
        if self.raw is not None:
            with contextlib.suppress(Exception):
                self.release()
                if self.opened:
                    self.send({"t":"bye"})
                self.command("quit")
            self.raw.stdin.close()
            try:
                self.raw.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                self.raw.kill()
                self.raw.wait()
            self.raw.stdout.close()
        if self.barfd >= 0:
            os.close(self.barfd)
        if self.grabbed:
            with contextlib.suppress(OSError):
                fcntl.ioctl(self.fd, 0x40044590, 0)
            self.grabbed = False
        self.client.close()


def main():
    # Only these local signals cross back to the desktop. Never return SDP,
    # URLs or remote data messages to Slint.
    s = None
    try:
        client = LinkPadClient()
        s = Session(client, int(sys.argv[1]), max(20, min(100, int(sys.argv[2]))))
        threading.Thread(target=s.commands, daemon=True).start()
        s.run()
    except LinkPadError as exc:
        publish("error", str(exc))
    except Exception as exc:
        print("LinkPad session:", type(exc).__name__, file=sys.stderr, flush=True)
        publish("error", "无法启动远控，请检查触控屏和网络")
    finally:
        if s:
            s.close()
        publish("done")
        # The command reader can still be in a blocking read if the PC closed first.
        os._exit(0)


if __name__ == "__main__":
    main()
