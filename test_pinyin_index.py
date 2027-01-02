"""Exercise the optional index with a tiny stand-in for Pinyin2Hanzi's data."""
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


class TestPinyinIndex(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        data = root / "data"
        data.mkdir()
        self.chars = data / "dag_char.json"
        self.phrases = data / "dag_phrase.json"
        self.chars.write_text(json.dumps({
            "ni": [[c, 0.5 / i] for i, c in enumerate("你尼妮泥拟逆腻倪", 1)],
            "hao": [["好", 0.75]],
        }), encoding="utf-8")
        self.phrases.write_text(json.dumps({
            "ni,hao": [["你好", 0.99], ["拟好", 1.2e-6]],
            "ni": [["不应查到", 0.5]],
        }), encoding="utf-8")

        class DefaultDagParams:
            loads = 0

            def pwd(self):
                return str(root)

            def __init__(self):
                DefaultDagParams.loads += 1
                self.tables = [json.loads((data / name).read_text(encoding="utf-8"))
                               for name in ("dag_char.json", "dag_phrase.json")]

            def get_phrase(self, pinyin_list, num=6):
                if not pinyin_list:
                    return []
                table = self.tables[0 if len(pinyin_list) == 1 else 1]
                return table.get(",".join(pinyin_list), [])[:num]

        def dag(params, syllables, path_num):
            if not isinstance(params, DefaultDagParams):
                raise TypeError("DAG parameters have the wrong type")
            return [SimpleNamespace(path=[word]) for word, score in params.get_phrase(syllables, path_num)]

        lib = SimpleNamespace(DefaultDagParams=DefaultDagParams, dag=dag,
                              is_pinyin=lambda s: False, simplify_pinyin=lambda s: s)
        spec = importlib.util.spec_from_file_location("ime_under_test", Path(__file__).with_name("pinyin_ime.py"))
        self.ime = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, Pinyin2Hanzi=lib):
            spec.loader.exec_module(self.ime)
        self.ime._rime = False  # Test the original fallback even on a Rime-equipped box.
        self.index = self.ime.INDEX_PATH = root / "pinyin-index.sqlite3"

    def open_index(self):
        params = self.ime._get_params()
        self.assertIsInstance(params, self.ime.IndexedDagParams)
        self.addCleanup(params._db.close)
        return params

    def test_lazy_read_only_and_identical_results(self):
        self.assertEqual(self.ime.build_index(), [2, 2])
        params = self.open_index()
        self.assertEqual(self.ime.DefaultDagParams.loads, 0)
        reference = self.ime.DefaultDagParams()
        for key in ([], ["ni"], ["ni", "hao"], ["hao", "ni"], ["xx"]):
            for limit in (0, 1, 6, 20):
                self.assertEqual(params.get_phrase(key, limit), reference.get_phrase(key, limit))
        self.assertEqual(self.ime.get_candidates("nihao", 4), ["你好", "拟好", "你", "尼"])
        self.assertEqual(self.ime.DefaultDagParams.loads, 1)
        with self.assertRaises(sqlite3.OperationalError):
            params._db.execute("DELETE FROM entries")

    def test_missing_invalid_and_stale_fall_back(self):
        def expect_original():
            self.ime._dag_params = None
            self.assertIs(type(self.ime._get_params()), self.ime.DefaultDagParams)
            self.assertEqual(self.ime.get_candidates("ni", 2), ["你", "尼"])

        expect_original()
        self.index.write_bytes(b"invalid")
        expect_original()
        self.ime.build_index()
        stamp = self.index.stat().st_mtime_ns + 2_000_000_000
        os.utime(self.phrases, ns=(stamp, stamp))
        expect_original()
        # Replacing a dictionary with an older file must invalidate the index too.
        os.utime(self.phrases, ns=(0, 0))
        expect_original()

    def test_bad_row_switches_to_original_once(self):
        self.ime.build_index()
        db = sqlite3.connect(self.index)
        try:
            db.execute("UPDATE entries SET candidates='broken' WHERE py='ni'")
            db.commit()
        finally:
            db.close()
        params = self.open_index()
        self.assertEqual(params.get_phrase(["ni"], 1), [["你", 0.5]])
        self.assertEqual(params.get_phrase(["hao"]), [["好", 0.75]])
        self.assertEqual(self.ime.DefaultDagParams.loads, 1)

    def test_failed_build_leaves_previous_file_intact(self):
        self.ime.build_index()
        previous = self.index.read_bytes()
        self.phrases.write_bytes(b"broken")
        with self.assertRaises(ValueError):
            self.ime.build_index()
        self.assertEqual(self.index.read_bytes(), previous)
        self.assertEqual(list(self.index.parent.glob(".pinyin-*")), [])


if __name__ == "__main__":
    unittest.main()
