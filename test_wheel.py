"""SLINT_TEST_WHEEL=1 runs hidden Slint controls on a development workstation.

Only component callbacks are exercised. No input injection or real media.
"""
from datetime import timedelta
import os
from pathlib import Path
import tempfile
import unittest


@unittest.skipUnless(os.environ.get("SLINT_TEST_WHEEL") == "1", "requires a workstation Slint backend")
class WheelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import slint
        source = Path(__file__).resolve().parent
        if not (source / "wheel.slint").is_file():
            source = source.parents[1] / "ui"
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        harness = Path(temp.name) / "wheel_test.slint"
        harness.write_text("""
            import { VideoTap } from "douyin.slint";
            export component Probe inherits Window {
                in property <bool> active: true;
                in property <bool> earlier: true;
                in property <bool> later: true;
                callback flip(int);
                callback tap();
                t := VideoTap {
                    enabled: root.active;
                    earlier: root.earlier;
                    later: root.later;
                    flip(step) => { root.flip(step); }
                    tap => { root.tap(); }
                }
                public function wheel(x:float, y:float, ctrl:bool) -> bool {
                    return t.scroll-event({delta-x:x * 1px, delta-y:y * 1px,
                        modifiers:{control:ctrl}}) == EventResult.accept;
                }
                public function click() { t.clicked(); }
            }
        """, "utf-8")
        cls.ui = slint.load_file(str(harness), include_paths=[str(source)], style="cupertino-light")

    def setUp(self):
        self.events = []
        self.area = self.ui.Probe()
        self.area.flip = self.events.append
        self.area.tap = lambda: self.events.append("tap")

    def test_detent_burst_and_reverse(self):
        for dy in (-60, -60, -120, 60, 60, -60):
            self.assertTrue(self.area.wheel(0, dy, False))
        self.assertEqual(self.events, [1, -1, 1])
        self.area.click()
        self.assertEqual(self.events[-1], "tap")

    def test_high_resolution_and_direction_change(self):
        for dy in (-45, 15, 15, 15):
            self.area.wheel(0, dy, False)
        self.assertEqual(self.events, [])
        self.area.wheel(0, 15, False)
        self.assertEqual(self.events, [-1])

    def test_no_horizontal_modified_disabled_or_out_of_range_navigation(self):
        self.assertFalse(self.area.wheel(90, -60, False))
        self.assertFalse(self.area.wheel(0, -60, True))
        self.area.active = False
        self.assertFalse(self.area.wheel(0, -60, False))
        self.area.active = True
        self.area.earlier = self.area.later = False
        self.area.wheel(0, -60, False)
        self.area.wheel(0, 60, False)
        self.assertEqual(self.events, [])

    def test_one_shot_cooldown_releases_without_more_input(self):
        import slint
        self.area.wheel(0, -60, False)
        slint.Timer.single_shot(timedelta(milliseconds=260), slint.quit_event_loop)
        slint.run_event_loop()
        self.area.wheel(0, -60, False)
        self.assertEqual(self.events, [1, 1])


if __name__ == "__main__":
    unittest.main()
