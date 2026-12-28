"""Parse one evdev stream. The caller owns the fd and the select/read loop."""
import struct

try:
    import fcntl
except ImportError:  # Offline input fixtures on Windows
    fcntl = None


INPUT_EVENT = struct.Struct("llHHi")
_ABSINFO = struct.Struct("iiiiii")
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
SYN_REPORT, SYN_MT_REPORT, SYN_DROPPED = 0, 2, 3
BTN_LEFT, BTN_TOUCH = 272, 330
ABS_X, ABS_Y = 0, 1
MT_SLOT, MT_X, MT_Y, MT_ID = 47, 53, 54, 57


def _axis(fd, code, extent):
    if fcntl is not None and fd is not None:
        reply = bytearray(_ABSINFO.size)
        try:
            # Linux EVIOCGABS(code) = _IOR('E', 0x40 + code, input_absinfo).
            fcntl.ioctl(fd, 0x80004540 | (_ABSINFO.size << 16) | code, reply)
            _, low, high, *_ = _ABSINFO.unpack(reply)
            if high > low:
                return low, (extent - 1) / (high - low)
        except (OSError, TypeError, ValueError):
            pass
    return 0, 1.0


class _Stroke:
    def __init__(self, when, slot):
        self.when, self.slot = when, slot
        self.origin = None
        self.dx = self.dy = self.peak = 0

    def move(self, point):
        x, y = point
        if x is None or y is None:
            return
        if self.origin is None:
            self.origin = x, y
        self.dx, self.dy = x - self.origin[0], y - self.origin[1]
        self.peak = max(self.peak, abs(self.dx), abs(self.dy))

    def result(self, when):
        elapsed = when - self.when  # evdev timestamps, microseconds
        if elapsed < 0:
            return None
        if self.peak <= 30:
            return "pause" if elapsed <= 350_000 else None
        x, y = abs(self.dx), abs(self.dy)
        if max(x, y) < .6 * self.peak:
            return None  # Finger doubled back, not a deliberate flick.
        # The same distances apply after scaling a 4095/32767-range sensor.
        fast = elapsed <= 245_000
        if y >= (80 if fast else 155) and y >= x * 1.22:
            return "next" if self.dy < 0 else "prev"
        if x >= (140 if fast else 230) and x >= y * 1.5:
            return "exit"
        return None


class SwipeInput:
    """Emit at most one action for each complete single-contact gesture."""

    def __init__(self, fd):
        self._axes = {c: _axis(fd, c, size) for c, size in (
            (ABS_X, 2048), (ABS_Y, 1536), (MT_X, 2048), (MT_Y, 1536))}
        self._partial = b""
        self._sync_lost = False
        self._reset()

    def _reset(self):
        self._slot = 0
        self._contacts = {}
        self._buttons = set()
        self._points = {None: [None, None]}
        self._stroke = None
        self._type_a = False
        self._cancel = False
        self._pressed = self._changed = self._mt_changed = False
        self._mt_reports = 0

    def _absolute(self, code, value):
        if code == MT_SLOT:
            if 0 <= value < 64:
                self._slot = value
            else:
                self._cancel = True
        elif code == MT_ID:
            if value < 0:
                self._contacts.pop(self._slot, None)
            elif self._contacts.get(self._slot) != value:
                if self._contacts or (self._stroke and self._stroke.slot is not None):
                    self._cancel = True
                self._contacts[self._slot] = value
                self._pressed = True
        elif code in self._axes:
            low, scale = self._axes[code]
            mt = code in (MT_X, MT_Y)
            slot = self._slot if mt else None
            point = self._points.setdefault(slot, [None, None])
            point[int(code in (ABS_Y, MT_Y))] = (value - low) * scale
            self._changed = True
            self._mt_changed |= mt

    def _report(self, when):
        # SingWon can report MT and emulated mouse events in the same frame.
        # Resolve them together and keep the whole stroke cancelled after a
        # second contact, even if that contact ends before the first one.
        if self._type_a and not self._buttons and not self._mt_changed:
            self._contacts.clear()
        active = bool(self._contacts or self._buttons)
        if self._cancel:
            self._stroke = None
            self._cancel = active
            return None
        slot = next(iter(self._contacts), self._slot if self._mt_changed else None)
        if self._stroke is None and self._pressed:
            self._stroke = _Stroke(when, slot)
        stroke = self._stroke
        if stroke is None:
            return None  # Ignore motion/release from the tap that opened the player.
        if stroke.slot is None and slot is not None:
            stroke.slot = slot
        if active or self._changed:
            point = self._points.get(stroke.slot)
            if point is None or None in point:
                point = self._points[None]
            stroke.move(point)
        if not active:
            self._stroke = None
            return stroke.result(when)
        return None

    def feed(self, data: bytes) -> list[str]:
        data = self._partial + data
        stop = len(data) // INPUT_EVENT.size * INPUT_EVENT.size
        self._partial = data[stop:]
        actions = []
        for sec, usec, kind, code, value in INPUT_EVENT.iter_unpack(memoryview(data)[:stop]):
            if self._sync_lost:
                if kind == EV_SYN and code == SYN_REPORT:
                    self._sync_lost = False
                continue
            if kind == EV_ABS:
                self._absolute(code, value)
            elif kind == EV_KEY and code in (BTN_TOUCH, BTN_LEFT):
                if value == 1 and code not in self._buttons:
                    self._buttons.add(code)
                    self._pressed = True
                elif value == 0:
                    self._buttons.discard(code)
            elif kind == EV_SYN:
                if code == SYN_DROPPED:
                    self._reset()
                    self._sync_lost = True
                elif code == SYN_MT_REPORT and self._mt_changed:
                    self._type_a = True
                    self._mt_reports += 1
                    if self._mt_reports > 1:
                        self._cancel = True
                elif code == SYN_REPORT:
                    action = self._report(sec * 1_000_000 + usec)
                    self._pressed = self._changed = self._mt_changed = False
                    self._mt_reports = 0
                    if action:
                        actions.append(action)
        return actions
