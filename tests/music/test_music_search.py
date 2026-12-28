"""Synthetic search tests. Run python -B test_music_search.py --bench for timings."""
import unittest

from music_search import Index


class SearchTests(unittest.TestCase):
    def test_original_order_duplicates_and_empty_input(self):
        index = Index(("晴天", "夜雨", "晴天", "风里的晴天"))
        self.assertEqual(index.search(""), (0, 1, 2, 3))
        self.assertEqual(index.search(" \t　"), (0, 1, 2, 3))
        self.assertEqual(index.search("晴天"), (0, 2, 3))
        self.assertEqual(index.search("无此曲"), ())
        self.assertEqual(Index(()).search("a"), ())
        self.assertEqual(Index(()).search(""), ())

    def test_normalization_and_substrings(self):
        index = Index(("Beyoncé - Live ２０２６", "B.E.Y.O.N.D", "HELLO-WORLD", "夜曲2025"))
        self.assertEqual(index.search("beYOnCe"), (0,))
        self.assertEqual(index.search("LIVE2026"), (0,))
        self.assertEqual(index.search("ｂｅｙｏｎｄ"), (1,))
        self.assertEqual(index.search("26  live"), (0,))
        self.assertEqual(index.search("helloworld"), (2,))
        self.assertEqual(index.search("25"), (3,))
        self.assertEqual(index.search("２"), (0, 3))

    def test_artist_alias_and_mixed_keyboard(self):
        index = Index(("晴天 - Live", "晴天 - Studio", "晚风"),
                      ("周杰伦 Jay Chou", "另一个人", "周杰伦"))
        self.assertEqual(index.search("zjl"), (0, 2))
        self.assertEqual(index.search("qT"), (0, 1))
        self.assertEqual(index.search("周杰伦   QT"), (0,))
        self.assertEqual(index.search("live周jl"), (0,))
        self.assertEqual(index.search("JayChou 晴天"), (0,))
        self.assertEqual(index.search("晴天 晴天 周杰伦"), (0,))
        self.assertEqual(index.search("周杰伦 studio"), ())

    def test_alias_field_boundary_and_length(self):
        index = Index(("abc", "abcdef"), ("def", "x"))
        self.assertEqual(index.search("cde"), (1,))
        self.assertEqual(index.search("ab def"), (0, 1))
        with self.assertRaises(ValueError):
            Index(("one", "two"), ("unpaired",))

    def test_common_traditional_spellings(self):
        index = Index(("周杰倫 - 七里香", "海闊天空", "鄧麗君", "張學友", "音乐会"))
        self.assertEqual(index.search("周杰伦"), (0,))
        self.assertEqual(index.search("海阔天空"), (1,))
        self.assertEqual(index.search("HKTK"), (1,))
        self.assertEqual(index.search("dlj"), (2,))
        self.assertEqual(index.search("张学友"), (3,))
        self.assertEqual(index.search("音樂會"), (4,))

    def test_common_artist_initials_including_uncommon_characters(self):
        for artist, query in (("陈奕迅", "cyx"), ("许嵩", "xs"), ("张靓颖", "zly"),
                              ("邓紫棋", "dzq"), ("林俊杰", "ljj"), ("陶喆", "tz"),
                              ("薛之谦", "xzq"), ("陈慧娴", "chx"), ("陈绮贞", "cqz"),
                              ("孙燕姿", "syz"), ("王力宏", "wlh"), ("周深", "zs")):
            with self.subTest(artist=artist):
                self.assertEqual(Index((artist,)).search(query), (0,))

    def test_polyphonic_initials_can_be_mixed_independently(self):
        index = Index(("快樂", "音乐", "重慶長江", "长大", "银行门口", "行走"))
        self.assertEqual(index.search("kl"), (0,))
        self.assertEqual(index.search("YY"), (1,))
        self.assertEqual(index.search("cqCJ"), (2,))
        self.assertEqual(index.search("zd"), (3,))
        self.assertEqual(index.search("YHmk"), (4,))
        self.assertEqual(index.search("xz"), (5,))
        many = Index(("乐" * 150,))
        self.assertEqual(many.search("ly" * 70), (0,))
        self.assertEqual(many.search("ly" * 80), ())

    def test_unknown_character_remains_literal(self):
        index = Index(("龘山", "青山", "你好", "你 好"))
        self.assertEqual(index.search("龘"), (0,))
        self.assertEqual(index.search("你好"), (2, 3))
        self.assertEqual(index.search("nh"), (2, 3))
        self.assertEqual(index.search("龘" * 9999), ())

    def test_match_1000_rows_without_rebuilding(self):
        from unittest.mock import patch
        index = Index(tuple(f"星空{i:04}" for i in range(1000)))
        with patch("music_search._initial", side_effect=AssertionError):
            self.assertEqual(index.search("XK00"), tuple(range(100)))
            self.assertEqual(index.search("xk0999"), (999,))
            self.assertEqual(index.search("星空"), tuple(range(1000)))


def benchmark():
    """No media or filesystem access. The build and UI lookup timings are separate."""
    from statistics import median
    from time import perf_counter_ns

    titles = ("星野来信", "夜雨", "風之旅", "孤岛来客", "潮汐音乐", "白鸟飞过", "北极星", "天空之城")
    artists = ("云溪", "黎明", "远山", "夜雨乐队", "北风", "周奕", "乐团", "山谷")
    aliases = tuple(artists[i % len(artists)] for i in range(1000))
    queries = ("X", "XY", "XYLX", "123", "黎明", "夜雨", "夜雨乐队", "YY",
               "YY yylD", "live 01", "星野 live", "wz 00", "xyz234", "cqzd", "0001", "")
    for label, tracks in (
        ("ordinary", tuple(f"{titles[i % len(titles)]} - Live Edition {i:04}" for i in range(1000))),
        ("long", tuple("风雨音乐星空清晨" * 20 + str(i) for i in range(1000))),
    ):
        builds, timings = [], []
        for _ in range(12):
            start = perf_counter_ns()
            index = Index(tracks, aliases)
            builds.append((perf_counter_ns() - start) / 1e6)
        for _ in range(90):
            for q in queries:
                start = perf_counter_ns()
                index.search(q)
                timings.append((perf_counter_ns() - start) / 1e6)
        timings.sort()
        print(f"{label} tracks={len(tracks)} build_p50_ms={median(builds):.3f} "
              f"queries={len(timings)} search_p50_ms={median(timings):.4f} "
              f"search_p95_ms={timings[int(len(timings) * .95)]:.4f}")


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--bench"]:
        benchmark()
    else:
        unittest.main()
