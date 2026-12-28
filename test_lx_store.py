"""Run against temporary stores with synthetic script text only."""
from dataclasses import FrozenInstanceError
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

import lx_store as lx


INFO = dict(name="测试脚本", version="1.0", author="示例", description="本地测试",
            platforms=["demo", "other"])
URL = "https://example.invalid/demo.js?token=private"
CODE = "\ufeff// private 测试\r\nconst sample = 1;\r\n"


class Scripts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "sources"
        self.store = lx.Store(self.root)

    def test_private_roundtrip_inactive_and_immutable(self):
        self.assertEqual(self.store.list(), ())
        first = self.store.put(CODE, INFO, URL)
        self.assertFalse(first.enabled)
        self.assertIsNone(self.store.active())
        self.assertEqual(lx.Store(self.root).list(), (first,))
        self.assertEqual((first.code, first.url, first.platforms), (CODE, URL, ("demo", "other")))
        self.assertNotIn("private", repr(first))
        self.assertNotIn("测试脚本", repr(first))
        with self.assertRaises(FrozenInstanceError):
            first.enabled = True
        self.assertEqual(list(self.root.iterdir()), [self.store.path])
        if os.name == "posix":
            for path, mode in ((self.root, 0o700), (self.store.path, 0o600)):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)
                self.assertEqual(path.stat().st_uid, os.geteuid())

    def test_selection_update_order_and_removal(self):
        a = self.store.put(CODE, INFO, URL)
        b = self.store.put("// other", INFO)
        self.store.select(a.id)
        updated = self.store.put("// v2", dict(INFO, version="2"), URL, replace_id=a.id)
        self.assertTrue(updated.enabled)
        self.assertEqual(updated.id, a.id)
        self.assertEqual(lx.Store(self.root).list(), (updated, b))
        self.store.select(b.id)
        self.assertEqual([t.enabled for t in self.store.list()], [False, True])
        self.store.select("")
        self.assertIsNone(self.store.active())
        self.store.select(b.id)
        self.store.remove(a.id)
        self.assertEqual(self.store.active().id, b.id)
        self.store.remove(b.id)
        self.assertEqual(self.store.list(), ())
        self.assertIsNone(self.store.active())

    def test_binding_is_private_and_tied_to_one_script_revision(self):
        url = "https://library.invalid/songs.json?token=private"
        item = self.store.put(CODE, dict(INFO, binding=url), URL)
        self.assertEqual(item.binding, "")  # The script cannot grant itself access.
        legacy = json.loads(self.store.path.read_bytes())
        legacy["items"][0].pop("binding")
        self.store.path.write_text(json.dumps(legacy),encoding="utf8")
        self.assertEqual(self.store.list(), (item,))
        linked = self.store.bind(item,url)
        self.assertNotIn("private",repr(linked))
        self.assertEqual((linked.code,linked.url,linked.binding),(CODE,URL,url))
        self.store.select(item.id)
        self.store.select("")
        self.store.select(item.id)
        self.assertEqual(lx.Store(self.root).active().binding,url)
        self.assertEqual(self.store.put(CODE,INFO).binding,url)
        prior = self.store.active()
        updated = self.store.put("// new",INFO,URL,replace_id=item.id)
        self.assertTrue(updated.enabled)
        self.assertEqual(updated.binding,"")
        with self.assertRaises(lx.StoreError):
            self.store.bind(prior,url)
        self.assertEqual(self.store.active(),updated)

    def test_binding_rejects_bad_origins_and_conflicting_directories(self):
        item = self.store.put(CODE,INFO)
        link = "https://library.invalid/mine.m3u8?token=private"
        for url in (False, None, URL, "file:///private.json", "https://user:private@library.invalid/l.m3u",
                    "http://127.0.0.1/private.m3u", link+"\x00"):
            with self.assertRaises(lx.StoreError) as e:
                self.store.bind(item,url)
            self.assertNotIn("private",str(e.exception))
        self.assertEqual(self.store.list(),(item,))
        for code, info in (("\ufeff/*!\n * @library lists/songs.json\n */",INFO),
                           ("// direct",dict(INFO,platforms=["library"]))):
            other = self.store.put(code,info)
            with self.assertRaises(lx.StoreError):
                self.store.bind(other,link)
        linked = self.store.bind(item,link)
        with patch.object(lx.os,"replace",side_effect=OSError(link)), self.assertRaises(lx.StoreError):
            self.store.bind(linked,"")
        self.assertEqual(self.store.list()[0],linked)
        self.assertEqual(self.store.bind(linked,""),item)

    def test_duplicate_does_not_change_origin_or_replace_another_item(self):
        a = self.store.put(CODE, INFO, URL)
        b = self.store.put("// other", INFO)
        self.store.select(a.id)
        before = self.store.list()
        accepted = self.store.put(CODE, dict(INFO, name="冒名"), "https://other.invalid/new.js")
        self.assertEqual(accepted, before[0])
        with self.assertRaises(lx.StoreError):
            self.store.put(CODE, INFO, replace_id=b.id)
        self.assertEqual(self.store.list(), before)

    def test_bad_id_and_failed_commits_preserve_last_good_file(self):
        item = self.store.put(CODE, INFO, URL)
        self.store.select(item.id)
        before = self.store.path.read_bytes()
        for operation in (self.store.select, self.store.remove):
            with self.assertRaises(lx.StoreError):
                operation("../bad")
        with self.assertRaises(lx.StoreError):
            self.store.put("// changed", INFO, replace_id="unknown")
        for name in ("replace", "fsync"):
            with patch.object(lx.os, name, side_effect=OSError(URL)), self.assertRaises(lx.StoreError) as err:
                self.store.put("// changed", INFO, replace_id=item.id)
            self.assertNotIn("private", str(err.exception))
            self.assertEqual(list(self.root.iterdir()), [self.store.path])
            self.assertEqual(self.store.path.read_bytes(), before)

    def test_metadata_sanitization_and_invalid_script_text(self):
        info = dict(name=" 本地\n" + URL, author="示\u202e例", version="v"*90,
                    description="项目 " + URL + " " + "字"*500,
                    platforms=["demo", URL, "demo", None] + [str(i) for i in range(50)])
        item = self.store.put(CODE, info)
        self.assertEqual((item.name, item.author), ("本地", "示例"))
        self.assertEqual((len(item.description), len(item.version)), (240, 32))
        self.assertNotIn("private", item.description)
        self.assertEqual((item.platforms[:2], len(item.platforms)), (("demo", "0"), 16))
        for code, metadata in (("", INFO), ("\ufeff  ", INFO), ("a\0b", INFO), ("\ud800", INFO),
                               (b"raw", INFO), (CODE, {}), (CODE, {"name": URL}), (CODE, None)):
            with self.assertRaises(lx.StoreError) as err:
                self.store.put(code, metadata)
            self.assertNotIn("private", str(err.exception))
        with self.assertRaises(lx.StoreError):
            self.store.put("// new", INFO, URL+"\n")

    def test_exact_utf8_and_aggregate_limits_include_updates(self):
        text = "字" * ((lx.MAX_CODE-2)//3)
        exact = ["//" + text[:-1] + chr(0x4e00+i) for i in range(6)]
        self.assertEqual(len(exact[0].encode()), 512*1024)
        with self.assertRaises(lx.StoreError):
            self.store.put(exact[0]+"x", INFO)
        items = [self.store.put(code, INFO) for code in exact]
        with self.assertRaises(lx.StoreError):
            self.store.put("// seventh", INFO)
        self.store.put("// shorter", INFO, replace_id=items[0].id)
        self.store.put("// seventh", INFO)
        with self.assertRaises(lx.StoreError):
            self.store.put(exact[0], INFO, replace_id=items[0].id)
        self.assertEqual(self.store.list()[0].code, "// shorter")

    def test_count_limit_allows_duplicate_and_update(self):
        for n in range(12):
            item = self.store.put(f"// {n}", INFO)
        with self.assertRaises(lx.StoreError):
            self.store.put("// extra", INFO)
        self.assertEqual(self.store.put(item.code, INFO), item)
        self.store.put("// changed", INFO, replace_id=item.id)
        self.assertEqual(len(self.store.list()), 12)

    def test_malformed_or_multiple_active_items_are_not_overwritten(self):
        self.store.put(CODE, INFO)
        self.store.put("// other", INFO)
        data = json.loads(self.store.path.read_bytes())
        for row in data["items"]:
            row["enabled"] = True
        for invalid in (b"{", b"\xff", json.dumps(data).encode()):
            self.store.path.write_bytes(invalid)
            with self.assertRaises(lx.StoreError):
                self.store.put("// valid", INFO)
            self.assertEqual(self.store.path.read_bytes(), invalid)

    def test_hard_link_or_insecure_mode_refused(self):
        self.store.put(CODE, INFO)
        alias = self.root.parent / "alias"
        os.link(self.store.path, alias)
        with self.assertRaises(lx.StoreError):
            self.store.list()
        alias.unlink()
        if os.name == "posix":
            for path, mode in ((self.store.path, 0o644), (self.root, 0o755)):
                previous = path.stat().st_mode
                path.chmod(mode)
                with self.assertRaises(lx.StoreError):
                    self.store.list()
                path.chmod(previous)
            alias.symlink_to(self.root, target_is_directory=True)
            with self.assertRaises(lx.StoreError):
                lx.Store(alias).list()


if __name__ == "__main__":
    unittest.main()
