"""Offline tests for the names-only catalogue. No network or media fixtures."""
import io
import ipaddress
import json
from unittest import TestCase, mock
from urllib.parse import parse_qs

import music_metadata as m


def reply(body, status=200, **headers):
    data = io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())
    data.status = status
    data.getheader = {"Content-Type": "application/json; charset=utf-8", **headers}.get
    response = mock.MagicMock()
    response.__enter__.return_value = (data, "8.8.8.8")
    return response


class Metadata(TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(m, "_cache", m.OrderedDict()))
        self.enterContext(mock.patch.object(m, "_calls", m.deque()))
        self.enterContext(mock.patch.object(m, "_after", 0.))
        self.now = 1.
        self.clock = self.enterContext(mock.patch.object(m, "time"))
        self.enterContext(mock.patch.object(m.lib, "time", self.clock))
        self.clock.monotonic.side_effect = lambda: self.now
        self.dns = self.enterContext(mock.patch.object(m.lib, "_resolve",
                                      return_value=(ipaddress.ip_address("8.8.8.8"),)))
        self.http = self.enterContext(mock.patch.object(m.lib, "_response"))

    def advance(self, seconds):
        self.now += seconds

    def test_host_pin_literal_query_and_minimal_fields(self):
        entries = [
            {"kind": "song", "trackName": "夜曲", "artistName": "云舟"},
            {"kind": "song", "trackName": "夜曲", "artistName": "雲舟"},
            {"kind": "song", "trackName": "其他", "artistName": "海风", "extra": {"id": "omit"}},
            {"kind": "song", "trackName": "https://invalid.example", "artistName": "云舟"},
            {"kind": "music-video", "trackName": "其他", "artistName": "云舟"},
            {"artistName": []}, None
        ]
        self.http.return_value = reply({"results": entries}, **{"Content-Type": "text/javascript"})
        rows = m.search('云舟   夜曲 &other=1')
        self.assertEqual(rows, (("云舟", "夜曲"), ("海风", "其他")))
        call = self.http.call_args
        target, ip, _, _ = call.args
        self.assertEqual(target._replace(query="").geturl(), m._SERVICE)
        self.assertEqual(ip, "8.8.8.8")
        self.assertEqual(call.kwargs["user_agent"], m._AGENT)
        params = parse_qs(target.query)
        self.assertEqual(params, dict(term=["云舟 夜曲 &other=1"], country=["HK"], media=["music"],
                                      entity=["song"], limit=["24"]))
        self.assertIs(m.search('云舟 夜曲 &other=1'), rows)
        self.assertNotIn("omit", str(m._cache))
        self.http.assert_called_once()

    def test_throttle_and_cancel_during_read(self):
        self.http.side_effect = [reply({}, 503, **{"Retry-After": "2"}), reply({"results": []}),
                                 reply({"results": []})]
        with self.assertRaisesRegex(m.lib.LibraryError, "繁忙"):
            m.search("abc")
        self.advance(2)
        self.assertEqual(m.search("abc"), ())
        self.assertEqual(m.search("ABC"), ())
        self.assertEqual(self.http.call_count, 2)
        with self.assertRaisesRegex(m.lib.LibraryError, "已取消"):
            m.search("取消测试", lambda: self.http.call_count == 3)
        self.assertEqual(self.http.call_count, 3)

    def test_extended_backoff_blocks_followup_request(self):
        self.http.return_value = reply({}, 429, **{"Retry-After": "20"})
        for _ in range(2):
            with self.assertRaisesRegex(m.lib.LibraryError, "繁忙"):
                m.search("测试")
        self.http.assert_called_once()

    def test_bounded_in_memory_cache_and_expiry(self):
        with mock.patch.object(m, "_request", return_value=(("海风", "样本"),)) as request:
            for i in range(20):
                m.search(f"测试{i}")
            with self.assertRaisesRegex(m.lib.LibraryError, "繁忙"):
                m.search("测试20")
            self.assertEqual(request.call_count, 20)
            self.advance(61)
            for i in range(20, 33):
                m.search(f"测试{i}")
            self.assertEqual(len(m._cache), 32)
            m.search("测试0")
            self.assertEqual(request.call_count, 34)
            self.advance(601)
            m.search("测试0")
            self.assertEqual(request.call_count, 35)

    def test_invalid_input_and_nonpublic_dns(self):
        self.assertEqual(m.search("   "), ())
        for value in ("https://invalid.example", "x"*65, "abc\x00", None, "**"):
            with self.assertRaises(m.lib.LibraryError):
                m.search(value)
        self.dns.assert_not_called()
        self.dns.return_value = (ipaddress.ip_address("192.168.1.12"),)
        with self.assertRaises(m.lib.LibraryError):
            m.search("示例")
        self.http.assert_not_called()

    def test_bad_http_never_echoes_query_or_response(self):
        for payload in (reply({"error": "private-text"}), reply(b"junk"),
                        reply(b"doSomething({})", **{"Content-Type": "text/javascript"}),
                        reply({}, 301), reply({}, **{"Content-Type": "audio/mpeg"}),
                        reply({}, **{"Content-Length": "1"}), reply(bytes(m._MAX_BODY + 1))):
            self.http.return_value = payload
            with self.assertRaisesRegex(m.lib.LibraryError, m._FAIL):
                m.search("private-text")
        self.assertFalse(m._cache)
