"""evdev controls owned only by the launcher during a desktop handoff."""
import os
import time

from swipe_input import (BTN_LEFT, BTN_TOUCH, EV_ABS, EV_KEY, EV_SYN,
                         INPUT_EVENT, MT_ID, SYN_DROPPED, SYN_REPORT, SeekPreview, SwipeInput)

EV_REL, REL_X, REL_Y, REL_WHEEL = 2, 0, 1, 8
_KEYS = {
    1: "exit", 14: "exit", 102: "exit", 158: "exit", 172: "exit", 174: "exit", 273: "exit",
    28: "pause", 57: "pause", 96: "pause", 164: "pause", 352: "pause",
    103: "prev", 165: "prev", 108: "next", 163: "next",
    105: "skip -10", 106: "skip 10", 23: "progress",  # Left, right, I
}


def _devices():
    """Prefer the panel's absolute pointer, never its auxiliary keyboard."""
    with open("/proc/bus/input/devices", encoding="utf-8", errors="replace") as f:
        blocks = f.read().split("\n\n")
    panels, remotes = [], []
    for block in blocks:
        lines = block.splitlines()
        name = next((s[8:].strip('"').lower() for s in lines if s.startswith("N: Name=")), "")
        handlers = next((s[12:].split() for s in lines if s.startswith("H: Handlers=")), [])
        event = next((h for h in handlers if h.startswith("event") and h[5:].isdigit()), None)
        if not event:
            continue
        path = "/dev/input/" + event
        mouse = any(h.startswith("mouse") for h in handlers)
        if any(n in name for n in ("singwon", "touchscreen", "touch screen", "multi-touch")):
            if mouse:
                panels.append(("singwon" not in name, path))
        elif (mouse or name.startswith(("esp32-tv-remote", "rk3528-web-touchpad-kb"))
              or ("kbd" in handlers and ("sysrq" in handlers or "keyboard" in name))):
            # 'kbd' alone includes the board's power button and PWM receiver.
            remotes.append(path)
    return [path for _, path in sorted(panels)], remotes


def find_touch_device():
    """Absolute touch only. LinkPad must never read a keyboard as a touch panel."""
    panels, _ = _devices()
    if not panels:
        raise OSError("Touch input unavailable")
    return panels[0]


