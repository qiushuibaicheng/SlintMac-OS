"""SingWon evdev → LinkPad 0.8.2 data-channel messages.

Keep the grab until the session has detached. Filter LOCAL_ACTIONS before
sending, and gate *all* remote input on the current session's ready.control.
No timer, second input thread, or software copy of the video is needed.
"""
from contextlib import contextmanager
from math import atan2, hypot, tau
import os
import struct

from swipe_input import (INPUT_EVENT, _axis, fcntl, EV_ABS, EV_KEY, EV_SYN,
                         ABS_X, ABS_Y, BTN_LEFT, BTN_TOUCH, MT_SLOT, MT_ID,
                         MT_X, MT_Y, SYN_DROPPED, SYN_MT_REPORT, SYN_REPORT)


WIDTH, HEIGHT = 2048, 1536
CROP_UNITS = 1_000_000
FULL_CROP = (0, 0, CROP_UNITS, CROP_UNITS)
_MIN_CROP = round(CROP_UNITS / 3)
_BUTTON_ACTIONS = frozenset(("exit", "keyboard", "mode", "quality", "shift", "language", "ime",
                             "draft", "sendDraft", "clearDraft", "skin", "fit"))
LOCAL_ACTIONS = _BUTTON_ACTIONS | {"crop"}
_TWO_FINGERS = frozenset(("pair", "scroll", "pan", "pinch"))
_ALIASES = {"win": "desktop", "ctrl+c": "copy", "ctrl+v": "paste"}
_KEYS = frozenset("esc tab enter backspace space left right up down delete copy "
                  "paste cut undo redo selectAll switch desktop play mute volUp "
                  "volDown prev next".split())
_HOLD_US = 480_000
_PAN_HOLD_US = 230_000
_PAIR_SKEW_US = 24_000  # grace only when one contact is still stationary
_PAIR_TRAVEL = 9
_BUTTON_SLOP = 32
_DIAL_UNITS = 16 * 120 / tau  # 16 Windows wheel detents per turn, independent of dial size.


