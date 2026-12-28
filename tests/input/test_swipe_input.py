"""Offline replay of evdev frames; no display or physical touch device."""
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import swipe_input as si


def frame(ms, *events):
    return b"".join(si.INPUT_EVENT.pack(ms // 1000, ms % 1000 * 1000, *event)
                    for event in (*events, (0, 0, 0)))


def gesture(dx, dy, duration=160):
    return (frame(0, (1, 330, 1), (3, 0, 780), (3, 1, 730))
            + frame(duration // 2, (3, 0, 780 + dx), (3, 1, 730 + dy))
            + frame(duration, (1, 330, 0)))


class TestSwipe(unittest.TestCase):
    def test_flick_drag_tap_and_exit(self):
        r, w = os.pipe()
        try:
            parser = si.SwipeInput(r)
        finally:
            os.close(r)
            os.close(w)
        events = gesture(6, -100) + gesture(18, 330, 900) + gesture(5, 5) + gesture(280, 80, 600)
        self.assertEqual(parser.feed(events), ["next", "prev", "pause", "exit"])

    def test_noise_and_long_press(self):
        stream = gesture(0, 40) + gesture(80, 77) + gesture(200, 199) + gesture(0, 5, 620)
        self.assertEqual(si.SwipeInput(None).feed(stream), [])

    def test_slot_split_and_duplicate_abs(self):
        payload = (frame(0, (3, 47, 1), (3, 57, 3), (3, 53, 412), (3, 54, 560),
                         (1, 330, 1), (3, 0, 412), (3, 1, 560))
                   + frame(55, (3, 54, 160), (3, 1, 160))
                   + frame(101, (3, 57, -1), (1, 330, 0)))
        p = si.SwipeInput(None)
        self.assertEqual([a for c in payload for a in p.feed(bytes([c]))], ["next"])

    def test_multi_cancel_and_recovery(self):
        data = (frame(0, (3, 57, 1), (3, 53, 300), (3, 54, 460))
                + frame(40, (3, 47, 1), (3, 57, 2))
                + frame(60, (3, 57, -1), (3, 47, 0), (3, 54, 1200))
                + frame(100, (3, 57, -1))
                + frame(140, (3, 57, 6), (3, 54, 800))
                + frame(190, (3, 57, -1)))
        self.assertEqual(si.SwipeInput(None).feed(data), ["pause"])

    def test_stale_release_dropped_and_return(self):
        stream = (frame(0, (1, 330, 0), (3, 57, -1))
                  + frame(20, (1, 330, 1)) + frame(30, (0, 3, 0)) + frame(60, (1, 330, 0))
                  + frame(100, (1, 272, 1), (3, 0, 555), (3, 1, 610))
                  + frame(130, (3, 1, 200)) + frame(160, (3, 1, 610)) + frame(180, (1, 272, 0)))
        self.assertEqual(si.SwipeInput(None).feed(stream), [])

    def test_ioctl_scale(self):
        def ioctl(fd, code, buf):
            self.assertEqual(fd, 42)
            self.assertIn(code, (0x80184540, 0x80184541, 0x80184575, 0x80184576))
            si._ABSINFO.pack_into(buf, 0, 0, 0, 8191, 0, 0, 0)

        with patch.object(si, "fcntl", SimpleNamespace(ioctl=ioctl)):
            parser = si.SwipeInput(42)
        self.assertEqual(parser.feed(gesture(0, 200) + gesture(0, 600)), ["prev"])