class _Buttons:
    """One decoder per node, so held keys and wheel bursts never mix devices."""
    def __init__(self, feed, width=1360):
        self.feed_mode = feed
        self.width = width
        self.sync_lost = False
        self.last_wheel = None
        self.last_hover = None
        self.down = self.drag = None

    def cancel(self):
        previewed = self.drag is not None
        self.down = self.drag = None
        return ["cancel_seek"] if previewed else []

    def _preview(self, now, actions, final=False):
        # REL_X is cumulative from the *original* press, even on reversal.
        # The player snapshots the media clock on the first preview.
        delta = max(-1000, min(1000, round(self.dx * 1250 / self.width)))
        if self.drag.update(now, delta, final=final):
            actions.append(f"drag {delta}")

    def _move(self, now, dx, dy, actions):
        if self.down is None:
            if self.last_hover is None or not 0 <= now - self.last_hover < 400_000:
                self.last_hover = now
                actions.append("progress")
            return
        self.dx += dx
        self.dy += dy
        if not self.drag and max(abs(self.dx), abs(self.dy)) >= 8:
            if abs(self.dx) < 1.25 * abs(self.dy):
                self.cancel()  # A vertical drag is neither a tap nor a seek.
                return
            self.drag = SeekPreview()
        if self.drag:
            self._preview(now, actions)

    def _left(self, now, value, actions):
        if value == 1 and self.down is None:
            self.down = now
            self.dx = self.dy = 0
        elif value == 0 and self.down is not None:
            if now < self.down:
                actions.extend(self.cancel())
            elif self.drag:
                self._preview(now, actions, final=True)
                actions.append("drop")
            elif now - self.down <= 350_000:
                actions.append("pause")
            self.down = self.drag = None

    def feed(self, raw):
        actions = []
        dx = dy = 0
        for sec, usec, kind, code, value in INPUT_EVENT.iter_unpack(raw):
            if kind == EV_SYN and code == SYN_DROPPED:
                dx = dy = 0
                actions.extend(self.cancel())
                self.sync_lost = True
            if self.sync_lost:
                if kind == EV_SYN and code == SYN_REPORT:
                    self.sync_lost = False
                continue
            if not self.feed_mode:
                # Only a *new* contact or key down. Ignore the release from
                # launching playback/sleep, motion, scrolling and auto-repeat.
                if ((kind == EV_KEY and value == 1 and
                     (0 < code < 256 or code in (BTN_TOUCH, BTN_LEFT, 273, 274, 352)))
                        or (kind == EV_ABS and code == MT_ID and value >= 0)):
                    return ["exit"]
                continue
            now = sec * 1_000_000 + usec
            # Group both axes of one mouse report before judging its direction.
            if kind == EV_REL and code in (REL_X, REL_Y):
                if code == REL_X:
                    dx += value
                else:
                    dy += value
                continue
            if dx or dy:
                self._move(now, dx, dy, actions)
                dx = dy = 0
            if kind == EV_KEY and code == BTN_LEFT:
                self._left(now, value, actions)
            elif kind == EV_KEY and value == 1 and code in _KEYS:
                action = _KEYS[code]
                if action != "progress":
                    actions.extend(self.cancel())
                actions.append(action)
                if action == "exit":
                    break
            elif (kind, code) == (EV_REL, REL_WHEEL) and value:  # Ignore duplicate HI_RES.
                up = value > 0
                # The phone emits many consecutive reports for one two-finger swipe.
                if (not self.last_wheel or up != self.last_wheel[1]
                        or not 0 <= now - self.last_wheel[0] < 180_000):
                    actions.extend(self.cancel())
                    actions.append("prev" if up else "next")
                self.last_wheel = now, up
        if dx or dy:
            self._move(now, dx, dy, actions)
        return actions


class SessionInputs:
    """Keep all remote fds open together, and rescan after a BLE reconnect."""
    def __init__(self, *, feed=False, width=1360):
        self.feed = feed
        self.width = width
        self.streams = {}
        self.rescan = 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._close()

    def _close(self):
        for stream, _ in self.streams.values():
            stream.close()
        self.streams.clear()
        self.rescan = 0

    def cancel_gestures(self):
        """Forget outstanding presses when the player replaces a clip."""
        for _, decoder in self.streams.values():
            decoder.cancel()

    def fds(self):
        now = time.monotonic()
        if now >= self.rescan:
            self.rescan = now + .5
            try:
                panels, remotes = _devices()
            except OSError:
                return list(self.streams)
            paths = {stream.name for stream, _ in self.streams.values()}
            for path in panels + remotes:
                if path in paths:
                    continue
                if path in panels and any(d.down is not None for _, d in self.streams.values()):
                    continue  # Finish the remote gesture before transferring input.
                try:
                    stream = open(path, "rb", buffering=0)
                except OSError:
                    continue  # Removed between enumeration and open.
                fd = stream.fileno()
                if path in panels:
                    # Leave unrelated keyboards alone on the original touchscreen.
                    self._close()
                    self.streams[fd] = stream, SwipeInput(fd) if self.feed else _Buttons(False)
                    self.rescan = float("inf")
                    break
                self.streams[fd] = stream, _Buttons(self.feed, self.width)
        return list(self.streams)

    def actions(self, fd):
        stream, decoder = self.streams[fd]
        try:
            raw = os.read(fd, INPUT_EVENT.size * 64)
        except BlockingIOError:
            return []
        except OSError:  # ENODEV on unplug. Keep other controls responsive.
            raw = b""
        if raw:
            actions = decoder.feed(raw)
            # ESP32 keys and pointer arrive on separate fds. Changing clips
            # while the button is held must disarm the old release.
            if self.feed and any(a != "progress" for a in actions):
                for _, other in self.streams.values():
                    if other is not decoder:
                        actions[:0] = other.cancel()
            return actions
        del self.streams[fd]
        stream.close()
        self.rescan = 0
        return decoder.cancel()
