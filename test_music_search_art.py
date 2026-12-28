"""Synthetic catalogue and image headers only. Both DNS and HTTP are mocked."""
from collections import OrderedDict
from contextlib import nullcontext
from dataclasses import replace
import io
from ipaddress import ip_address
import json
import unittest
from unittest.mock import Mock, patch

import music_art
import music_library as lib
import music_metadata
import music_providers
import music_search_art as covers


APPLE = "https://is1-ssl.mzstatic.com/image/thumb/Music211/v4/aa/bb/cc/abc-d/cover.jpg/100x100bb.jpg"
WY = "https://p2.music.126.net/aBgccdwq_123==/100023401.jpg"
KW = "https://img1.kwcdn.kuwo.cn/star/albumcover/500/s4s3/28/99/1234.png"
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + bytes(9) + b"\xff\xd9"
PNG = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + bytes(17) + b"\0\0\0\0IEND\xaeB\x60\x82"
ROW = ("虚构艺人", "合成样本", "测试专辑", 91)
TRACK = lib.RemoteTrack("虚构艺人 - 合成样本", "https://example.invalid/unused", details=ROW)


def body(value):
    return json.dumps(value).encode()


class SearchCover(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(covers, "_index", OrderedDict()))
        self.dns = self.enterContext(patch.object(lib, "_resolve", return_value=(ip_address("8.8.8.8"),)))
        self.http = self.enterContext(patch.object(lib, "_response"))
        self.clock = self.enterContext(patch.object(covers, "time"))
        self.enterContext(patch.object(lib, "time", self.clock))
        self.clock.monotonic.return_value = 15.
        self.decode = self.enterContext(patch.object(covers, "_decode", return_value=b"pixels"))
        self.art = music_art.Art(ROW[1], ROW[0], lyrics=((1., "测试"),), genre="示例")
        self.stopped = False
        self.reply()

    def reply(self, data=JPEG, status=200, **headers):
        stream = io.BytesIO(data)
        stream.status = status
        stream.getheader = {"Content-Type": "image/jpeg", **headers}.get
        self.http.return_value = nullcontext((stream, "8.8.8.8"))
        return stream

    def supplement(self, track=TRACK):
        return covers.supplement(self.art, track, lambda: self.stopped)

    def test_catalogues_keep_only_four_display_fields_no_picture_request_when_searching(self):
        a, t, b, s = ROW
        for source, url, data in (
            ("apple", APPLE, {"results":[dict(kind="song", trackName=t, artistName=a,
                collectionName=b, trackTimeMillis=s*1000, artworkUrl100=APPLE, previewUrl="private")]}),
            ("wy", WY, {"code":200, "result":{"songs":[dict(id=3, artists=[dict(name=a)],
                name=t, album=dict(name=b, picUrl=WY), duration=s*1000)]}}),
            ("kw", KW, {"abslist":[dict(ARTIST=a, SONGNAME=t, ALBUM=b, DURATION=s,
                                      MUSICRID="MUSIC_1", ALBUMPIC=KW)]})):
            with self.subTest(source=source):
                covers._index.clear()
                rows = (music_metadata._rows(body(data)) if source == "apple"
                        else music_providers._rows(source, body(data)))
                self.assertEqual(rows, (ROW,))
                self.assertNotIn("https", repr(rows))
                self.assertNotIn("private", repr(rows))
                self.assertNotIn("https", repr(getattr(rows, "__dict__", {})))
                self.assertEqual(covers._lookup(covers._key(ROW)), url)
        self.http.assert_not_called()
        self.dns.assert_not_called()

    def test_no_artist_images_preview_media_or_script_locations(self):
        a, t, b, s = ROW
        music_metadata._rows(body({"results":[dict(kind="song", trackName=t, artistName=a,
            collectionName=b, trackTimeMillis=s*1000, previewUrl=APPLE)]}))
        music_providers._rows("wy", body({"code":200, "result":{"songs":[dict(id=1, name=t,
            artists=[dict(name=a, picUrl=WY)], album=dict(name=b), picUrl=WY, duration=s*1000)]}}))
        music_providers._rows("kw", body({"abslist":[dict(ARTIST=a, SONGNAME=t,
            ALBUM=b, DURATION=s, MUSICRID=1, ARTISTPIC=KW, web_albumpic_short="28/99/1234.png")]}))
        self.assertFalse(covers._index)
        self.assertIs(self.supplement(), self.art)
        self.dns.assert_not_called()

    def test_fixed_hosts_and_paths_only(self):
        for url in (None, 1, {}, KW, WY, APPLE.replace("https:", "http:"),
                    APPLE.replace(".com/", ".com.evil.invalid/"), APPLE.replace(".com/", ".com:443/"),
                    APPLE.replace("is1-", "user@is1-"), APPLE.replace("/cc/", "/%2e%2e/"),
                    APPLE.replace("/cc/", "/../"), APPLE.replace("/cc/", "/a.mp4/"),
                    APPLE.replace("/Music211/", "/Video/"), APPLE+"?private", APPLE+"#hidden",
                    APPLE+"\n", APPLE.replace(".jpg", ".mp3"), APPLE.replace("aa", "a"*900)):
            covers.remember("apple", ROW, url)
        for url in (WY.replace("p2.", "evil."), WY.replace("100023401", "index.m3u8"),
                    WY.replace("126.net", "126.net:9000"), WY+"?param=100y100", WY+".mp4"):
            covers.remember("wy", ROW, url)
        for url in (KW.replace("img1.", "user."), KW.replace("albumcover", "starheads"),
                    KW.replace("/500/", "//"), KW.replace(".png", ".mp3.png"), KW.replace("https", "http")):
            covers.remember("kw", ROW, url)
        self.assertFalse(covers._index)
        self.assertIs(self.supplement(), self.art)
        self.http.assert_not_called()
        self.dns.assert_not_called()

    def test_unique_complete_details_only_embedded_and_linked_art_win(self):
        covers.remember("wy", ROW, WY)
        for details in ((), ROW[:2], ROW[:3]+(0,), ROW[:3]+(True,), ROW[:3]+(92,),
                        ROW[:2]+("另一专辑", 91), ROW[:2]+("", 91), ("另一人",)+ROW[1:]):
            self.assertIs(self.supplement(replace(TRACK, details=details)), self.art)
        self.assertIs(self.supplement(lib.Track(TRACK.title, TRACK.url, "mp3")), self.art)
        for existing in (replace(self.art, cover=b"pinned"), replace(self.art, title="其他版本"),
                         replace(self.art, artist="另一人")):
            self.assertIs(covers.supplement(existing, TRACK, lambda: False), existing)
        covers.remember("wy", ROW, WY)
        self.assertEqual(covers._lookup(covers._key(ROW)), WY)
        covers.remember("apple", ROW, APPLE)
        covers.remember("wy", ROW, WY)
        self.assertIs(self.supplement(), self.art)
        self.dns.assert_not_called()

    def test_memory_bound_and_expiry(self):
        covers.remember("wy", ROW, WY)
        for n in range(covers._MAX_ENTRIES):
            covers.remember("wy", ROW[:1] + (str(n),) + ROW[2:], WY)
        self.assertEqual(len(covers._index), covers._MAX_ENTRIES)
        self.assertIs(self.supplement(), self.art)
        covers.remember("wy", ROW, WY)
        self.clock.monotonic.return_value += covers._TTL
        self.assertIs(self.supplement(), self.art)
        covers.remember("kw", ROW, KW)
        self.assertEqual(len(covers._index), 1)
        self.dns.assert_not_called()

    def test_one_pinned_https_request_and_preserve_other_fields(self):
        covers.remember("wy", ROW, WY)
        self.reply(**{"Content-Length": str(len(JPEG))})
        self.assertEqual(self.supplement(), replace(self.art, cover=b"pixels"))
        self.dns.assert_called_once()
        self.http.assert_called_once()
        target, ip, stale, deadline = self.http.call_args.args
        self.assertEqual((target.geturl(), ip), (WY, "8.8.8.8"))
        self.assertLessEqual(deadline, self.clock.monotonic()+3)
        self.assertLessEqual(self.http.call_args.kwargs["timeout"], 1)
        self.assertEqual(self.decode.call_args.args[:2], (JPEG, "jpg"))
        self.assertFalse(stale())
        covers._index.clear()
        covers.remember("kw", ROW, KW)
        self.reply(PNG, **{"Content-Type": "image/png", "Transfer-Encoding":"chunked"})
        self.assertEqual(self.supplement().cover, b"pixels")
        self.assertEqual(self.decode.call_args.args[:2], (PNG, "png"))

    def test_public_ips_only_no_mixed_dns(self):
        covers.remember("apple", ROW, APPLE)
        for addresses in ((), ("127.0.0.1",), ("192.168.0.1",), ("8.8.8.8","10.0.0.1"),
                          ("169.254.169.254",), ("::ffff:8.8.8.8",)):
            self.dns.return_value = tuple(map(ip_address, addresses))
            self.assertIs(self.supplement(), self.art)
        self.http.assert_not_called()

    def test_headers_limits_signature_and_redirects(self):
        covers.remember("wy", ROW, WY)
        for status, headers in ((302, {"Location": WY}), (206, {}), (200, {"Content-Range": "bytes 0-1/4"}),
                (200, {"Content-Encoding":"gzip"}), (200, {"Transfer-Encoding":"chunked","Content-Length":"8"}),
                (200, {"Content-Type":"audio/mpeg"}), (200, {"Content-Type":"video/mp4"}),
                (200, {"Content-Type":"image/png"}), (200, {"Content-Length":str(covers._MAX_IMAGE+1)})):
            stream = self.reply(status=status, **headers)
            self.assertIs(self.supplement(), self.art)
            self.assertEqual(stream.tell(), 0)
        stream = self.reply(b"ID3" + bytes(32768))
        self.assertIs(self.supplement(), self.art)
        self.assertEqual(stream.tell(), 3)
        for data, headers in ((JPEG[:-1], {}), (JPEG, {"Content-Length":"9"}),
                              (JPEG + bytes(covers._MAX_IMAGE), {})):
            self.reply(data, **headers)
            self.assertIs(self.supplement(), self.art)
        self.decode.assert_not_called()

    def test_stale_between_lookup_read_and_decode_and_no_backlog(self):
        covers.remember("wy", ROW, WY)
        self.stopped = True
        self.assertIs(self.supplement(), self.art)
        self.stopped = False
        with covers._slot:
            self.assertIs(self.supplement(), self.art)
        self.dns.assert_not_called()
        self.decode.side_effect = lambda *_: covers.remember("kw", ROW, KW) or b"stale"
        self.assertIs(self.supplement(), self.art)
        self.decode.assert_called_once()
        covers._index.clear()
        covers.remember("wy", ROW, WY)
        def timeout(*args, **kwargs):
            self.clock.monotonic.return_value += 5
            return self.reply()
        self.http.side_effect = timeout
        self.assertIs(self.supplement(), self.art)
        self.decode.assert_called_once()


class Decode(unittest.TestCase):
    def test_only_read_only_memfd_reaches_existing_decoder(self):
        sink = Mock(fileno=lambda: 19)
        reader = Mock(fileno=lambda: 20)
        with patch.object(covers, "os") as ops, \
                patch.object(covers, "open", create=True, return_value=nullcontext(reader)) as reopen, \
                patch.object(music_art, "picture", return_value=b"result") as picture:
            ops.fdopen.return_value = nullcontext(sink)
            self.assertEqual(covers._decode(JPEG, "jpg", lambda: False), b"result")
        sink.write.assert_called_once_with(JPEG)
        reopen.assert_called_once_with("/proc/self/fd/19", "rb", buffering=0)
        self.assertEqual(picture.call_args.args[:2], (20, "jpg"))


if __name__ == "__main__":
    unittest.main()
