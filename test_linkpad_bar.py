"""Hit areas and rendering must agree at all letterbox heights."""
import string
import unittest

try:
    import linkpad_bar as bar
except ModuleNotFoundError as exc:
    if exc.name != "PIL":
        raise
    raise unittest.SkipTest("Pillow is required for the LinkPad overlay") from exc

from linkpad_touch import INPUT_EVENT, LinkTouch, HEIGHT, WIDTH


def tap(button):
    x, y, w, h, _ = button
    return b"".join(INPUT_EVENT.pack(0, 0, *event) for event in (
        (1, 330, 1), (3, 0, x + w // 2), (3, 1, y + h // 2), (0, 0, 0),
        (1, 330, 0), (0, 0, 0)))


class BarTests(unittest.TestCase):
    def test_control_layout(self):
        rgba, buttons = bar.render_bar(192, "direct", "balanced")
        self.assertEqual(set(rgba[3::4]), {255})
        self.assertEqual({b[4] for b in buttons}, {"exit", "fit", "mode", "esc", "tab", "ctrl+c",
                                                  "ctrl+v", "switch", "win", "quality", "keyboard", "dial"})
        self.assertNotEqual(rgba, bar.render_bar(192, "pad", "balanced")[0])
        self.assertNotEqual(rgba, bar.render_bar(192, "direct", "sharp")[0])

    def test_rendered_dial_turns_clockwise_down_and_counterclockwise_up(self):
        for h in (112, 144, 192):
            _, buttons = bar.render_bar(h, "direct", "fast")
            x, y, w, bh, _ = next(b for b in buttons if b[4] == "dial")
            self.assertEqual(w, bh)
            self.assertTrue(100 <= w <= h)
            if h == 192:
                self.assertEqual(w, 160)
            touch = LinkTouch(None, (0, h, WIDTH, HEIGHT - h*2), buttons=buttons, native_touch=True)
            cx, cy, r = x+w//2, y+bh//2, round(w*.36)
            stream = b"".join(INPUT_EVENT.pack(0, 0, *event) for event in (
                (1,330,1), (3,0,cx+r), (3,1,cy), (0,0,0),
                (3,0,cx), (3,1,cy+r), (0,0,0),
                (3,0,cx+r), (3,1,cy), (0,0,0), (1,330,0), (0,0,0)))
            self.assertEqual(touch.feed(stream), [dict(t="wheel",dy=-480), dict(t="wheel",dy=480)])

    def test_view_only(self):
        for keyboard in (False, True):
            _, buttons = bar.render_bar(192, "pad", "fast", keyboard, control=False)
            self.assertEqual({b[4] for b in buttons}, {"exit", "fit", "quality"})

    def test_zoom_reset_stays_in_place_and_only_sends_local_action(self):
        for h in (64, 112, 128, 192, 340):
            positions = set()
            for mode, control in (("direct", True), ("pad", True), ("direct", False)):
                _, buttons = bar.render_bar(h, mode, "balanced", control=control)
                fit, = [b for b in buttons if b[4] == "fit"]
                positions.add(fit)
                touch = LinkTouch(None, (0, h, WIDTH, HEIGHT-2*h), mode=mode,
                                  buttons=buttons, native_touch=control)
                self.assertEqual(touch.feed(tap(fit)), [{"t": "fit"}])
            self.assertEqual(len(positions), 1)

    def test_keyboard_modes(self):
        for shift, chars in ((False, string.ascii_lowercase + string.digits + ";,./"),
                             (True, string.ascii_uppercase + "!@#$%^&*():<>?")):
            _, buttons = bar.render_bar(192, "direct", "sharp", True, shift=shift)
            self.assertEqual({b[4] for b in buttons},
                             {"shift", "language", "keyboard", "exit", "enter", "space", "backspace",
                              "esc", "tab", "delete", "left", "right", "up", "down"}
                             | {"text:" + c for c in chars})

    def test_no_overlap_and_every_target_reaches_touch_handler(self):
        for h in (0, 60, 64, 96, 112, 128, 143, 144, 192, 212, 256, 340):
            for keyboard in (False, True):
                rgba, buttons = bar.render_bar(h, "direct", "fast", keyboard)
                self.assertEqual(len(rgba), WIDTH * h * 4)
                if h < 64:
                    self.assertFalse(buttons)
                    continue
                rect = (0, 0, WIDTH, 1152) if h == 340 else (0, h, WIDTH, HEIGHT - h * 2)
                touch = LinkTouch(None, rect, buttons=buttons)
                self.assertEqual("keyboard" in {b[4] for b in buttons}, h >= 112)
                self.assertEqual("dial" in {b[4] for b in buttons}, h >= 112 and (not keyboard or h < 144))
                for i, button in enumerate(buttons):
                    x, y, w, bh, key = button
                    self.assertTrue(0 <= x < x+w <= WIDTH)
                    self.assertTrue(HEIGHT-h <= y < y+bh <= HEIGHT)
                    for ax, ay, aw, ah, _ in buttons[:i]:
                        self.assertTrue(x+w <= ax or ax+aw <= x or y+bh <= ay or ay+ah <= y)
                    if key == "dial":
                        self.assertEqual(touch.feed(tap(button)), [])
                        continue
                    msg, = touch.feed(tap(button))
                    self.assertEqual(msg.get("key", msg["t"]),
                                     {"ctrl+c": "copy", "ctrl+v": "paste", "win": "desktop"}
                                     .get(key, key.split(":", 1)[0]))
                    if key.startswith("text:"):
                        self.assertEqual(msg["text"], key[5:])

    def test_full_keyboard_uses_gapless_cells(self):
        data, keys = bar.render_bar(340, "direct", "fast", keyboard=True)
        pitch = (340 - bar.keyboard_header(340, False)) // 3
        self.assertEqual(sum(b[2] * b[3] for b in keys), 2000 * 3 * pitch)
        self.assertTrue(all(b[2] >= 100 and b[3] == pitch for b in keys))
        self.assertIs(data, bar.render_bar(340, "pad", "balanced", keyboard=True)[0])

    def test_tablet_keyboard_targets_are_large_and_stable(self):
        positions = None
        for shift, zh, night in ((False, True, False), (False, False, False), (True, False, False),
                                 (False, True, True), (False, False, True), (True, False, True)):
            _, keys = bar.render_bar(bar.KEYBOARD_HEIGHT, "direct", "fast", True, True, shift, zh, night)
            cells = [b[:4] for b in keys]
            if positions is None:
                positions = cells
            self.assertEqual(cells, positions)
            self.assertEqual(len({b[1] for b in keys}), 6)
            self.assertEqual(sum(w*h for x,y,w,h in cells), 2016 * (816-96))
            self.assertEqual(sum(1 for b in keys if b[1]==816),12)
            self.assertEqual(sum(1 for b in keys if b[4].startswith("text:") and b[4][-1].isalpha()
                                 and b[2:4] == (168, 134)), 26)
            touch = LinkTouch(None, (384,0,1280,720), buttons=keys)
            for i,(x,y,w,h,action) in enumerate(keys):
                self.assertTrue(0<=x<x+w<=2048 and 816<=y<y+h<=1536)
                self.assertTrue(w>=164 and h>=(80 if y==816 else 110))
                for a,b,c,d in cells[:i]:
                    self.assertTrue(x+w<=a or a+c<=x or y+h<=b or b+d<=y)
                msg, = touch.feed(tap(keys[i]))
                self.assertEqual(msg.get("key", msg["t"]), action.split(":",1)[0])
                if action.startswith("text:"):
                    self.assertEqual(msg["text"],action[5:])

    def test_warning_is_local_and_limited_to_one_row(self):
        self.assertEqual(len(bar.warning_strip("offline")), 44 * WIDTH * 4)
        self.assertNotEqual(bar.warning_strip("offline"), bar.warning_strip("blocked"))
        with self.assertRaises(KeyError):
            bar.warning_strip("unexpected remote text")

    def test_reject_invalid_geometry_before_allocating(self):
        for height in (HEIGHT + 1, -1, 0.5):
            with self.assertRaises(ValueError):
                bar.render_bar(height, "pad", "balanced")
