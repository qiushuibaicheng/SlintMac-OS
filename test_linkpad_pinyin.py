"""Offline stand-in for the read-only pinyin-index.sqlite3 used by LinkPad."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from linkpad_pinyin import Pinyin
import rime_engine
from unittest.mock import patch


class RimeTests(unittest.TestCase):
    def test_engine_absent_uses_existing_dictionary(self):
        with patch.object(rime_engine, "installed", return_value=False), \
                patch("linkpad_pinyin.Pinyin") as index:
            index.return_value.lookup.return_value = ["你好"]
            d = rime_engine.KeyboardDictionary()
            self.assertEqual(d.lookup("nihao"), ["你好"])
            d.close()
            index.return_value.close.assert_called_once()

    @unittest.skipUnless(rime_engine.installed(), "requires local Rime and the compiled helper")
    def test_native_whole_phrases_and_shared_memory_cleanup(self):
        d = rime_engine.Rime()
        self.addCleanup(d.close)
        self.assertTrue(d.available)
        work = Path(d.work.name)
        for raw, expected in (("nh", "你好"), ("nihaoshijie", "你好世界"),
                              ("xi'an", "西安"), ("dazi", "打字"), ("zhongwen", "中文")):
            self.assertIn(expected, d.lookup(raw))
        self.assertNotIn("你好", d.lookup("nihaoshijie"))
        self.assertFalse(d.lookup("n"*33))
        self.assertFalse(d.lookup("ni\nhao"))
        d.close()
        self.assertFalse(work.exists())


class PinyinTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "词库 #1.sqlite3"
        chars = {
            "ni": "你泥妮", "hao": "好号", "da": "大打", "zi": "子字",
            "zhong": "中钟", "wen": "问文", "guo": "过国", "wo": "我",
            "xiang": "向想", "xi": "西希", "an": "安", "xian": "先闲",
            "fang": "放方", "fan": "反", "gan": "感", "zh": "这", "q": "请",
            "xve": "学雪", "nv": "女", "ai": "爱", "ren": "人", "jie": "接界节",
            "shi": "是时实事市式使十世师石试室诗视识史失始食士势适示施释",
        }
        words = {
            "ni,hao": ["你好", "拟好"], "da,zi": ["打字", "大字"],
            "zhong,guo": ["中国"], "zhong,wen": ["中文"],
            "wo,xiang": ["我想"], "xi,an": ["西安"],
            "shi,jie": ["世界"], "hao,shi,jie": ["好时节"],
            "fang,an": ["方案"], "fan,gan": ["反感"],
        }
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE entries(kind INTEGER, py TEXT, candidates TEXT,"
                       "PRIMARY KEY(kind,py)) WITHOUT ROWID")
            for kind, table in enumerate((chars, words)):
                for key, values in table.items():
                    candidates = [[word, .6 / i] for i, word in enumerate(values, 1)]
                    db.execute("INSERT INTO entries VALUES (?,?,?)",
                               (kind, key, json.dumps(candidates)))
            db.execute("INSERT INTO entries VALUES (1,'wo,ai','broken')")
            db.commit()
        self.ime = Pinyin(path=self.path)
        self.addCleanup(self.ime.close)

    def test_phrases_and_complete_sentences(self):
        self.assertTrue(self.ime.available)
        self.assertEqual(self.ime.lookup("nihaoshijie")[:2], ["你好世界", "你好时节"])
        for letters, first in (("nihao", "你好"), ("zhongwen", "中文"),
                               ("dazi", "打字"), ("woxiang", "我想"),
                               ("zhongguo", "中国"), ("Ni Hao", "你好"),
                               ("woxiangdazi", "我想打字"), ("woai", "我爱"),
                               ("zhongguoren", "中国人"), ("xue", "学"), ("nü", "女")):
            with self.subTest(letters=letters):
                choices = self.ime.lookup(letters)
                self.assertEqual(choices[0], first)
                self.assertEqual(len(set(choices)), len(choices))
        self.assertEqual(self.ime.lookup("dazi")[:2], ["打字", "大字"])
        self.assertNotIn("打", self.ime.lookup("dazi"))

    def test_overlapping_syllables_and_boundary(self):
        self.assertEqual(self.ime.lookup("xian")[0], "先")
        self.assertIn("西安", self.ime.lookup("xian"))
        self.assertEqual(self.ime.lookup("xi'an")[0], "西安")
        self.assertNotIn("先", self.ime.lookup("xi'an"))
        self.assertIn("反感", self.ime.lookup("fangan"))
        self.assertIn("方案", self.ime.lookup("fangan"))
        self.assertNotIn("方案", self.ime.lookup("fan'gan"))

    def test_no_dropped_suffix_or_truncation(self):
        for letters in ("", "nihaoq", "zhongwenzh", "nihao!", "ni'", "'ni",
                        "ni''hao", "你", None, "shi" * 11):
            self.assertEqual(self.ime.lookup(letters), [], letters)
        self.assertEqual(len(self.ime.lookup("shi")), 24)
        self.assertEqual(len(self.ime.lookup("shi" * 10)[0]), 10)

    def test_read_only_and_missing_index(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.ime._db.execute("DELETE FROM entries")
        self.ime.close()
        self.assertFalse(self.ime.available)
        self.assertEqual(self.ime.lookup("ni"), [])
        self.path.unlink()
        self.assertFalse(Pinyin(self.path).available)
        self.assertFalse(self.path.exists())
        self.path.write_bytes(b"broken")
        self.assertFalse(Pinyin(self.path).available)


if __name__ == "__main__":
    unittest.main()
