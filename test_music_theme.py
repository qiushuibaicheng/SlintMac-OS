"""Pure memory tests. Only synthetic colours and generated graphics are used."""
import unittest

from music_art import SIZE
from music_theme import theme


def luminance(hex_colour):
    def linear(b):
        x = b/255
        return x/12.92 if x <= .04045 else ((x+.055)/1.055)**2.4
    r,g,b = map(linear,bytes.fromhex(hex_colour[1:]))
    return .2126*r+.7152*g+.0722*b


class Sleeve(unittest.TestCase):
    def contrast(self,t):
        for colour in (t.bg,t.glow,t.accent):
            self.assertRegex(colour,r"^#[0-9A-F]{6}$")
        self.assertLess(luminance(t.bg),luminance(t.glow))
        for fg in (t.accent,"#FFFFFF"):
            self.assertGreaterEqual((.05+luminance(fg))/(.05+luminance(t.glow)),4.5)

    def test_real_cover_uses_image_instead_of_title_or_tags(self):
        for rgb in ("DC2040","08BB42","0143F0","FFE501","000000","FFFFFF","808080"):
            with self.subTest(rgb=rgb):
                image = bytes.fromhex(rgb)*(SIZE*SIZE)
                actual = theme("甲","甲",image,"jazz")
                self.assertIs(actual.cover,image)
                self.assertEqual(actual,theme("乙","乙",image,"piano"))
                self.contrast(actual)
                channels = bytes.fromhex(actual.glow[1:])
                if rgb in ("000000","FFFFFF","808080"):
                    self.assertLess(max(channels)-min(channels),10)
                else:
                    self.assertEqual(channels.index(max(channels)),bytes.fromhex(rgb).index(max(bytes.fromhex(rgb))))

    def test_borders_do_not_win(self):
        row = bytes(SIZE)+bytes.fromhex("d21a24")*(SIZE//3)+bytes([255])*SIZE
        actual = theme("demo","",row*SIZE)
        r,g,b = bytes.fromhex(actual.glow[1:])
        self.assertGreater(r,2*max(g,b))

    def test_fallbacks_are_repeatable_distinct_and_complete(self):
        styles = set()
        for title in ("晚风","爵士","舞曲","星空"):
            actual = theme(title,"示例")
            self.assertEqual(actual,theme(title,"示例",b"truncated"))
            self.assertEqual(len(actual.cover),SIZE*SIZE*3)
            self.assertNotEqual(actual.cover,theme(title,"其他").cover)
            self.assertGreater(len(set(actual.cover)),60)
            self.contrast(actual)
            styles.add(actual.style)
        self.assertEqual(len(styles),4)
        self.assertEqual(theme("","","","LO-FI").style,"黑胶时光")


if __name__ == "__main__":
    unittest.main()
