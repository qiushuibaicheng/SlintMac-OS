"""Offline only. Synthetic responses, directory entries and file descriptors."""
from contextlib import nullcontext
import os
import socket
import stat
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import lx_import as lx
import music_library as lib
from test_music_library import Wire


SCRIPT = "/** @name 测试 */\r\n'use strict';\r\nconst { on } = globalThis.lx;\n"
URL = "https://Source.invalid:8443/订阅?token=secret%2B1"
ORIGIN = "https://LIBRARY.invalid:443/list.m3u8?private=secret"
PIN = "192.168.2.8"
JSON = "https://library.invalid/album/info.json?q=test"
PNG = b"\x89PNG\r\n\x1a\nsynthetic"
JPEG = b"\xff\xd8\xffsynthetic"


class Errors(unittest.TestCase):
    def rejected(self, fn, *args, **kwargs):
        kind = lib.LibraryError if fn in (lib.metadata, lib.artwork, lib.metadata_url) else lx.SourceError
        with self.assertRaises(kind) as raised:
            fn(*args, **kwargs)
        msg = str(raised.exception)
        self.assertRegex(msg, "[一-龥]")
        self.assertNotRegex(msg, "secret|://|invalid|/home|token=")
        return msg


class Network(Errors):
    def setUp(self):
        self.dns = self.enterContext(patch.object(socket, "getaddrinfo"))
        self.addresses("8.8.8.8")
        self.connect = self.enterContext(patch.object(socket, "socket"))
        self.ssl = self.enterContext(patch.object(lib.ssl, "create_default_context"))
        self.ssl.return_value.wrap_socket.side_effect = lambda sock, **kw: sock

    def addresses(self, *addresses):
        self.dns.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
                                 for ip in addresses]

    def response(self, data, mime="text/plain", headers="", status=200):
        if isinstance(data, str):
            data = data.encode()
        head = f"HTTP/1.1 {status} Fake\r\nContent-Type: {mime}\r\n{headers}Connection: close\r\n\r\n"
        self.connect.return_value = wire = Wire(head.encode() + data)
        return wire

    def test_display_does_no_io_and_never_exposes_credentials_or_path(self):
        self.assertEqual(lx.links(URL), "source.invalid")
        self.assertEqual(lx.links("http://192.168.3.7:4567?token=secret"), "192.168.3.7")
        for url in (None, "", "https://host/a#secret", "https://user:secret@host/x",
                    "https://host/%0d", "https://host//second", "https://host\\secret",
                    "https://host/path\nx", "https://host/" + "x"*4096, "data:text/javascript,a",
                    "file:///home/secret.js", "javascript:x()", "ftp://host/x",
                    "http://8.8.8.8/x", "https://127.0.0.1/x", "https://0x7f000001",
                    "https://[::1]/", "https://localhost/a", "https://[::ffff:127.0.0.1]/",
                    "https://metadata.google.internal/x", "https://169.254.169.254/secret",
                    "https://host/track.mp3?q=secret", "https://host/list%2EM3U8",
                    "https://168.63.129.16", "https://224.1.2.3/", "https://0.0.0.0"):
            with self.subTest(url=url):
                self.assertEqual(lx.links(url), "")
                self.rejected(lx.fetch, url)
        self.connect.assert_not_called()
        self.dns.assert_not_called()

    def test_subscription_no_extension_bom_tls_origin_and_dns_pin(self):
        wire = self.response("\ufeff"+SCRIPT, "application/javascript; charset=utf-8")
        self.assertEqual(lx.fetch(URL), SCRIPT)
        self.dns.assert_called_once()
        self.connect.assert_called_once()
        self.assertEqual(wire.peer, ("8.8.8.8", 8443))
        self.assertEqual(self.ssl.return_value.wrap_socket.call_args.kwargs["server_hostname"],
                         "source.invalid")
        self.assertIn(b"GET /%E8%AE%A2%E9%98%85?token=secret%2B1 HTTP/1.1", wire.sent)
        self.assertIn(b"Host: source.invalid:8443", wire.sent)
        self.assertTrue(wire.closed)

    def test_lan_http_and_bad_dns_results(self):
        self.addresses(PIN)
        wire = self.response(SCRIPT)
        self.assertEqual(lx.fetch("http://nas.home?file=test"), SCRIPT)
        self.assertIn(b"GET /?file=test ", wire.sent)
        self.assertEqual(wire.peer, (PIN, 80))
        self.ssl.assert_not_called()
        self.connect.reset_mock()
        for addrs in (("169.254.169.254",), ("127.0.0.1",), (PIN, "8.8.8.8"),
                      ("10.2.3.4", "127.0.0.1"), ("::1",), ("100.100.100.200",)):
            self.addresses(*addrs)
            self.rejected(lx.fetch, URL)
        self.addresses("8.8.8.8")
        self.rejected(lx.fetch, "http://public.invalid/script")
        self.connect.assert_not_called()

    def test_cancel_before_dns_mid_stream_and_private_network_error(self):
        self.assertIn("取消", self.rejected(lx.fetch, URL, cancelled=lambda: True))
        self.dns.assert_not_called()
        wire = self.response(SCRIPT + " " * 90000)
        stop = lambda: not wire.reply.closed and wire.reply.tell() > 65536
        self.assertIn("取消", self.rejected(lx.fetch, URL, cancelled=stop))
        self.assertTrue(wire.closed)
        self.connect.side_effect = OSError("secret "+URL)
        self.rejected(lx.fetch, URL)

    def test_response_format_errors_limits_and_no_redirects(self):
        body = SCRIPT.encode().ljust(512 << 10)
        self.response(body, "text/javascript")
        self.assertEqual(lx.fetch(URL), body.decode())
        for data, mime, headers, status in (
                (body+b"x", "text/plain", "", 200),
                (SCRIPT, "text/plain", "Content-Length: 524289\r\n", 200),
                (SCRIPT, "text/plain", "Content-Length: 2000\r\n", 200),
                (SCRIPT, "text/plain", "Content-Encoding: gzip\r\n", 200),
                (SCRIPT, "text/plain", "Transfer-Encoding: chunked\r\nContent-Length: 2\r\n", 200),
                (SCRIPT, "text/html", "", 200), (SCRIPT, "audio/mpeg", "", 200),
                (SCRIPT, "text/plain", "Location: https://host.invalid/secret\r\n", 302),
                (SCRIPT, "text/plain", "", 403)):
            wire = self.response(data, mime, headers, status)
            before = self.connect.call_count
            self.rejected(lx.fetch, URL)
            self.assertEqual(self.connect.call_count, before + 1)
            self.assertTrue(wire.closed)

    def test_script_sniffing_without_running_or_following_links(self):
        for text in ("// test\n;(async () => {})();", "(function () {})()",
                     "lx.on('test', () => {});", "const url='https://host.invalid/secret';",
                     "/*test*/\nlet result=1;", "globalThis.lx.send('test');"):
            self.response(text, "application/octet-stream")
            self.assertEqual(lx.fetch(URL), text)
        self.assertEqual(self.connect.call_count, 6)
        for text in (b"", b"\xff\xfe", b"const s=1;\x00", b"var a=2;\x1b",
                     b"// const a=1;", "/* only comments */", "not a script",
                     '<!DOCTYPE html><script>const x=1;</script>', "/* hi */ <html></html>",
                     '{"example":"const a=1;"}', "['text']", b"\x89PNG\r\n\x1a\n"):
            self.response(text)
            self.rejected(lx.fetch, URL)

    def test_metadata_and_artwork_are_pinned_to_the_connected_origin(self):
        kw = dict(library_url=ORIGIN, pinned=PIN)
        self.assertEqual(lib.metadata_url(JSON, library_url=ORIGIN).netloc, "library.invalid")
        for text, value in (("\ufeff{\"title\":\"示例\"}", {"title": "示例"}), ("[]", [])):
            wire = self.response(text, "application/json")
            self.assertEqual(lib.metadata(JSON, **kw), value)
            self.assertEqual(wire.peer, (PIN, 443))
            self.assertNotIn(b"secret", wire.sent)
        for suffix, body, mime in (("JPG", JPEG, "image/jpeg"), ("png", PNG, "image/png"),
                                   ("jpeg", JPEG, "application/octet-stream")):
            wire = self.response(body, mime)
            self.assertEqual(lib.artwork("https://library.invalid/x."+suffix, **kw),
                             (body, suffix.lower()))
            self.assertEqual(wire.peer, (PIN, 443))
        self.dns.assert_not_called()

    def test_cross_origin_bad_pin_and_unsupported_formats_rejected_before_io(self):
        kw = dict(library_url=ORIGIN, pinned=PIN)
        for fn, ext in ((lib.metadata, "json"), (lib.artwork, "jpg")):
            for base in ("http://library.invalid/", "https://other.invalid/",
                         "https://library.invalid:4242/", "https://library.invalid/%2e%2e/",
                         "https://library.invalid/%2F/", "//library.invalid/", "/"):
                self.rejected(fn, base+"x."+ext, **kw)
            for pin in (None, "", "127.0.0.1", "169.254.169.254", "localhost", "0.0.0.0"):
                self.rejected(fn, "https://library.invalid/x."+ext, library_url=ORIGIN, pinned=pin)
            for suffix in ("mp3", "js", "svg", "txt", "m3u8", "jpg?x=.json" if ext == "json" else "json"):
                self.rejected(fn, "https://library.invalid/x."+suffix, **kw)
            self.rejected(fn, "https://192.168.2.3/x."+ext,
                          library_url="https://192.168.2.3/list.m3u", pinned=PIN)
            self.rejected(fn, "https://library.invalid/x."+ext, **kw, cancelled=lambda: True)
        self.dns.assert_not_called()
        self.connect.assert_not_called()

    def test_resources_require_valid_bounded_bodies(self):
        kw = dict(library_url=ORIGIN, pinned=PIN)
        for data in ("[NaN]", "[1e5000]", "null", "5", "<html>", "[", b"\xff", b"[]".ljust(65537)):
            self.response(data, "application/json")
            self.rejected(lib.metadata, JSON, **kw)
        self.response("[]", "application/json", "Location: https://host/secret\r\n", 302)
        self.rejected(lib.metadata, JSON, **kw)
        for data in (JPEG, "not an image", PNG.ljust((1 << 20)+1)):
            self.response(data, "image/png")
            self.rejected(lib.artwork, "https://library.invalid/image.png", **kw)
        self.dns.assert_not_called()

    def test_existing_library_load_yields_the_only_pin_used_for_sidecars(self):
        self.addresses(PIN)
        self.response("#EXTM3U\none.mp3")
        track, = lib.load(ORIGIN)
        self.addresses("127.0.0.1")
        kw = dict(library_url=track.url, pinned=track._ip)
        wire = self.response(b"[]".ljust(64 << 10), "application/json")
        self.assertEqual(lib.metadata(JSON, **kw), [])
        self.assertEqual(wire.peer, (PIN, 443))
        body = JPEG.ljust(1 << 20)
        wire = self.response(body, "image/jpeg")
        self.assertEqual(lib.artwork("https://library.invalid/x.jpeg", **kw), (body, "jpeg"))
        self.assertEqual(wire.peer, (PIN, 443))
        self.dns.assert_called_once()


