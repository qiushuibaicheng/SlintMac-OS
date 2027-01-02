"""Offline evdev replay. No contact with Windows or the physical touchscreen."""
from math import cos, radians, sin
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import linkpad_touch as lp


def frame(ms, *events):
    return b"".join(lp.INPUT_EVENT.pack(ms // 1000, ms % 1000 * 1000, *event)
                    for event in (*events, (0, 0, 0)))


def tap(x, y, duration=60):
    return (frame(0, (1, 330, 1), (3, 0, x), (3, 1, y))
            + frame(duration, (1, 330, 0)))


def down(slot, x, y):
    return ((3, 47, slot), (3, 57, slot + 1), (3, 53, x), (3, 54, y))


def up(slot):
    return ((3, 47, slot), (3, 57, -1))


def move(slot, x, y):
    return ((3, 47, slot), (3, 53, x), (3, 54, y))


def types(out):
    return [m["t"] for m in out]


class TouchTests(unittest.TestCase):
    def test_dial_turns_are_directional_bounded_and_coalesced(self):
        for width, mode in ((100, "pad"), (160, "direct")):
            dial = (1080-width//2, 1440-width//2, width, width, "dial")
            touch = lp.LinkTouch(None, buttons=[dial], mode=mode, native_touch=True)
            radius = round(width * .36)
            start = frame(0, *down(0, 1080+radius, 1440))
            for direction in (1, -1):
                # Four fast turns across the angle wrap in a single evdev read.
                stream = start
                for i in range(1, 33):
                    a = radians(i * 45 * direction)
                    stream += frame(i*8, (3, 53, 1080+round(radius*cos(a))),
                                    (3, 54, 1440+round(radius*sin(a))))
                messages = touch.feed(stream + frame(280, *up(0)))
                self.assertLess(len(messages), 10)
                self.assertTrue(all(m["t"] == "wheel" and 0 < -m["dy"]*direction <= 1200
                                    for m in messages))
                self.assertEqual(sum(m["dy"] for m in messages), -direction * 4 * 16 * 120)

    def test_dial_slow_turn_reversal_and_tremor(self):
        touch = lp.LinkTouch(None, buttons=[(1000,1360,160,160,"dial")])
        self.assertEqual(touch.feed(frame(0, *down(0,1140,1440))), [])
        for i, y in enumerate((1442, 1438, 1441, 1440)):
            self.assertEqual(touch.feed(frame(i+1, (3,54,y))), [])
        # Tiny changes accumulate even if each arrives in its own read.
        messages = []
        for i in range(1, 91):
            messages.extend(touch.feed(frame(i*20, (3,53,1080+round(60*cos(radians(i)))),
                                             (3,54,1440+round(60*sin(radians(i)))))))
        self.assertTrue(all(m["dy"] < 0 for m in messages))
        self.assertLess(abs(sum(m["dy"] for m in messages)+480), 31)
        reverse = (frame(1900, (3,53,1140), (3,54,1440)) +
                   frame(1950, (3,53,1080), (3,54,1500)) + frame(2000,*up(0)))
        up_msg, down_msg = touch.feed(reverse)
        self.assertGreater(up_msg["dy"], 0)
        self.assertLess(down_msg["dy"], 0)

    def test_dial_taps_centre_crossings_swipes_and_cancel_do_not_escape(self):
        touch = lp.LinkTouch(None, buttons=[(1000,1360,160,160,"dial")], native_touch=True)
        self.assertEqual(touch.feed(tap(1080,1440) + tap(1080,1500,700)), [])
        start = frame(0,*down(0,1080,1500))
        for mid in (frame(10,(3,54,1440)), frame(10,(3,54,1000)),
                    frame(10,*down(1,900,800)) + frame(12,*up(1),(3,47,0)),
                    frame(10,(0,3,0)), b""):
            stream = start + mid + frame(30,(3,54,1370)) + frame(40,*up(0))
            self.assertEqual(touch.feed(stream), [])
        touch.feed(start)
        self.assertEqual(touch.cancel(), [])
        self.assertEqual(touch.feed(frame(60,(3,53,1140),(3,54,1440)) + frame(70,*up(0))), [])
        touch.feed(start)
        touch.buttons = ()
        self.assertEqual(touch.feed(frame(60,(3,53,1140),(3,54,1440)) + frame(70,*up(0))), [])
        self.assertEqual(types(touch.feed(frame(100,*down(0,350,600)) + frame(130,*up(0)))),
                         ["finger", "finger"])

    def test_native_press_immediate_and_coalesced_motion_ends_at_last_point(self):
        touch = lp.LinkTouch(None, native_touch=True)
        start, = touch.feed(frame(0, *down(0, 0, 192)))
        self.assertEqual(start, dict(t="finger", phase="start", x=0, y=0))
        stream = (frame(1, (3, 53, 1)) + frame(6, (3, 53, 80), (3, 54, 555))
                  + frame(10, (3, 53, 2047), (3, 54, 1400)) + frame(50, *up(0)))
        move, end = touch.feed(stream)
        self.assertEqual(move, dict(t="finger", phase="move", x=1, y=1))
        self.assertEqual(end, dict(move, phase="end"))
        self.assertEqual(touch.cancel(), [])

    def test_native_long_press_and_repeated_tap_leave_clicks_to_windows(self):
        touch = lp.LinkTouch(None, native_touch=True)
        messages = touch.feed(tap(340, 425, 800) + tap(350, 421))
        self.assertEqual([m["phase"] for m in messages], ["start", "end"] * 2)
        self.assertEqual([touch.cursor(m) for m in messages], [(340,425)]*2 + [(350,421)]*2)

    def test_native_second_contact_cancels_then_scrolls_once(self):
        touch = lp.LinkTouch(None, native_touch=True)
        stream = (frame(0, *down(0, 300, 600)) + frame(8, (3, 53, 312))
                  + frame(16, *down(1, 500, 600))
                  + frame(30, (3, 54, 575), (3, 47, 0), (3, 54, 575))
                  + frame(40, *up(1)) + frame(45, (3, 47, 0), (3, 54, 565))
                  + frame(60, *up(0)))
        messages = touch.feed(stream)
        self.assertEqual([m.get("phase",m["t"]) for m in messages],
                         ["start","move","cancel","point","wheel"])
        self.assertEqual(messages[2], dict(messages[1], phase="cancel"))
        self.assertEqual(touch.cursor(messages[3]), (406,600))
        self.assertEqual(messages[4]["dy"], -88)

    def test_native_contact_loss_and_layout_change_never_become_clicks(self):
        touch = lp.LinkTouch(None, native_touch=True)
        stream = (frame(0, *down(0, 300, 600)) + frame(10, (0, 3, 0))
                  + frame(20, *up(0)))
        self.assertEqual([m["phase"] for m in touch.feed(stream)], ["start","cancel"])
        touch.feed(frame(30, *down(0, 400, 700)))
        self.assertEqual(touch.cancel(), [dict(t="release")])
        self.assertEqual(touch.cancel(), [])
        self.assertEqual(touch.feed(frame(40, (3, 53, 700)) + frame(52, *up(0))), [])

    def test_native_mode_keeps_local_gestures_keyboard_and_pad(self):
        touch = lp.LinkTouch(None, native_touch=True, buttons=[(260,1350,160,130,"text:k")])
        self.assertEqual(touch.feed(tap(318,1400)), [dict(t="text", text="k")])
        stream = (frame(0, *down(0, 620, 1400)) + frame(10, (3, 54, 950))
                  + frame(33, *up(0)))
        self.assertEqual(touch.feed(stream), [dict(t="exit")])
        touch.mode = "pad"
        self.assertEqual(touch.feed(frame(40,*down(0,650,825)) + frame(100,*up(0))),
                         [dict(t="click", button="left")])

    def test_click_four_corners_and_inverse_cursor_mapping(self):
        for rect in ((0, 192, 2048, 1152), (448, 0, 1152, 1536)):
            touch = lp.LinkTouch(None, rect)
            x, y, w, h = rect
            for u in (0, 1):
                for v in (0, 1):
                    pos = x + u * (w - 1), y + v * (h - 1)
                    point, click = touch.feed(tap(*pos))
                    self.assertEqual(point, {"t": "point", "x": u, "y": v})
                    self.assertEqual(touch.cursor(point), pos)
                    self.assertEqual(click, {"t": "click", "button": "left"})

    def test_cursor_invalid_and_hidden(self):
        touch = lp.LinkTouch(None)
        for payload in (None, {}, [], {"x": "0", "y": 1}, {"x": False, "y": 0},
                        {"x": 1.1, "y": .2}, {"x": float("nan"), "y": .5}):
            self.assertIsNone(touch.cursor(payload))

    def test_crop_bars_do_not_fall_through(self):
        self.assertEqual(lp.LinkTouch(None).feed(tap(500, 191) + tap(500, 1344)), [])
        self.assertEqual(lp.LinkTouch(None, (500, 0, 1048, 1536)).feed(tap(25, 600)), [])

    def test_one_byte_at_a_time_and_no_click_from_launching_finger(self):
        stream = (frame(0, (3, 54, 300), *up(0), (1, 330, 0))
                  + frame(2, *down(1, 530, 700), (1, 330, 1), (3, 0, 530), (3, 1, 700))
                  + frame(118, (3, 53, 535), (3, 0, 535))
                  + frame(502, *up(1), (1, 330, 0)))
        touch = lp.LinkTouch(None)
        messages = [m for b in stream for m in touch.feed(bytes([b]))]
        self.assertEqual(types(messages), ["point", "click"])
        self.assertEqual(messages[-1]["button"], "right")

    def test_drag_clamps_and_keeps_order_when_coalescing(self):
        stream = (frame(0, *down(0, 250, 420)) + frame(10, (3, 53, 268))
                  + frame(21, (3, 53, 300)) + frame(39, (3, 54, 1380))
                  + frame(84, *up(0)))
        touch = lp.LinkTouch(None)
        messages = touch.feed(stream)
        self.assertEqual(types(messages), ["point", "down", "point", "up"])
        self.assertEqual(touch.cursor(messages[0]), (250, 420))
        self.assertEqual(touch.cursor(messages[2]), (300, 1343))

    def test_double_tap_no_press_latch(self):
        stream = tap(540, 420) * 2
        self.assertEqual(types(lp.LinkTouch(None).feed(stream)), ["point", "click"] * 2)

    def test_gesture_started_in_bar_never_triggers_pc_input(self):
        touch = lp.LinkTouch(None, buttons=[(500, 1380, 200, 140, "esc")])
        for to, result in (((560, 1200), ["exit"]), ((850, 1310), []), ((595, 1420), [])):
            stream = (frame(0, *down(0, 560, 1450))
                      + frame(42, (3, 53, to[0]), (3, 54, to[1])) + frame(100, *up(0)))
            self.assertEqual(types(touch.feed(stream)), result)
        touch.rect = (0, 0, 2048, 1536)
        stream = frame(0, *down(0, 1000, 1520)) + frame(20, (3, 54, 900)) + frame(40, *up(0))
        self.assertEqual(touch.feed(stream), [{"t": "exit"}])

    def test_shortcuts_and_local_buttons(self):
        for action, key in (("esc", "esc"), ("tab", "tab"), ("win", "desktop"),
                            ("ctrl+c", "copy"), ("ctrl+v", "paste"), ("switch", "switch")):
            touch = lp.LinkTouch(None, buttons=[(300, 1350, 160, 130, action)])
            self.assertEqual(touch.feed(tap(380, 1420)), [{"t": "key", "key": key}])
        # Crop commands are generated from touch geometry, never from buttons.
        self.assertIn("crop", lp.LOCAL_ACTIONS)
        self.assertIn("fit", lp.LOCAL_ACTIONS)
        for action in lp.LOCAL_ACTIONS - {"crop"}:
            touch = lp.LinkTouch(None, buttons=[(300, 1350, 160, 130, action)])
            self.assertEqual(touch.feed(tap(380, 1420) + tap(380, 600)), [{"t": action}])
        touch = lp.LinkTouch(None, buttons=[(300, 500, 160, 130, "text:a")])
        self.assertEqual(touch.feed(tap(380, 600)), [{"t": "text", "text": "a"}])

    def test_pinch_keeps_source_under_off_center_anchor_in_both_modes(self):
        for mode in ("direct", "pad"):
            t = lp.LinkTouch(None, (200,120,1601,1001), mode=mode)
            before = t._point((600,620))
            stream = (frame(0,*down(0,500,620),*down(1,700,620)) +
                      frame(8,*move(0,440,620),*move(1,760,620)) +
                      frame(16,*move(0,400,620),*move(1,800,620)) +
                      frame(24,*up(0)) + frame(32,*move(1,750,600)) + frame(40,*up(1)))
            self.assertEqual(t.feed(stream), [dict(t="crop",x=125000,y=250000,w=500000,h=500000)])
            self.assertEqual(t.crop, (125000,250000,500000,500000))
            self.assertEqual(t.cursor(before), (600,620))
            # Translated fingers move the same source point, without wheel output.
            pan = (frame(50,*down(0,400,620),*down(1,800,620)) +
                   frame(60,*move(0,560,520),*move(1,960,520)) + frame(70,*up(0),*up(1)))
            self.assertEqual(t.feed(pan), [dict(t="crop",x=75000,y=300000,w=500000,h=500000)])
            self.assertEqual(t.cursor(before), (760,520))

    def test_pinch_limits_and_snap_to_fit_preserve_local_ownership_until_lift(self):
        t = lp.LinkTouch(None)
        t.feed(frame(0,*down(0,930,700),*down(1,1130,700)))
        large, = t.feed(frame(10,*move(0,530,700),*move(1,1530,700)))
        self.assertEqual(large["w"], 333333)
        self.assertEqual(large["w"], large["h"])
        pan, = t.feed(frame(15,*move(0,0,1000),*move(1,700,1000)))
        self.assertTrue(0 <= pan["x"] <= lp.CROP_UNITS - pan["w"])
        self.assertTrue(0 <= pan["y"] <= lp.CROP_UNITS - pan["h"])
        restored, = t.feed(frame(20,*move(0,929,700),*move(1,1131,700)))
        self.assertEqual(restored, dict(t="crop",x=0,y=0,w=1000000,h=1000000))
        self.assertEqual(t.feed(frame(25,*move(0,929,750),*move(1,1131,750)) +
                                frame(30,*up(0),*up(1))), [])
        self.assertEqual(t.crop, lp.FULL_CROP)
        self.assertEqual(types(t.feed(frame(40,*down(0,530,700)) + frame(50,*up(0)))),
                         ["point","click"])

    def test_finger_drag_ends_before_moving_the_view_and_reprojects_next_tap(self):
        for native in (True, False):
            t = lp.LinkTouch(None, (200,120,1601,1001), native_touch=native)
            stream = (frame(0,*down(0,470,620)) + frame(5,*move(0,500,620)) +
                      frame(10,*down(1,700,620)) +
                      frame(20,*move(0,400,620),*move(1,800,620)) +
                      frame(30,*up(1)) + frame(35,*move(0,401,620)) + frame(40,*up(0)))
            messages = t.feed(stream)
            self.assertEqual([m.get("phase",m["t"]) for m in messages],
                             ["start","move","cancel","crop"] if native else
                             ["point","down","point","release","crop"])
            point, end = t.feed(frame(60,*down(0,1000,620)) + frame(65,*up(0)))
            self.assertEqual((point["x"], point["y"]), (.375,.5))
            self.assertEqual(t.cursor(point), (1000,620))
            self.assertEqual(end.get("phase",end["t"]), "end" if native else "click")

    def test_clip_cursor_and_taps_on_zoomed_keyboard_layout(self):
        t = lp.LinkTouch(None, (384,0,1280,720))
        t.crop = (360001,500000,500000,500000)
        for pos in ((384,0), (1663,719), (1024,360)):
            point, _ = t.feed(tap(*pos))
            self.assertEqual(t.cursor(point), pos)
        self.assertIsNone(t.cursor(dict(x=.360000,y=.8)))
        self.assertIsNone(t.cursor(dict(x=.861,y=.5)))
        self.assertIsNone(t.cursor(dict(x=.5,y=.49)))
        self.assertEqual(t._point((2047,1535)), dict(t="point",x=.860001,y=1.0))
        t.buttons = [(400,800,120,120,"fit")]
        self.assertEqual(t.feed(tap(450,830)), [{"t":"fit"}])

    def test_even_nv12_source_alignment_tracks_resolution_changes_without_drift(self):
        t = lp.LinkTouch(None)
        original = t.crop = (250000,250000,500000,500000)
        for width, height, left, top, visible_w, visible_h in (
                (1920,1080,480,270,960,540), (1280,720,320,180,640,360),
                (854,480,214,120,428,240), (1920,1080,480,270,960,540)):
            t.source_size = width, height
            for px, py, col, row in ((0,192,left,top),
                                     (2047,1343,left+visible_w-1,top+visible_h-1)):
                point, _ = t.feed(tap(px,py))
                self.assertEqual(point, dict(t="point", x=col/(width-1), y=row/(height-1)))
                self.assertEqual(t.cursor(point), (px,py))
            self.assertIsNone(t.cursor(dict(x=(left-1)/(width-1), y=.5)))
            self.assertIsNone(t.cursor(dict(x=.5, y=(top+visible_h)/(height-1))))
            self.assertEqual(t.crop, original)
        t.source_size = 854,480
        t.crop = (500000,500000,500000,500000)
        self.assertEqual(t._point((2047,1343)), dict(t="point",x=1,y=1))
        for bad in (None, (), (854,481), (0,0), (4096,2160), (None,None)):
            t.source_size = bad
            self.assertEqual(t._point((0,192)), dict(t="point",x=.5,y=.5))

    def test_pad_scales_motion_by_visible_fraction(self):
        t = lp.LinkTouch(None, mode="pad")
        stream = frame(0,*down(0,400,600)) + frame(10,*move(0,480,620)) + frame(20,*up(0))
        normal, = t.feed(stream)
        t.crop = (250000,250000,500000,500000)
        zoomed, = t.feed(stream)
        for axis in ("dx","dy"):
            self.assertAlmostEqual(zoomed[axis], normal[axis] / 2)

    def test_pinch_ignores_jitter_contact_replacement_and_lost_reports(self):
        t = lp.LinkTouch(None)
        pair = frame(0,*down(0,400,600),*down(1,600,600))
        small = frame(5,*move(0,397,601),*move(1,603,598))
        spread = frame(15,*move(0,300,600),*move(1,700,600))
        end = frame(25,*up(0),*up(1))
        for extra in (frame(10,(3,47,1),(3,57,9)), frame(10,(0,3,0)),
                      frame(10,*down(2,700,700)) + frame(11,*up(2))):
            self.assertEqual(t.feed(pair + small + extra + spread + end), [])
        self.assertEqual(t.feed(pair + small), [])
        self.assertEqual(types(t.feed(spread)), ["crop"])
        self.assertEqual(t.cancel(), [])
        self.assertEqual(t.feed(small + end), [])

    def test_scroll_and_pinch_do_not_leak_into_each_other(self):
        t = lp.LinkTouch(None)
        pair = frame(0,*down(0,500,600),*down(1,500,800))
        # One finger moves first, then the other completes the vertical spread.
        stream = (pair + frame(5,*move(1,500,812)) +
                  frame(10,*move(0,500,500),*move(1,500,900)) + frame(20,*up(0),*up(1)))
        self.assertEqual(types(t.feed(stream)), ["crop"])
        t.crop = lp.FULL_CROP
        # Once committed, a scroll stays a scroll despite uneven finger speeds.
        stream = (pair + frame(5,*move(0,500,610),*move(1,500,810)) +
                  frame(10,*move(0,500,650),*move(1,500,910)) + frame(20,*up(0),*up(1)))
        self.assertEqual(types(t.feed(stream)), ["point","wheel","wheel"])
        # Both contacts travel down-right. Ten pixels of incidental spread
        # during 17 pixels of vertical travel must not start a pinch.
        stream = (frame(0,*down(0,720,790),*down(1,960,790)) +
                  frame(1,*move(0,722,796),*move(1,964,796)) +
                  frame(2,*move(0,723,801),*move(1,969,801)) +
                  frame(3,*move(0,725,807),*move(1,975,807)) +
                  frame(10,*up(0),*up(1)))
        self.assertEqual(types(t.feed(stream)), ["point", "wheel", "wheel"])
        self.assertEqual(t.crop, lp.FULL_CROP)

    def test_scroll_with_staggered_slots_and_unequal_motion_is_not_zoom(self):
        for mode in ("direct", "pad"):
            for crop in (lp.FULL_CROP, (250000, 250000, 500000, 500000)):
                for sign in (1, -1):
                    for bx, by in ((730, 730), (600, 770), (820, 550)):
                        t = lp.LinkTouch(None, mode=mode)
                        t.crop = crop
                        t.feed(frame(0, *down(0, 600, 550), *down(1, bx, by)))
                        self.assertEqual(t.feed(frame(8, *move(0, 595, 550+sign*24))), [])
                        messages = t.feed(frame(16, *move(1, bx+5, by+sign*13)))
                        self.assertEqual(types(messages), ["point","wheel"] if mode == "direct" else ["wheel"])
                        self.assertEqual(messages[-1]["dy"], sign*65)
                        self.assertEqual(t.crop, crop)
                        self.assertEqual(t.feed(frame(33, *up(0), *up(1))), [])

    def test_shared_drift_before_pinch_does_not_send_wheel_or_click(self):
        for crop in (lp.FULL_CROP, (250000, 250000, 500000, 500000)):
            for sign in (1, -1):
                t = lp.LinkTouch(None)
                t.crop = crop
                t.feed(frame(0, *down(0, 600, 600), *down(1, 800, 600)))
                self.assertEqual(t.feed(frame(25, *move(0, 600, 606), *move(1, 800, 606))), [])
                out = t.feed(frame(33, *move(0, 600-sign*30, 610), *move(1, 800+sign*30, 610)))
                if sign < 0 and crop == lp.FULL_CROP:
                    self.assertEqual(out, [])
                else:
                    self.assertEqual(types(out), ["crop"])
                    self.assertEqual(t.crop[2], round(crop[2]*200/(200+sign*60)))
                self.assertEqual(t.feed(frame(50, *up(0)) + frame(66, *up(1))), [])

    def test_anchored_pinch_waits_only_for_the_lagging_slot(self):
        t = lp.LinkTouch(None)
        t.feed(frame(0, *down(0, 500, 650), *down(1, 700, 650)))
        self.assertEqual(t.feed(frame(300, *move(0, 470, 650))), [])
        self.assertEqual(t.feed(frame(316, *move(0, 442, 650))), [])
        self.assertEqual(types(t.feed(frame(324, *move(0, 400, 650)))), ["crop"])
        self.assertEqual(t.crop[2], 666667)
        t.feed(frame(340, *up(0), *up(1)))
        # A clear opening needs no extra report or timer.
        t.feed(frame(400, *down(0, 500, 650), *down(1, 700, 650)))
        self.assertEqual(types(t.feed(frame(401, *move(0, 485, 650), *move(1, 715, 650)))), ["crop"])

    def test_pan_and_hold_use_first_motion_not_late_second_slot(self):
        for start, intent in ((220, "wheel"), (240, "crop")):
            t = lp.LinkTouch(None, mode="pad")
            t.crop = (250000, 250000, 500000, 500000)
            t.feed(frame(0, *down(0, 510, 570), *down(1, 630, 740)))
            self.assertEqual(t.feed(frame(start, *move(0, 510, 550))), [])
            out = t.feed(frame(start+16, *move(1, 630, 718)))
            self.assertEqual(types(out), [intent])
            self.assertEqual(t.crop[2], 500000)

    def test_zoomed_vertical_flick_scrolls_at_visible_point_then_stays_locked(self):
        for mode in ("direct","pad"):
            for direction in (1,-1):
                t = lp.LinkTouch(None, mode=mode)
                initial = t.crop = (120000,160000,500000,500000)
                t.source_size = 854,480
                y = 600 + 24*direction
                stream = (frame(0,*down(0,400,600),*down(1,600,600)) +
                          frame(15,*move(0,404,y),*move(1,604,y)) +
                          frame(300,*move(0,540,y+10),*move(1,770,y+10)) +
                          frame(310,*up(0)) + frame(320,*move(1,790,700)) + frame(330,*up(1)))
                messages = t.feed(stream)
                if mode == "direct":
                    self.assertEqual(t.cursor(messages.pop(0)), (500,600))
                self.assertEqual(messages, [dict(t="wheel",dy=84*direction),
                                            dict(t="wheel",dy=35)])
                self.assertEqual(t.crop, initial)

    def test_pan_locks_after_diagonal_or_horizontal_start_until_lift(self):
        for dx,dy in ((16,0),(16,16),(-12,15)):
            t = lp.LinkTouch(None, (200,120,1601,1001))
            t.crop = (250000,250000,500000,500000)
            before = t._point((600,620))
            stream = (frame(0,*down(0,500,620),*down(1,700,620)) +
                      frame(10,*move(0,500+dx,620+dy),*move(1,700+dx,620+dy)) +
                      frame(50,*move(0,510,770),*move(1,730,770)) +
                      frame(60,*up(0),*up(1)))
            self.assertEqual(types(t.feed(stream)), ["crop"])
            self.assertEqual(t.crop[2:], (500000,500000))
            self.assertEqual(t.cursor(before), (620,770))
            again = (frame(100,*down(0,500,620),*down(1,700,620)) +
                     frame(120,*move(0,500,590),*move(1,700,590)) +
                     frame(140,*up(0),*up(1)))
            self.assertEqual(types(t.feed(again)), ["point","wheel"])

    def test_hold_for_vertical_pan_counts_from_second_contact_and_ignores_jitter(self):
        for elapsed, kind in ((229, "wheel"),(230, "crop")):
            t = lp.LinkTouch(None, mode="pad")
            t.crop = (250000,250000,500000,500000)
            self.assertEqual(t.feed(frame(0,*down(0,400,600)) + frame(500,*down(1,600,600)) +
                                    frame(650,*move(0,403,603),*move(1,603,603))), [])
            slide = (frame(500+elapsed,*move(0,400,530),*move(1,600,530)) +
                     frame(750,*up(0),*up(1)))
            self.assertEqual(types(t.feed(slide)), [kind])
        t = lp.LinkTouch(None, mode="pad")
        # At 1x a hold has nowhere to pan. Slow starts still scroll.
        self.assertEqual(t.feed(frame(0,*down(0,400,600),*down(1,600,600)) +
                                frame(500,*move(0,400,610),*move(1,600,610))),
                         [dict(t="wheel",dy=35)])

    def test_view_only_always_pans_and_continued_pinch_never_scrolls(self):
        start = frame(0,*down(0,500,620),*down(1,700,620))
        slide = frame(16,*move(0,500,520),*move(1,700,520)) + frame(32,*up(0),*up(1))
        t = lp.LinkTouch(None, (200,120,1601,1001))
        t.view_only = True
        self.assertEqual(t.feed(start + slide), [])
        t.crop = (250000,250000,500000,500000)
        self.assertEqual(t.feed(start + slide), [dict(t="crop",x=250000,y=300000,w=500000,h=500000)])
        t.view_only = False
        t.crop = lp.FULL_CROP
        self.assertEqual(types(t.feed(start + frame(8,*move(0,400,620),*move(1,800,620)))), ["crop"])
        pan = frame(16,*move(0,400,520),*move(1,800,520)) + frame(32,*up(0),*up(1))
        self.assertEqual(t.feed(pan), [dict(t="crop",x=125000,y=300000,w=500000,h=500000)])

    def test_scroll_does_not_click_after_one_finger_lifts(self):
        stream = (frame(0, *down(0, 400, 600)) + frame(20, *down(1, 500, 600))
                  + frame(44, (3, 54, 520), (3, 47, 0), (3, 54, 520))
                  + frame(64, *up(1)) + frame(76, (3, 47, 0), (3, 54, 690))
                  + frame(99, *up(0)))
        touch = lp.LinkTouch(None)
        messages = touch.feed(stream)
        self.assertEqual(types(messages), ["point", "wheel"])
        self.assertEqual(touch.cursor(messages[0]), (450, 600))
        self.assertEqual(messages[-1]["dy"], -280)
        self.assertEqual(lp.LinkTouch(None, mode="pad").feed(stream), [messages[-1]])

    def test_short_scroll_and_pad_delta_survive_slow_start(self):
        touch = lp.LinkTouch(None, mode="pad")
        stream = (frame(0, *down(0, 410, 600)) + frame(10, (3, 53, 414))
                  + frame(18, (3, 53, 415)) + frame(26, (3, 53, 416))
                  + frame(40, *up(0)))
        move, = touch.feed(stream)
        self.assertEqual(move["t"], "move")
        self.assertGreater(move["dx"], 7)
        stream = (frame(100, *down(0, 410, 600), *down(1, 530, 600))
                  + frame(120, (3, 54, 606), (3, 47, 0), (3, 54, 606))
                  + frame(150, *up(0), *up(1)))
        self.assertEqual(touch.feed(stream), [{"t": "wheel", "dy": 21}])

    def test_immediate_button_feedback_and_drift_does_not_lose_key(self):
        a = (128, 1200, 100, 100, "text:a")
        touch = lp.LinkTouch(None, (0, 0, 2048, 1152), buttons=[a])
        self.assertEqual(touch.feed(frame(0, *down(0, 217, 1250))), [])
        self.assertEqual((touch.pressed_button, touch.last_hit), (a, a))
        self.assertEqual(touch.feed(frame(20, (3, 53, 237))), [])
        self.assertEqual((touch.pressed_button, touch.last_hit), (a, None))
        self.assertEqual(touch.feed(frame(35, *up(0))), [{"t": "text", "text": "a"}])
        self.assertIsNone(touch.pressed_button)
        touch.feed(frame(80, *down(0, 175, 1250)) + frame(99, *up(0)))
        self.assertEqual((touch.pressed_button, touch.last_hit), (None, a))

    def test_two_thumb_typing_preserves_down_order(self):
        buttons = [(128, 1200, 100, 100, "text:a"), (228, 1200, 100, 100, "text:b")]
        for first in (0, 1):
            touch = lp.LinkTouch(None, (0, 0, 2048, 1152), buttons=buttons)
            stream = (frame(0, *down(0, 190, 1250)) + frame(25, *down(1, 275, 1250))
                      + frame(40, *up(first)) + frame(51, *up(1-first)))
            self.assertEqual(touch.feed(stream), [{"t": "text", "text": "a"},
                                                   {"t": "text", "text": "b"}])

    def test_swipe_out_of_keyboard_never_types(self):
        touch = lp.LinkTouch(None, (0, 0, 2048, 1152), buttons=[(128, 1200, 100, 100, "text:a")])
        stream = frame(0, *down(0, 170, 1250)) + frame(100, (3, 54, 1040)) + frame(120, *up(0))
        self.assertEqual(touch.feed(stream), [{"t": "exit"}])
        stream = frame(0, *down(0, 170, 1250)) + frame(20, *down(1, 400, 560)) + frame(120, *up(0), *up(1))
        self.assertEqual(touch.feed(stream), [])

    def test_second_contact_interrupts_drag_then_releases(self):
        touch = lp.LinkTouch(None)
        stream = (frame(0, *down(0, 400, 600)) + frame(10, (3, 54, 680))
                  + frame(40, *down(1, 500, 600)) + frame(50, *up(1), *up(0)))
        self.assertEqual(types(touch.feed(stream)), ["point", "down", "point", "release"])
        self.assertEqual(touch.cancel(), [])

    def test_three_fingers_or_mixed_toolbar_and_video_cancel(self):
        for extra in ((*down(1, 300, 900), *down(2, 600, 780)), down(1, 550, 1490)):
            stream = (frame(0, *down(0, 400, 600), *extra) + frame(20, (3, 54, 100))
                      + frame(90, *up(2), *up(1), *up(0)))
            self.assertEqual(lp.LinkTouch(None).feed(stream), [])

    def test_pad_click_sweep_drag(self):
        touch = lp.LinkTouch(None, mode="pad")
        self.assertEqual(touch.feed(tap(800, 500)), [{"t": "click", "button": "left"}])
        self.assertEqual(touch.feed(tap(800, 500, 525)), [{"t": "click", "button": "right"}])
        for ms, expected in ((80, ["move"]), (540, ["down", "move", "up"])):
            stream = (frame(0, *down(0, 400, 600)) + frame(ms, (3, 53, 500))
                      + frame(ms + 10, *up(0)))
            messages = touch.feed(stream)
            self.assertEqual(types(messages), expected)
            self.assertGreater(next(m["dx"] for m in messages if m["t"] == "move"), 0)

    def test_evdev_drop_releases_drag_and_recovers(self):
        stream = (frame(0, *down(0, 500, 800)) + frame(12, (3, 53, 600))
                  + frame(20, (0, 3, 0), (3, 53, 1200)) + frame(55, *up(0))
                  + frame(120, *down(0, 500, 800)) + frame(168, *up(0)))
        self.assertEqual(types(lp.LinkTouch(None).feed(stream)),
                         ["point", "down", "point", "release", "point", "click"])

    def test_cancel_releases_once_and_blocks_pending_tap(self):
        touch = lp.LinkTouch(None)
        touch.feed(frame(0, *down(0, 500, 800)) + frame(40, (3, 53, 600)))
        self.assertEqual(touch.cancel(), [{"t": "release"}])
        self.assertEqual(touch.cancel(), [])
        self.assertEqual(touch.feed(frame(56, *up(0))), [])
        touch.feed(frame(70, *down(0, 200, 720)))
        self.assertEqual(touch.cancel(), [])
        self.assertEqual(touch.feed(frame(96, *up(0))), [])

    def test_hardware_slot_snapshot_quarantines_live_contact_and_maps_4095(self):
        def ioctl(fd, code, buf):
            if code == 0x8018456f:
                struct.pack_into("iii", buf, 0, 1, 0, 1)
            else:
                axis, = struct.unpack_from("i", buf)
                values = {57: (-1, 5), 53: (0, 4095), 54: (0, 2048)}
                struct.pack_into("ii", buf, 4, *values[axis])

        with patch.object(lp, "fcntl", SimpleNamespace(ioctl=ioctl)), \
                patch.object(lp, "_axis", side_effect=lambda fd, c, size: (0, (size-1)/4095)):
            touch = lp.LinkTouch(32)
        self.assertEqual(touch.feed(frame(2, (3, 54, 2100)) + frame(4, *up(1))), [])
        # Only y changed since this slot was last touched. Keep the old x.
        messages = touch.feed(frame(9, (3, 57, 6), (3, 54, 2048)) + frame(120, *up(1)))
        self.assertEqual(touch.cursor(messages[0]), (2047, 768))

    def test_grab_releases_even_on_setup_failure(self):
        ioctl = Mock(side_effect=OSError("already grabbed"))
        with patch.dict("sys.modules", {"launcher": SimpleNamespace(find_touch_device=lambda: "/mock")}), \
                patch.object(lp, "os", SimpleNamespace(open=Mock(return_value=18), close=Mock(),
                                                     O_RDONLY=0, O_NONBLOCK=1, O_CLOEXEC=2)), \
                patch.object(lp, "fcntl", SimpleNamespace(ioctl=ioctl)):
            with self.assertRaises(OSError):
                with lp.grab_touch():
                    self.fail("grab conflict should fail closed")
            lp.os.close.assert_called_once_with(18)
