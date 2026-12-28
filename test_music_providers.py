"""Synthetic responses only. Do not contact a service from unit tests."""
import io
import ipaddress
import json
from unittest import TestCase, mock
from urllib.parse import parse_qs

import music_providers as m


def reply(value, status=200, **headers):
    stream = io.BytesIO(value if isinstance(value, bytes) else json.dumps(value).encode())
    stream.status = status
    stream.getheader = {"Content-Type": "text/plain;charset=UTF-8", **headers}.get
    obj = mock.MagicMock()
    obj.__enter__.return_value = (stream, "8.8.8.8")
    return obj


class Providers(TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(m, "_cache", m.OrderedDict()))
        self.enterContext(mock.patch.object(m, "_calls", {k: m.deque() for k, _ in m.SOURCES}))
        self.enterContext(mock.patch.object(m, "_after", {k: 0. for k, _ in m.SOURCES}))
        self.clock = self.enterContext(mock.patch.object(m, "time"))
        self.enterContext(mock.patch.object(m.lib, "time", self.clock))
        self.now = 1.
        self.clock.monotonic.side_effect = lambda: self.now
        self.dns = self.enterContext(mock.patch.object(m.lib, "_resolve",
                                      return_value=(ipaddress.ip_address("8.8.8.8"),)))
        self.http = self.enterContext(mock.patch.object(m.lib, "_response"))

    def test_kw_target_fields_sanitization_and_cache(self):
        row = dict(SONGNAME="<em>海风</em> &amp; 云", ARTIST="云舟", ALBUM="曙光",
                   DURATION="189", ignored="private")
        self.http.return_value = reply({"abslist": [row, row, {}, 42,
            dict(row, ARTIST="https://private.invalid/"), dict(row, SONGNAME="夜", DURATION=None)]})
        query = "云舟   海风 &other=yes"
        rows = m.search("kw", query)
        self.assertEqual(rows, (("云舟", "海风 & 云", "曙光", 189), ("云舟", "夜", "曙光", 0)))
        call = self.http.call_args
        target, ip, _, _ = call.args
        self.assertEqual(target._replace(query="").geturl(), "https://search.kuwo.cn/r.s")
        self.assertEqual(ip, "8.8.8.8")
        self.assertEqual(call.kwargs, {"user_agent": m._AGENT})
        self.assertEqual(parse_qs(target.query), dict(all=["云舟 海风 &other=yes"], pn=["0"],
                         ft=["music"], rn=["24"], encoding=["utf8"], rformat=["json"], mobi=["1"]))
        self.assertIs(m.search("kw", query.lower()), rows)
        self.assertNotIn("private", repr(m._cache))
        self.http.assert_called_once()

    def test_wy_duration_artists_album_and_separate_cache(self):
        row = dict(name="海面", album=dict(name="海蓝"), duration=182999, ignored="private",
                   artists=[dict(name="白帆"), None, dict(name="港湾")])
        self.http.side_effect = [reply({"TOTAL": "0"}),
            reply({"code": 200, "result": {"songs": [row, dict(row, album={}, duration=-5)]}})]
        self.assertEqual(m.search("kw", "海面"), ())
        self.assertEqual(m.search("wy", "海面"), (("白帆 / 港湾", "海面", "海蓝", 182),
                                              ("白帆 / 港湾", "海面", "", 0)))
        target = self.http.call_args.args[0]
        self.assertEqual(target._replace(query="").geturl(), "https://music.163.com/api/search/get")
        self.assertEqual(parse_qs(target.query), dict(s=["海面"], type=["1"], offset=["0"], limit=["24"]))
        self.assertNotIn("private", repr(m._cache))
        self.assertEqual(self.http.call_count, 2)

    def test_cancel_before_and_during_network(self):
        with self.assertRaisesRegex(m.lib.LibraryError, "已取消"):
            m.search("kw", "测试", lambda: True)
        self.http.assert_not_called()
        self.http.return_value = reply({"TOTAL": "0"})
        with self.assertRaisesRegex(m.lib.LibraryError, "已取消"):
            m.search("kw", "测试", lambda: self.http.called)
        self.assertFalse(m._cache)

    def test_rate_limit_is_scoped_to_source(self):
        self.http.side_effect = [reply({}, 429, **{"Retry-After": "30"}),
                                 reply({"code": 200, "result": {"songCount": 0}})]
        for _ in range(2):
            with self.assertRaisesRegex(m.lib.LibraryError, "繁忙"):
                m.search("kw", "雨")
        self.http.assert_called_once()
        self.assertEqual(m.search("wy", "雨"), ())

    def test_bounded_cache_rate_limit_and_expiry(self):
        with mock.patch.object(m, "_fetch", return_value=(("海", "风", "云", 123),)) as request:
            for n in range(20):
                m.search("wy", str(n))
            with self.assertRaisesRegex(m.lib.LibraryError, "繁忙"):
                m.search("wy", "新词")
            self.assertEqual(request.call_count, 20)
            self.now += 61
            for n in range(20, 33):
                m.search("wy", str(n))
            self.assertEqual(len(m._cache), 32)
            m.search("wy", "0")
            self.assertEqual(request.call_count, 34)
            self.now += 601
            m.search("wy", "0")
            self.assertEqual(request.call_count, 35)

    def test_queries_and_dns(self):
        self.assertEqual(m.search("kw", "  "), ())
        for source, text in (("unsupported", "query"), ("kw", "https://invalid.example"),
                             ("wy", "x" * 65), ("kw", "\x00x"), ("kw", None)):
            with self.assertRaises(m.lib.LibraryError):
                m.search(source, text)
        self.dns.assert_not_called()
        self.dns.return_value = (ipaddress.ip_address("192.168.1.3"),)
        with self.assertRaises(m.lib.LibraryError):
            m.search("wy", "海风")
        self.http.assert_not_called()

    def test_bad_responses_not_cached_or_echoed(self):
        for payload in (reply({"error": "private"}), reply(b"not-json"),
                        reply({"abslist": [42]}), reply({}, 302),
                        reply({}, **{"Content-Type": "audio/mpeg"}),
                        reply({}, **{"Content-Length": "1"}),
                        reply({}, **{"Content-Encoding": "gzip"}), reply(bytes(m._MAX + 1))):
            self.http.return_value = payload
            with self.assertRaisesRegex(m.lib.LibraryError, m._FAIL):
                m.search("kw", "private")
        self.assertFalse(m._cache)