def info(**changes):
    values = dict(st_uid=1000, st_mode=stat.S_IFREG | 0o600, st_nlink=1, st_dev=1,
                  st_ino=1, st_ctime_ns=1, st_mtime_ns=1, st_size=len(SCRIPT.encode()))
    return SimpleNamespace(**(values | changes))


class Local(Errors):
    def setUp(self):
        self.folder = self.enterContext(patch.object(lx.player, "_folder",
                                                     return_value=nullcontext((7, 1000))))

    def test_latest_twenty_safe_files_without_opening_contents(self):
        def entry(name, **kw):
            def check(*, follow_symlinks):
                self.assertFalse(follow_symlinks)
                return info(**kw)
            return SimpleNamespace(name=name, stat=check)
        entries = [entry(f"{i}.JS", st_mtime_ns=i) for i in range(23)]
        for kw in (dict(st_uid=0), dict(st_mode=stat.S_IFLNK | 0o600), dict(st_nlink=2),
                   dict(st_size=524289), dict(st_size=0), dict(st_mode=stat.S_IFREG | 0o666)):
            entries.append(entry("unsafe.js", st_mtime_ns=100, **kw))
        entries.extend(entry(name, st_mtime_ns=100) for name in (".bad.js", "x.txt", "x..y.js"))
        with patch.object(os, "scandir", return_value=nullcontext(entries)), \
                patch.object(os, "open") as opened:
            self.assertEqual(lx.local_names(), tuple(f"{i}.JS" for i in range(22, 2, -1)))
            opened.assert_not_called()
        self.folder.side_effect = FileNotFoundError
        self.assertEqual(lx.local_names(), ())
        self.folder.side_effect = PermissionError("/home/secret")
        self.rejected(lx.local_names)

    def test_reject_invalid_names_before_open(self):
        for name in (None, ".", ".js", "../x.js", "a\\x.js", "/secret.js", "a..b.js",
                     "a.mp3", "a.js ", "secret\x00.js", "a:secret.js", "a\u202e.js", "x"*240+".js"):
            self.rejected(lx.read_local, name)
        self.folder.assert_not_called()

    def test_pinned_local_read_and_replacement_detection(self):
        self.enterContext(patch.object(os, "O_PATH", 0x100, create=True))
        self.enterContext(patch.object(os, "O_NOFOLLOW", 0x200, create=True))
        opened = self.enterContext(patch.object(os, "open", side_effect=[8, 9]*10))
        closed = self.enterContext(patch.object(os, "close"))
        file_stat = self.enterContext(patch.object(os, "fstat", return_value=info()))
        read = self.enterContext(patch.object(os, "pread", create=True, return_value=SCRIPT.encode()))
        self.assertEqual(lx.read_local("示例.js"), SCRIPT)
        self.assertEqual(opened.call_args_list[0].kwargs, {"dir_fd": 7})
        self.assertEqual(opened.call_args_list[0].args, ("示例.js", 0x300))
        self.assertEqual(opened.call_args_list[1].args, ("/proc/self/fd/8", os.O_RDONLY))
        read.assert_called_once_with(9, 524289, 0)
        self.assertEqual([call.args[0] for call in closed.call_args_list], [8, 9])
        file_stat.side_effect = [info(), info(), info(), info(st_ctime_ns=2)]
        self.rejected(lx.read_local, "secret.js")
        file_stat.side_effect = None
        read.return_value = b"not JS"
        self.rejected(lx.read_local, "secret.js")
        file_stat.return_value = info(st_size=6)
        self.rejected(lx.read_local, "secret.js")
        read.reset_mock()
        for kw in (dict(st_nlink=2), dict(st_size=524289), dict(st_uid=0),
                   dict(st_mode=stat.S_IFLNK | 0o600)):
            file_stat.return_value = info(**kw)
            self.rejected(lx.read_local, "secret.js")
        read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
