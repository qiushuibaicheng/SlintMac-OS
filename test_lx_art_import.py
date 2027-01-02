"""Minimal synthetic blockfile fixtures. Never reads the user's application data."""
import base64
from contextlib import closing
import gzip
import json
from pathlib import Path
import sqlite3
import struct
import tempfile
import unittest
from unittest.mock import patch

import lx_art_import as lx


_URL = "https://img1.kwcdn.kuwo.cn/fixture/01.jpg"
_JPG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + bytes(9) + b"\xff\xd9"
_PNG = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + bytes(17) + b"\0\0\0\0IEND\xaeB\x60\x82"
_TEXT = "[00:01.00]测试"


class LocalImport(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "profile #1"
        self.db = self.root / "LxDatas" / "lx.data.db"
        self.db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("create table my_list_music_info(id, name, singer, meta)")
            db.execute("create table lyric(id, type, text)")
            db.execute("insert into my_list_music_info values (1,'甲','乙',?)",
                       (json.dumps({"picUrl": _URL}),))
            db.executemany("insert into lyric values (?,?,?)", [
                (1, "tlyric", "excluded"), (9, "lyric", "excluded"),
                (1, "lyric", base64.b64encode(_TEXT.encode()).decode()),
            ])
        self.cache = self.root / "Partitions" / "fixture" / "Cache" / "Cache_Data"
        self.cache.mkdir(parents=True)
        self.body = self.cache / "f_0001ab"

    def fixture(self, data=_JPG, *, key=None, encoding=None, mime="image/jpeg", inline=False,
                nbytes=None, length=None, inactive=False, cycle=False, status=200):
        target = b"1/0/" + _URL.encode()
        key = key or target
        hashed = lx._bucket_hash(target)
        index = bytearray(368 + 8*4)
        struct.pack_into("<II", index, 0, 0xc103cac3, 0x30000)
        struct.pack_into("<I", index, 28, 8)
        struct.pack_into("<I", index, 368 + (hashed % 8)*4, 0xa0010000)
        (self.cache / "index").write_bytes(index)
        declared = len(data) if length is None else length
        fields = (f"HTTP/1.1 {status} OK\0Content-Type: {mime}\0"
                  f"Content-Length: {declared}\0")
        if encoding:
            fields += f"Content-Encoding: {encoding}\0"
        fields = fields.encode() + b"\0"
        records = bytearray(8192 + 4*256)
        struct.pack_into("<IIHHIII", records, 0, 0xc104cac3, 0x20000, 1, 0, 256, 4, 4)
        records[80] = 15
        for pos, next_addr, content in ((8192, 0xa0010001, b"unrelated"),
                                        (8448, 0xa0010000 if cycle else 0, key)):
            struct.pack_into("<II", records, pos, hashed, next_addr)
            struct.pack_into("<I", records, pos+20, int(inactive))
            struct.pack_into("<I", records, pos+32, len(content))
            struct.pack_into("<II", records, pos+40, len(fields), len(data) if nbytes is None else nbytes)
            struct.pack_into("<II", records, pos+56, 0xa0010002, 0xa0010003 if inline else 0x800001ab)
            records[pos+96:pos+96+len(content)] = content
        records[8704:8704+len(fields)] = fields
        if inline:
            records[8960:8960+len(data)] = data
        else:
            self.body.write_bytes(data)
        (self.cache / "data_1").write_bytes(records)

    def cover(self):
        return lx.read_library(self.root)[0]["cover"]

    def test_join_readonly_db_and_exact_external_art(self):
        self.fixture()
        before = self.db.read_bytes()
        real = sqlite3.connect
        with patch.object(lx.sqlite3, "connect", wraps=real) as db:
            rows = lx.read_library(self.root)
        self.assertTrue(db.call_args.args[0].endswith("?mode=ro"))
        self.assertTrue(db.call_args.kwargs["uri"])
        self.assertEqual(before, self.db.read_bytes())
        self.assertEqual(rows, [dict(title="甲", artist="乙", lrc=_TEXT,
                                     cover=base64.b64encode(_JPG).decode())])

    def test_gzip_exact_size_crc_limit_and_inline_png(self):
        self.fixture(gzip.compress(_JPG), encoding="gzip")
        self.assertEqual(base64.b64decode(self.cover()), _JPG)
        self.fixture(gzip.compress(_JPG)[:-2], encoding="gzip")
        self.assertEqual(self.cover(), "")
        self.fixture(gzip.compress(b"\xff\xd8\xff" + bytes(1 << 20) + b"\xff\xd9"), encoding="gzip")
        self.assertEqual(self.cover(), "")
        self.fixture(_PNG, inline=True, mime="image/png")
        self.assertEqual(base64.b64decode(self.cover()), _PNG)

    def test_missing_lyric_wrong_type_and_bad_metadata(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("insert into my_list_music_info values(2,'丙',null,'bad')")
            db.execute("insert into my_list_music_info values(3,'丁','戊',null)")
            db.execute("insert into lyric values (2,'lyric','not base64')")
        rows = lx.read_library(self.root)
        self.assertEqual([row["lrc"] for row in rows], [_TEXT, "", ""])
        self.assertTrue(all(not row["cover"] for row in rows))
        self.assertTrue(all(isinstance(v, str) for row in rows for v in row.values()))

    def test_unsupported_host_and_suffix_have_no_cache_key(self):
        self.assertTrue(lx._key("http://img1.kuwo.cn/folder/valid.png"))
        for bad in (_URL + ".mp3", _URL.replace("kuwo.cn", "kuwo.cn.invalid"),
                    _URL.replace("https://", "file://"), _URL.replace("://", "://id@"),
                    None, "https://example.invalid/" + _URL, _URL + "\n", _URL+"#"):
            self.assertIsNone(lx._key(bad))

    def test_inexact_keys_stale_references_and_nonimages_never_open_external_body(self):
        for invalid in (dict(key=b"0/0/" + _URL.encode(), cycle=True), dict(inactive=True),
                        dict(status=302), dict(mime="audio/mpeg"), dict(length=200),
                        dict(nbytes=2 << 20), dict(key=b"1/0/" + _URL.encode() + b"?x")):
            self.fixture(**invalid)
            with patch.object(lx, "_local", wraps=lx._local) as files:
                self.assertEqual(self.cover(), "")
                self.assertNotIn(self.body, [call.args[0] for call in files.call_args_list])

    def test_signature_size_and_missing_file(self):
        self.fixture(bytes(len(_JPG)))
        self.assertEqual(self.cover(), "")
        self.body.write_bytes(_JPG+b"outside declared size")
        self.assertEqual(self.cover(), "")
        self.body.unlink()
        self.assertEqual(self.cover(), "")
        (self.cache / "index").write_bytes(b"broken")
        self.assertEqual(self.cover(), "")


if __name__ == "__main__":
    unittest.main()