@contextmanager
def grab_touch():
    """Exclusively route the physical touch panel. Close also undoes EVIOCGRAB."""
    from launcher import find_touch_device
    fd = os.open(find_touch_device(), os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        fcntl.ioctl(fd, 0x40044590, 1)  # EVIOCGRAB
        yield fd
    finally:
        os.close(fd)


def _inside(rect, p):
    x, y, w, h = rect[:4]
    return x <= p[0] < x + w and y <= p[1] < y + h


def _crop_axis(extent, start, span):
    """Match rklink_crop_axis() exactly, including halfway cases and the last pixel."""
    pixels = 2 * ((extent * span + CROP_UNITS) // (2 * CROP_UNITS))
    travel = CROP_UNITS - span
    first = 2 * (((extent - pixels) * start + travel) // (2 * travel)) if travel else 0
    return first, pixels - 1, extent - 1


def _button_message(action):
    if action in _BUTTON_ACTIONS:
        return {"t": action}
    if action.startswith("ime:"):
        # Never embed candidate text in a button or send an IME action to the PC.
        _, generation, choice = action.split(":")
        return {"t": "ime", "generation": int(generation), "choice": choice}
    key = _ALIASES.get(action, action)
    if key in _KEYS:
        return {"t": "key", "key": key}
    if action.startswith("text:") and 5 < len(action) <= 517:
        return {"t": "text", "text": action[5:]}
    return None


class LinkTouch:
    """Map screen pixels to the current KMS destination x, y, width, height.

    Only pass buttons which are actually visible, as (x, y, w, h, action).
    Call cancel() before switching layouts, and forward its release if active.
    The owner may update rect, crop, buttons and mode between gestures.
    crop is the visible source area in millionths of the entire desktop.
    """
    def __init__(self, fd, rect=(0, 192, 2048, 1152), *, buttons=(), mode="direct",
                 native_touch=False):
        self.rect, self.buttons, self.mode = rect, buttons, mode
        self.crop = FULL_CROP
        self.source_size = None
        self.view_only = False
        self.native_touch = native_touch
        self._fd = fd
        self._axes = {c: _axis(fd, c, extent) for c, extent in (
            (ABS_X, WIDTH), (ABS_Y, HEIGHT), (MT_X, WIDTH), (MT_Y, HEIGHT))}
        self._partial = b""
        self._lost = False
        self._reset()

    def _reset(self):
        self._state = "idle"
        self._typing = {}
        self.pressed_button = self.last_hit = None
        self._slot = 0
        self._ids = {}
        self._keys = set()
        self._xy = {None: [None, None]}
        self._mt = False
        self._mt_reports = 0
        # Type B only sends changes, even when reusing an old slot. Read
        # outstanding positions and quarantine a finger already on the screen.
        if self._fd is None or fcntl is None:
            return
        try:
            info = bytearray(24)
            fcntl.ioctl(self._fd, 0x8018456f, info)  # EVIOCGABS(ABS_MT_SLOT)
            self._slot, _, last = struct.unpack_from("iii", info)
            count = min(last + 1, 64)
            if count < 1:
                return

            def slots(code):
                # EVIOCGMTSLOTS, first word selects the requested axis.
                data = bytearray(4 * (1 + count))
                struct.pack_into("i", data, 0, code)
                fcntl.ioctl(self._fd, 0x8000450a | (len(data) << 16), data)
                return struct.unpack_from(f"{count}i", data, 4)

            ids, xs, ys = slots(MT_ID), slots(MT_X), slots(MT_Y)
            for i, tracking in enumerate(ids):
                self._xy[i] = [self._scale(MT_X, xs[i]), self._scale(MT_Y, ys[i])]
                if tracking >= 0:
                    self._ids[i] = tracking
            if self._ids:
                self._mt = True
                self._state = "ignore"
        except OSError:
            pass  # Legacy ABS_X/Y with BTN_TOUCH has no slots.

    def _projection(self):
        # Keep the gesture in continuous coordinates. Only tap/cursor mapping
        # needs the NV12-aligned source pixels of the currently displayed frame.
        left, top, w, h = self.crop
        size = self.source_size
        if (isinstance(size, (tuple, list)) and len(size) == 2 and
                all(type(n) is int and 32 <= n <= 1920 and n % 2 == 0 for n in size)):
            return _crop_axis(size[0], left, w), _crop_axis(size[1], top, h)
        return (left, w, CROP_UNITS), (top, h, CROP_UNITS)

    def cursor(self, p):
        """Project a LinkPad cursor message's p into video pixels, or hide it."""
        if not isinstance(p, dict):
            return None
        u, v = p.get("x"), p.get("y")
        if not all(type(n) in (int, float) and 0 <= n <= 1 for n in (u, v)):
            return None
        if self.crop != FULL_CROP:
            (left, width, sx), (top, height, sy) = self._projection()
            if not (left / sx <= u <= (left + width) / sx and
                    top / sy <= v <= (top + height) / sy):
                return None
            u, v = (u * sx - left) / width, (v * sy - top) / height
        x, y, w, h = self.rect
        return round(x + u * (w - 1)), round(y + v * (h - 1))

    def _point(self, p):
        x, y, w, h = self.rect
        u, v = min(1, max(0, (p[0] - x) / (w - 1))), min(1, max(0, (p[1] - y) / (h - 1)))
        if self.crop != FULL_CROP:
            (left, width, sx), (top, height, sy) = self._projection()
            u, v = (left + u * width) / sx, (top + v * height) / sy
        return {"t": "point", "x": u, "y": v}

    def _finger(self, phase):
        point = self._point(self._last)
        point.update(t="finger", phase=phase)
        return point

    @property
    def direct_gesture(self):
        return self.mode == "direct" and self._state in ("finger", "pair", "scroll")

    def _scale(self, code, value):
        low, scale = self._axes[code]
        extent = WIDTH if code in (ABS_X, MT_X) else HEIGHT
        return min(extent - 1, max(0, (value - low) * scale))

    def cancel(self, *, interrupt=False):
        """Interrupt a contact, or release all host input before a layout change."""
        previous = self._state
        active = self._ids if self._mt else self._keys
        self._state = "ignore" if active else "idle"
        self.pressed_button = None
        self._typing.clear()
        if interrupt and previous == "finger":
            return [self._finger("cancel")]
        return [{"t": "release"}] if previous in ("drag", "finger") else []

    def _hit(self, p):
        return next((b for b in self.buttons if _inside(b, p)), None)

    def _home_area(self, p):
        return (p[1] >= self.rect[1] + self.rect[3] or
                (p[1] >= HEIGHT - 24 and abs(p[0] - WIDTH / 2) <= 220))

    def _keyboard(self, contacts, points, out):
        # Two typing thumbs can overlap without being a scrolling gesture.
        # Keep the down order even if the second finger lifts first.
        for contact, point in zip(contacts, points):
            if contact in self._typing:
                button, first, _, travel = self._typing[contact]
                travel = max(travel, hypot(point[0]-first[0], point[1]-first[1]))
            else:
                button = self._hit(point)
                if (not button or not (button[4].startswith("text:") or
                                       button[4] in ("space", "backspace"))
                        or len(self._typing) >= 4):
                    if self._state == "idle":
                        return False
                    self.cancel()
                    return True
                self._state = "typing"
                self.last_hit = button
                first, travel = tuple(point), 0
            self._typing[contact] = button, first, tuple(point), travel
        self.pressed_button = None
        for contact, (button, first, last, travel) in list(self._typing.items()):
            if contact in contacts:
                if travel <= _BUTTON_SLOP:
                    self.pressed_button = button
                continue
            if contact != next(iter(self._typing)):
                continue  # An earlier key is still down.
            del self._typing[contact]
            rise = first[1] - last[1]
            if not contacts and rise >= 120 and rise >= 1.3 * abs(last[0] - first[0]):
                out.append({"t": "exit"})
                self.cancel()
                return True
            if travel <= _BUTTON_SLOP:
                out.append(_button_message(button[4]))
        if not contacts:
            self._state = "idle"
        return True

    def _start(self, when, contact, p, out):
        self._started, self._contact = when, contact
        self._first = self._last = p
        self._travel = 0
        self._button = self._hit(p)
        self.pressed_button = self.last_hit = self._button
        if self._button and self._button[4] == "dial":
            self._state = "dial"
            self._dial_vector = None
            self._dial_pending = 0.
            self._turn(p, out)
            return
        # Reserve the lower letterbox for local navigation. A 4:3 display
        # without a letterbox still has a small central home-gesture target.
        self._home = self._home_area(p)
        if self._button or self._home:
            self._state = "local"
        elif _inside(self.rect, p):
            if self.mode == "direct" and self.native_touch:
                # Let Windows classify taps, long presses and single-finger pans.
                self._state = "finger"
                out.append(self._finger("start"))
            else:
                self._state = "pending"
        else:
            self._state = "ignore"

    def _finish(self, when, out):
        self.pressed_button = None
        state, self._state = self._state, "idle"
        if state == "finger":
            out.append(self._finger("end"))
        elif state == "drag":
            out.append({"t": "up"})
        elif state == "pending" and when >= self._started:
            if self.mode == "direct":
                out.append(self._point(self._first))
            button = "right" if when - self._started >= _HOLD_US else "left"
            out.append({"t": "click", "button": button})
        elif state == "local":
            rise = self._first[1] - self._last[1]
            if self._home and rise >= 120 and rise >= 1.3 * abs(self._last[0] - self._first[0]):
                out.append({"t": "exit"})
            elif self._button and self._travel <= _BUTTON_SLOP:
                message = _button_message(self._button[4])
                if message:
                    out.append(message)

    def _move(self, when, p, out):
        prev, self._last = self._last, p
        if self._state == "dial":
            self._turn(p, out)
            return
        if self._state == "finger":
            if prev != p:
                if out and out[-1].get("phase") == "move":
                    out[-1] = self._finger("move")
                else:
                    out.append(self._finger("move"))
            return
        travel = hypot(p[0] - self._first[0], p[1] - self._first[1])
        self._travel = max(self._travel, travel)
        if self._state == "local":
            if self._travel > _BUTTON_SLOP:
                self.pressed_button = None
            return
        if prev == p:
            return
        if self._state == "pending":
            if travel <= (9 if self.mode == "direct" else 4):
                return
            prev = self._first
            if self.mode == "direct":
                out.extend((self._point(self._first), {"t": "down"}))
                self._state = "drag"
            elif when - self._started >= _HOLD_US:
                self._state = "drag"
                out.append({"t": "down"})
            else:
                self._state = "move"
        if self.mode == "direct":
            # Multiple SYN_REPORTs in one read share one latest drag target.
            point = self._point(p)
            if out and out[-1]["t"] == "point":
                out[-1] = point
            else:
                out.append(point)
        else:
            dx, dy = p[0] - prev[0], p[1] - prev[1]
            # Mobile uses an accelerating trackpad. Keep small corrections
            # precise while crossing a large monitor in one normal sweep.
            gain = min(3.6, 1.15 + hypot(dx, dy) * .075)
            gain *= self.crop[2] / CROP_UNITS
            if out and out[-1]["t"] == "move":
                nx, ny = out[-1]["dx"] + dx*gain, out[-1]["dy"] + dy*gain
                if max(abs(nx), abs(ny)) <= 8192:
                    out[-1].update(dx=nx, dy=ny)
                    return
            out.append({"t": "move", "dx": dx * gain, "dy": dy * gain})

    def _turn(self, p, out):
        # Capture until lift. Crossing other controls or swiping upwards must
        # never become a button tap, a Windows drag or a home gesture.
        if not _inside(self._button, p) or self._button not in self.buttons:
            self.cancel()
            return
        x, y, w, h, _ = self._button
        dx, dy = p[0] - (x + w/2), p[1] - (y + h/2)
        if hypot(dx, dy) < min(w, h) * .18:
            self._dial_vector = None
            self._dial_pending = 0.
            return
        previous, self._dial_vector = self._dial_vector, (dx, dy)
        if previous is None:
            return
        a, b = previous
        # Cross and dot give the shortest signed arc even across ±pi.
        # Screen Y grows down. Clockwise is positive, Windows wheel-down negative.
        angle = atan2(a*dy - b*dx, a*dx + b*dy)
        if abs(angle) > tau/3:  # Discontinuous jump across the centre.
            self._dial_pending = 0.
            return
        self._dial_pending -= angle * _DIAL_UNITS
        if abs(self._dial_pending) < 30:  # Keep slow movement, reject small tremors.
            return
        units = round(self._dial_pending)
        self._dial_pending -= units
        if (out and out[-1]["t"] == "wheel" and out[-1]["dy"] * units > 0
                and abs(out[-1]["dy"] + units) <= 1200):
            out[-1]["dy"] += units
        else:
            out.append({"t": "wheel", "dy": units})

    def _two_fingers(self, when, contacts, points, out):
        a, b = points
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        if self._state not in _TWO_FINGERS:
            # Cancel any Windows contact before changing its coordinate space.
            local = self._state in ("local", "dial")
            out.extend(self.cancel(interrupt=True))
            if local or any(not _inside(self.rect, p) or self._home_area(p) or self._hit(p)
                            for p in points):
                return
            self._state, self._pair = "pair", contacts
            self._pair_since = when
            self._anchor = self._last = mid
            # evdev reuses mutable lists for each slot. Freeze both origins.
            self._origins = tuple(a), tuple(b)
            self._moving_since = self._short_scroll = None
            self._span = max(32, hypot(a[0] - b[0], a[1] - b[1]))
            self._base_crop = self.crop
            return
        if contacts != self._pair:
            out.extend(self.cancel())
            return
        if self._state == "scroll":
            self._scroll(mid, out)
            return
        if self._state == "pan":
            self._magnify(mid, self._span, out)
            return
        span = max(32, hypot(a[0] - b[0], a[1] - b[1]))
        if self._state == "pair":
            self._short_scroll = None
            state = self._classify_pair(when, a, b, mid, span)
            if not state:
                return
            if state == "scroll":
                self._start_scroll(mid, out)
                return
            self._state = state
            if state == "pan":
                span = self._span
        # A pinch always stays local until both fingers lift, including
        # vertical translation after spreading and any return to 1x.
        self._magnify(mid, span, out)

    def _classify_pair(self, when, a, b, mid, span):
        # Only called until intent is locked. With a diagonal grip even a
        # straight swipe can change span significantly if one finger leads.
        (x0, y0), (x1, y1) = self._origins
        ax, ay = a[0]-x0, a[1]-y0
        bx, by = b[0]-x1, b[1]-y1
        da, db = hypot(ax, ay), hypot(bx, by)
        spread = abs(span - self._span)
        threshold = max(10, min(18, self._span * .04))
        if max(da, db) < 5:
            self._moving_since = None
            return None
        if self._moving_since is None:
            self._moving_since = when
        if min(da, db) < max(3, .12 * max(da, db)):
            # Type B slots may arrive in separate reports. A single early
            # report cannot start a pinch around a stationary finger.
            if when - self._moving_since >= _PAIR_SKEW_US and spread >= threshold * 1.5:
                return "pinch"
            return None
        dx, dy = mid[0] - self._anchor[0], mid[1] - self._anchor[1]
        travel = hypot(dx, dy)
        dot = ax*bx + ay*by
        if dot >= .30 * da * db:
            zoomed = self._base_crop != FULL_CROP
            # Two fingers moving together keep the initial scale. Waiting
            # before moving reserves a vertical pan on a magnified view.
            if self.view_only or (zoomed and (
                    self._moving_since - self._pair_since >= _PAN_HOLD_US
                    or abs(dy) < abs(dx) * 1.45)):
                return "pan" if zoomed and travel >= _PAIR_TRAVEL else None
            if ay * by > 0 and abs(dy) >= abs(dx):
                if abs(dy) >= _PAIR_TRAVEL:
                    return "scroll"
                if abs(dy) >= 5 and spread <= 2:
                    # Do not send a wheel step for a small shared drift at
                    # pinch onset. A genuine short swipe survives on release.
                    self._short_scroll = mid
            return None
        if dot <= -.45 * da * db:
            return "pinch" if spread >= threshold else None
        # Angled movement needs stronger evidence than an opposed pinch.
        if spread >= max(28, 2 * threshold, travel):
            return "pinch"
        return None

    def _start_scroll(self, mid, out):
        self._state = "scroll"
        if self.mode == "direct":
            out.append(self._point(self._anchor))
        self._scroll(mid, out)

    def _scroll(self, mid, out):
        dy = mid[1] - self._last[1]
        if abs(dy) < 1:
            return
        self._last = mid
        out.append({"t": "wheel", "dy": max(-1200, min(1200, round(dy * 3.5)))})

    def _magnify(self, mid, span, out):
        # Compute each view from the original gesture. Repeated rounding,
        # skipped intermediate updates and asynchronous display acks never
        # accumulate drift. The original source point follows the midpoint.
        x, y, w, h = self.rect
        left, top, size, _ = self._base_crop
        new = size
        if self._state == "pinch":
            new = max(_MIN_CROP, round(size * self._span / span))
            if new >= CROP_UNITS * .98:
                new = CROP_UNITS
        edge = CROP_UNITS - new
        left += round(((self._anchor[0] - x) * size - (mid[0] - x) * new) / (w - 1))
        top += round(((self._anchor[1] - y) * size - (mid[1] - y) * new) / (h - 1))
        crop = (max(0, min(left, edge)), max(0, min(top, edge)), new, new)
        if crop == self.crop:
            return
        self.crop = crop
        # Keep the freshest view and still consume every lift in this read.
        if self._crop_index is not None:
            del out[self._crop_index]
        self._crop_index = len(out)
        out.append(dict(t="crop", x=crop[0], y=crop[1], w=new, h=new))

    def _report(self, when, out):
        slots = tuple(self._ids) if self._mt else ((None,) if self._keys else ())
        if (self._state == "pair" and self._short_scroll and len(slots) < 2
                and all((slot, self._ids.get(slot)) in self._pair for slot in slots)):
            self._start_scroll(self._short_scroll, out)
        if not slots:
            if self._state == "typing":
                self._keyboard((), (), out)
            else:
                self._finish(when, out)
            return
        if self._state == "ignore":
            return
        if len(slots) > 2 or self._mt_reports > 1:
            # The SingWon is protocol B. Never click ambiguous legacy contacts.
            out.extend(self.cancel(interrupt=True))
            return
        points = [self._xy.get(slot, (None, None)) for slot in slots]
        if len(points) == 1 and None in points[0]:
            points[0] = self._xy[None]
        if any(None in p for p in points):
            out.extend(self.cancel(interrupt=True))
            return
        contacts = tuple((slot, self._ids.get(slot)) for slot in slots)
        if (self._state == "typing" or
                (self._state == "idle" and points[0][1] >= self.rect[1]+self.rect[3])):
            if self._keyboard(contacts, points, out):
                return
        if len(slots) == 2:
            self._two_fingers(when, contacts, points, out)
        elif self._state == "idle":
            self._start(when, contacts[0], tuple(points[0]), out)
        elif self._state in _TWO_FINGERS or contacts[0] != self._contact:
            out.extend(self.cancel(interrupt=True))
        else:
            self._move(when, tuple(points[0]), out)

    def feed(self, data: bytes) -> list[dict]:
        self.last_hit = None
        self._crop_index = None
        data = self._partial + data
        stop = len(data) // INPUT_EVENT.size * INPUT_EVENT.size
        self._partial = data[stop:]
        out = []
        for sec, us, kind, code, value in INPUT_EVENT.iter_unpack(memoryview(data)[:stop]):
            if self._lost:
                if kind == EV_SYN and code == SYN_REPORT:
                    self._lost = False
                    self._reset()
                continue
            if kind == EV_ABS:
                if code == MT_SLOT:
                    if 0 <= value < 64:
                        self._slot = value
                    else:
                        out.extend(self.cancel(interrupt=True))
                        self._lost = True
                elif code == MT_ID:
                    self._mt = True
                    if value < 0:
                        self._ids.pop(self._slot, None)
                    else:
                        self._ids[self._slot] = value
                elif code in self._axes:
                    slot = self._slot if code in (MT_X, MT_Y) else None
                    xy = self._xy.setdefault(slot, [None, None])
                    xy[int(code in (ABS_Y, MT_Y))] = self._scale(code, value)
            elif kind == EV_KEY and code in (BTN_LEFT, BTN_TOUCH):
                if value == 1:
                    self._keys.add(code)
                elif value == 0:
                    self._keys.discard(code)
            elif kind == EV_SYN:
                if code == SYN_DROPPED:
                    out.extend(self.cancel(interrupt=True))
                    self._lost = True
                elif code == SYN_MT_REPORT:
                    self._mt_reports += 1
                elif code == SYN_REPORT:
                    self._report(sec * 1_000_000 + us, out)
                    self._mt_reports = 0
                    if out and out[-1]["t"] in _BUTTON_ACTIONS:
                        break  # No stale touches through a local layout change.
        return out
