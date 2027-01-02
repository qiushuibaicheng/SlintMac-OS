"""Offline coverage. Run on Linux for the real Pango/Cairo pixel assertions."""
import sys
import struct
import unittest
from unittest.mock import Mock, patch

import music_masks as masks


SLOT = 736 * 128
TRAILER = 16 * 64


def records(blob):
    return [r for r in struct.iter_unpack("<IIHHHH", blob[-TRAILER:]) if r[1]]


class Masks(unittest.TestCase):
    def test_blank_and_invalid_inputs_do_not_load_the_renderer(self):
        with patch.object(masks, "_libraries", side_effect=AssertionError):
            self.assertEqual(masks.render(["", " ", "\n", "", ""]), bytes(5 * SLOT))
            self.assertEqual(masks.render_motion([""] * 5, 0, 2000), bytes(5 * SLOT + TRAILER))
            for bad in (None, "12345", [], [""] * 6, [""] * 4 + [7],
                        ["\x00"] * 5, ["\ud800"] * 5):
                with self.subTest(value=repr(bad)), self.assertRaises(ValueError):
                    masks.render(bad)

    def test_unavailable_runtime_allows_fallback(self):
        masks._libraries.cache_clear()
        with patch.object(masks.c, "CDLL", side_effect=OSError):
            with self.assertRaises(RuntimeError):
                masks.render(["文字"] * 5)

    def test_plain_text_and_cleanup_on_partial_failure(self):
        cr, pa, pc, go = (Mock() for _ in range(4))
        cr.cairo_status.return_value = cr.cairo_surface_status.return_value = 0
        pc.pango_cairo_show_layout.side_effect = RuntimeError("test")
        with patch.object(masks, "_libraries", return_value=(cr, pa, pc, go)):
            with self.assertRaises(RuntimeError):
                masks.render(("", "", "<b>北</b>\n& 南", "", ""))
        layout = pc.pango_cairo_create_layout.return_value
        raw = "<b>北</b> & 南".encode()
        pa.pango_layout_set_text.assert_called_once_with(layout, raw, len(raw))
        pa.pango_layout_set_markup.assert_not_called()
        pa.pango_layout_set_height.assert_called_once_with(layout, -2)
        cr.cairo_rectangle.assert_called_once_with(cr.cairo_create.return_value, 0, 256, 736, 128)
        pc.pango_cairo_show_layout.assert_called_once()
        go.g_object_unref.assert_called_once_with(layout)
        pa.pango_font_description_free.assert_called_once_with(pa.pango_font_description_new.return_value)
        cr.cairo_font_options_destroy.assert_called_once()
        cr.cairo_destroy.assert_called_once()
        cr.cairo_surface_destroy.assert_called_once()

    def test_motion_utf8_offsets_clipping_wrap_and_absolute_marks(self):
        pa = Mock()
        pa.pango_layout_is_ellipsized.return_value = 0
        pa.pango_layout_iter_get_index.side_effect = [0, 5]
        pa.pango_layout_iter_next_line.side_effect = [1, 0]
        rows = iter([0, 64])

        def row(it, ink, logical):
            ink._obj.y = next(rows) * 1024
            ink._obj.height = 62 * 1024

        def position(layout, index, dst):
            dst._obj.x = {0: -1, 4: 55, 5: 714}[index] * 1024
            dst._obj.width = 47 * 1024

        pa.pango_layout_iter_get_line_extents.side_effect = row
        pa.pango_layout_index_to_pos.side_effect = position
        label = "甲 B乙"
        pixels = bytearray(SLOT)
        for y in (8, 51, 71, 125):
            pixels[736 * y] = 1
        glyphs = masks._positions(pa, 42, label, 0, 0, pixels)
        pa.pango_layout_iter_free.assert_called_once()
        self.assertEqual(glyphs, [(0, 0, 46, 8, 52), (2, 55, 102, 8, 52), (3, 714, 736, 71, 126)])
        data = masks._timing(label, glyphs, 1000, 5000, ((0, 1100), (2, 1700), (4, 2600)))
        self.assertEqual(len(data), TRAILER)
        self.assertEqual([r[:2] for r in records(data)], [(1100,1700), (1700,2000), (2000,2600)])
        self.assertEqual(data[48:], bytes(TRAILER - 48))

    def test_estimated_timing_skips_spaces_and_caps_instrumental_gap(self):
        glyphs = [(0, 0, 40, 10, 50), (1, 40, 80, 10, 50), (3, 100, 140, 10, 50)]
        label = "甲， 乙"
        events = records(masks._timing(label, glyphs, 0, 45000, ()))
        self.assertEqual(len(events), 3)
        self.assertEqual(events[0][0], 0)
        self.assertLess(events[-1][1], 5000)
        self.assertGreater(events[1][1] - events[1][0], events[0][1])
        for a, b in ((-1, 4), (0, 0), (1, 2**32), (None, 10)):
            self.assertEqual(masks._timing(label, glyphs, a, b, ()), bytes(TRAILER))


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux Pango/Cairo runtime required")
class NativeMasks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            masks._libraries()
        except RuntimeError as exc:
            raise unittest.SkipTest(str(exc)) from exc

    def test_coverage_alignment_and_wrapping(self):
        label = "玻璃窗上的日期"
        data = masks.render((label, "", "蓝色指示灯刚亮了一次" * 3, "Ag", label))
        self.assertIsInstance(data, bytes)
        self.assertEqual(len(data), 5 * SLOT)
        parts = [data[i:i + SLOT] for i in range(0, len(data), SLOT)]
        self.assertEqual(parts[0], parts[4])
        self.assertEqual(parts[1], bytes(SLOT))
        for i in (0, 2, 3):
            points = [j for j, alpha in enumerate(parts[i]) if alpha]
            self.assertTrue(points)
            self.assertTrue(any(0 < v < 255 for v in parts[i]))
            self.assertLess(min(j % 736 for j in points), 16)
            top, bottom = points[0] // 736, points[-1] // 736
            self.assertAlmostEqual((top + bottom) / 2, 63.5, delta=2)
            self.assertEqual(bottom - top > 70, i == 2)

    def test_ellipsis_and_literal_tags(self):
        prefix = "测试编号" * 45
        data = masks.render((prefix + "甲", prefix + "乙", "", "<b>天</b>", "天"))
        self.assertEqual(data[:SLOT], data[SLOT:2 * SLOT])
        self.assertEqual(data[2 * SLOT:3 * SLOT], bytes(SLOT))
        self.assertGreater(sum(data[3 * SLOT:4 * SLOT]), sum(data[4 * SLOT:]))

    def test_motion_reuses_rendered_mask_and_tight_row_bounds(self):
        lines = ("测试", "", "打印标签" * 5, "", "测试")
        data = masks.render_motion(lines, 1200, 6400, ((4, 2600), (20, 6200)))
        self.assertEqual(len(data), 5 * SLOT + TRAILER)
        self.assertEqual(data[:-TRAILER], masks.render(lines))
        events = records(data)
        self.assertEqual(len(events), 20)
        self.assertEqual((events[0][0], events[4][0], events[-1][1]), (1200, 2600, 6200))
        self.assertTrue(all(a < b and 0 <= left < right <= 736 and 0 <= top < bottom <= 128
                            for a,b,left,right,top,bottom in events))
        rows = sorted(set(e[-2:] for e in events))
        self.assertEqual(len(rows), 2)
        slot = data[2*SLOT:3*SLOT]
        ink = {i for i in range(128) if any(slot[i*736:(i+1)*736])}
        for top, bottom in rows:
            self.assertIn(top, ink)
            self.assertIn(bottom-1, ink)
        self.assertFalse(ink - {y for top,bottom in rows for y in range(top,bottom)})

    def test_static_fallback_keeps_all_five_masks(self):
        for center in ("", "שלום", "甲乙" * 100):
            lines = ("A", "B", center, "C", "D")
            data = masks.render_motion(lines, 30, 1500)
            self.assertEqual(data, masks.render(lines) + bytes(TRAILER))


if __name__ == "__main__":
    unittest.main()
