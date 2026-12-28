"""Synthetic HTTP and file signatures only. No network, credentials or music."""
import io
import os
import socket
import unittest
import threading
from unittest.mock import patch

import music_library as lib


class Wire:
    def __init__(self, reply):
        self.reply = io.BytesIO(reply)
        self.sent = bytearray()
        self.peer = None
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.closed = True

    def settimeout(self, _):
        pass

    def connect(self, peer):
        self.peer = peer

    def makefile(self, *_):
        return self.reply

    def sendall(self, data):
        self.sent.extend(data)


class Library(unittest.TestCase):
    url = "https://library.invalid:8443/歌单/list.m3u8?key=secret"
    nas = "http://192.168.3.8:8080/library/"
    headers = {
        "mp3": b"ID3", "m4a": b"\x00\x00\x00\x20ftyp", "wav": b"RIFF0123WAVE",
        "flac": b"fLaC", "aac": b"\xff\xf1", "opus": b"OggS", "ogg": b"OggS",
    }

    def setUp(self):
        self.wires = []
        self.dns = self.enterContext(patch.object(socket, "getaddrinfo",
                                                 return_value=self.addresses("8.8.8.8")))
        self.connect = self.enterContext(patch.object(socket, "socket", side_effect=self._wire))
        self.ssl = self.enterContext(patch.object(lib.ssl, "create_default_context"))
        self.ssl.return_value.wrap_socket.side_effect = lambda sock, **kw: sock

    @staticmethod
    def addresses(*ips):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 8443)) for ip in ips]

    def _wire(self, *_):
        return self.wires.pop(0)

    def reply(self, data, mime="application/octet-stream", status=200, headers=""):
        if isinstance(data, str):
            data = data.encode()
        prefix = (f"HTTP/1.1 {status} Fake\r\nContent-Type: {mime}\r\n"
                  f"{headers}Connection: close\r\n\r\n")
        wire = Wire(prefix.encode()+data)
        self.wires.append(wire)
        return wire

    def error(self, fn, *args, **kwargs):
        with self.assertRaises(lib.LibraryError) as caught:
            fn(*args, **kwargs)
        msg = str(caught.exception)
        self.assertNotIn("secret", msg)
        self.assertNotIn("://", msg)
        self.assertRegex(msg, r"[\u4e00-\u9fff]")
        return msg

    def test_relative_paths_title_signature_tls_and_dns_pin(self):
        playlist = self.reply("\ufeff#EXTM3U\r\n#EXTINF:15,艺术家 - 雨，风\r\n"
                              "../音乐/A B.MP3?token=secret%2F+a&ts=2\r\n"
                              "https://LIBRARY.invalid:8443/风.flac\r\n", "audio/x-mpegurl")
        audio = self.reply(b"ID3"+bytes(90000), "audio/mpeg")
        with patch.dict(os.environ, HTTPS_PROXY="http://localhost:9000"):
            tracks = lib.load(self.url)
            self.assertEqual(self.connect.call_count, 1)
            self.assertEqual([t.title for t in tracks], ["艺术家 - 雨，风", "风"])
            self.assertEqual([t.ext for t in tracks], ["mp3", "flac"])
            self.assertNotIn("secret", repr(tracks))
            self.assertNotIn("key=", tracks[0].url)
            self.assertTrue(tracks[0].url.endswith("/A%20B.MP3?token=secret%2F+a&ts=2"))
            self.dns.return_value = self.addresses("127.0.0.1")
            with lib.open_track(tracks[0]) as f:
                self.assertEqual(f.tell(), 0)
                self.assertEqual(f.read(3), b"ID3")
                self.assertEqual(f.seek(0, os.SEEK_END), 90003)
                self.assertFalse(f.writable())
                if os.name == "posix":
                    import fcntl
                    self.assertEqual(fcntl.fcntl(f.fileno(), fcntl.F_GETFL) & os.O_ACCMODE, os.O_RDONLY)
                    self.assertEqual(os.fstat(f.fileno()).st_nlink, 0)
        self.assertTrue(f.closed)
        self.assertEqual(self.dns.call_count, 1)
        self.assertEqual(playlist.peer, audio.peer)
        self.assertEqual(audio.peer, ("8.8.8.8", 8443))
        self.assertEqual(self.ssl.return_value.wrap_socket.call_args.kwargs["server_hostname"],
                         "library.invalid")
        self.assertIn(b"Host: library.invalid:8443\r\n", audio.sent)
        self.assertIn(b"token=secret%2F+a&ts=2 HTTP/1.1", audio.sent)
        for forbidden in (b"Referer:", b"Cookie:", b"Authorization:", b"key="):
            self.assertNotIn(forbidden, audio.sent)
        self.assertTrue(playlist.closed and audio.closed)

    def test_direct_links_no_automatic_download_and_all_containers(self):
        for ext, prefix in self.headers.items():
            with self.subTest(ext=ext):
                calls = self.connect.call_count
                track, = lib.load(self.nas+"%E9%9B%A8."+ext+"?auth=secret")
                self.assertEqual(self.connect.call_count, calls)
                self.assertEqual((track.title, track.ext), ("雨", ext))
                self.assertNotIn("secret", repr(track))
                data = prefix + bytes(64)
                self.reply(data)
                with lib.open_track(track) as f:
                    self.assertEqual(f.read(), data)
        self.ssl.assert_not_called()
        self.dns.assert_not_called()

    def test_nas_hostname_and_legacy_chinese_playlist(self):
        self.dns.return_value = self.addresses("172.16.2.10")
        wire = self.reply("#EXTINF:-1,冬雪\n冬雪.ogg".encode("gb18030"), "text/plain")
        track, = lib.load("http://nas.home:5555/all.m3u")
        self.assertEqual(track.title, "冬雪")
        self.assertEqual(wire.peer, ("172.16.2.10", 5555))
        self.ssl.assert_not_called()

    def test_chunked_file_and_default_https_port_for_ipv6(self):
        track, = lib.load("https://[2606:4700:4700::abcd]/a.flac")
        wire = self.reply(b"4\r\nfLaC\r\n8\r\n12345678\r\n0\r\n\r\n", "audio/flac",
                          headers="Transfer-Encoding: chunked\r\n")
        with lib.open_track(track) as f:
            self.assertEqual(f.read(), b"fLaC12345678")
        self.assertEqual(wire.peer, ("2606:4700:4700::abcd", 443))
        self.assertIn(b"Host: [2606:4700:4700::abcd]\r\n", wire.sent)
        self.dns.assert_not_called()

    def test_reject_invalid_host_schemes_and_control_bytes(self):
        for url in ("http://8.8.8.8/", "http://100.100.100.200/", "http://172.32.0.1/",
                    "https://127.1/", "https://0x7f000001/", "https://2130706433/",
                    "https://localhost/", "https://localhost.localdomain/", "https://[::1]/",
                    "https://[::ffff:127.0.0.1]/", "https://[fe80::1%25eth0]/",
                    "https://[64:ff9b::7f00:1]/", "https://169.254.169.254/",
                    "https://metadata.google.internal/", "https://168.63.129.16/",
                    "https://0.0.0.0/", "https://239.2.2.2/", "https://[ff02::1]/",
                    "https://user:secret@nas/", "https://host\\evil/", "https://host/%0A",
                    "https://host/\t", "javascript:", "file:///", "ftp://nas/"):
            with self.subTest(url=url):
                self.error(lib.load, url+"sample.m3u")
        for url in ("", None, self.nas+"list.html", self.nas+"song.js", self.nas+"a.mp3#secret"):
            self.error(lib.load, url)
        self.connect.assert_not_called()
        self.dns.assert_not_called()

    def test_reject_forbidden_and_mixed_dns_results(self):
        for ips in (("127.0.0.1",), ("169.254.169.254",), ("8.8.8.8", "10.10.2.3"),
                    ("10.0.0.3", "127.0.0.1"), ("fe80::1",)):
            self.dns.return_value = self.addresses(*ips)
            self.error(lib.load, self.url)
        self.dns.return_value = self.addresses("8.8.8.8")
        self.error(lib.load, "http://outside.invalid/all.m3u")
        self.error(lib.load, "http://outside.invalid/song.mp3")
        self.connect.assert_not_called()

    def test_cross_origin_hls_and_disguised_files_are_not_followed(self):
        for bad in ("https://elsewhere.invalid/a.mp3", "//elsewhere.invalid/a.mp3",
                    "https://library.invalid/a.mp3", "http://library.invalid:8443/a.mp3",
                    "https://user:secret@library.invalid:8443/a.mp3", "file:///tmp/file.mp3",
                    "nested.m3u", "#EXT-X-TARGETDURATION:10\nfile.aac", "song.js", "index.html"):
            with self.subTest(bad=bad):
                before = self.connect.call_count
                self.reply("#EXTM3U\nok.mp3\n"+bad)
                self.error(lib.load, self.url)
                self.assertEqual(self.connect.call_count, before+1)
        track, = lib.load(self.nas+"file.mp3")
        for mime, body in (("text/html", "ID3<script>"), ("audio/mpeg", "#EXTM3U\nsong.mp3"),
                           ("audio/mpeg", "<script>"), ("application/javascript", "ID3")):
            self.reply(body, mime)
            self.error(lib.open_track, track)

    def test_no_redirect_or_private_error_text(self):
        self.reply("", status=302, headers="Location: https://elsewhere.invalid/secret\r\n")
        self.error(lib.load, self.url)
        self.assertEqual(self.connect.call_count, 1)
        self.reply("secret.mp3")
        self.ssl.return_value.wrap_socket.side_effect = OSError("bad cert "+self.url)
        self.error(lib.load, self.url)
        self.dns.side_effect = OSError(self.url)
        self.error(lib.load, self.url)

    def test_limits_truncation_and_cancellation(self):
        track, = lib.load(self.nas+"file.mp3")
        with patch.object(lib, "MAX_BYTES", 32):
            for extra in ("Content-Length: 100\r\n", "", "Content-Encoding: gzip\r\n"):
                self.reply(b"ID3"+bytes(31), headers=extra)
                self.error(lib.open_track, track)
        self.reply(b"ID3", headers="Content-Length: 20\r\n")
        self.error(lib.open_track, track)
        self.reply("file.mp3\n"*1001)
        self.error(lib.load, self.url)
        with patch.object(lib, "MAX_LIST", 5):
            self.reply("file.mp3")
            self.error(lib.load, self.url)
        count = self.connect.call_count
        self.assertIn("取消", self.error(lib.load, self.url, cancelled=lambda: True))
        self.assertIn("取消", self.error(lib.open_track, track, cancelled=lambda: True))
        self.assertEqual(self.connect.call_count, count)
        wire = self.reply(b"ID3"+bytes(200000))
        stop = lambda: not wire.reply.closed and wire.reply.tell() > 65536
        self.assertIn("取消", self.error(lib.open_track, track, cancelled=stop))
        self.assertTrue(wire.closed)

    def test_bounded_catalogue_header(self):
        url = lib.web_url(self.nas+"entry.json")
        wire = self.reply("{}")
        with lib._response(url, "", lambda: False, float("inf"), user_agent="Catalogue/1") as (r,_):
            self.assertEqual(r.read(), b"{}")
        self.assertIn(b"User-Agent: Catalogue/1\r\n",wire.sent)
        for value in ("a\r\nOther: value", "a"*257, "a\x00"):
            wire = self.reply("{}")
            with self.assertRaises(lib.LibraryError), lib._response(
                    url,"",lambda:False,float("inf"),user_agent=value):
                pass
            self.assertFalse(wire.sent)

    @unittest.skipUnless(hasattr(os,"memfd_create"),"Linux memfd")
    def test_streaming_rejects_wrong_signature_limits_and_truncation(self):
        from music_stream import Transfer
        t, = lib.load(self.nas+"sample.wav")
        for data, size in ((b"RIFF1234WAVE", 20), (bytes(128), 128),
                           (b"RIFF1234WAVE",lib.MAX_BYTES+1)):
            self.reply(data,headers=f"Content-Length: {size}\r\n")
            with Transfer(t,lambda:False) as transfer, self.assertRaises(lib.LibraryError):
                with transfer.media():
                    self.fail("invalid response reached player")
            self.assertFalse(transfer.worker.is_alive())

    @unittest.skipUnless(hasattr(os,"memfd_create"),"Linux memfd")
    def test_pipe_then_seekable_reader_without_second_get(self):
        from music_stream import Transfer
        import fcntl
        t, = lib.load(self.nas+"sample.mp3")
        data = b"\xff\xfb\x90\0"+bytes(480000-4)
        self.reply(data,headers=f"Content-Length: {len(data)}\r\n")
        write = Transfer.write
        resume = threading.Event()
        def paced(transfer, block):
            write(transfer,block)
            resume.wait(2)
        with patch.object(Transfer,"write",paced), Transfer(t,lambda:False) as transfer:
            try:
                with transfer.media() as fd:
                    self.assertTrue(transfer.streaming)
                    self.assertEqual(transfer.seconds,30.)
                    self.assertFalse(transfer.done.is_set())
                    self.assertEqual(os.read(fd,4),data[:4])
            finally:
                resume.set()
            with transfer.media(require_file=True) as fd:
                self.assertFalse(transfer.streaming)
                self.assertEqual(fcntl.fcntl(fd,fcntl.F_GETFL)&os.O_ACCMODE,os.O_RDONLY)
                self.assertEqual(os.lseek(fd,0,os.SEEK_END),len(data))
        self.assertEqual(self.connect.call_count,1)
        self.assertFalse(transfer.worker.is_alive())
        self.assertFalse(transfer.pump.is_alive())


class StreamInfo(unittest.TestCase):
    def test_lengths_from_synthetic_headers(self):
        from music_stream import duration, _ogg_clock, _ogg_end
        wav = bytearray(44)
        wav[12:16], wav[36:40] = b"fmt ", b"data"
        wav[28:32], wav[40:44] = (88200).to_bytes(4,"little"),(882000).to_bytes(4,"little")
        self.assertEqual(duration("wav",wav,882044),10.)
        self.assertEqual(duration("wav",wav,885000),0.)
        flac = bytearray(44)
        flac[18:26] = ((48000<<44)+144000).to_bytes(8,"big")
        self.assertEqual(duration("flac",flac,1025),3.)
        mp3 = b"ID3"+bytes(7)+b"\xff\xfb\x90\0"+bytes(32)
        mp3 += b"Xing\0\0\0\1"+(1000).to_bytes(4,"big")
        self.assertAlmostEqual(duration("mp3",mp3,1234567),1152000/44100)
        ogg = b"OggS\0\2"+bytes(20)+b"\1\x13OpusHead\1\2"+(312).to_bytes(2,"little")
        end = b"OggS\0\4"+(48312).to_bytes(8,"little")+bytes(4)
        self.assertEqual(_ogg_end(end,_ogg_clock(ogg)),1.)
        self.assertEqual(_ogg_end(end[:-1]+b"X",_ogg_clock(ogg)),0.)


class RemoteAudio(unittest.TestCase):
    """Script-resolved addresses. Fixture sockets only, no real network."""
    def setUp(self):
        self.wires = []
        self.dns = self.enterContext(patch.object(socket, "getaddrinfo",
                                                 return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                                                                ("8.8.8.8", 80))]))
        self.enterContext(patch.object(socket, "socket",
                                       side_effect=lambda *a, **k: self.wires.pop(0)))
        ssl = self.enterContext(patch.object(lib.ssl, "create_default_context"))
        ssl.return_value.wrap_socket.side_effect = lambda sock, **kw: sock

    def reply(self, data, mime="audio/mpeg", status=200, headers=""):
        if isinstance(data, str):
            data = data.encode()
        prefix = (f"HTTP/1.1 {status} Fake\r\nContent-Type: {mime}\r\n"
                  f"Content-Length: {len(data)}\r\n{headers}Connection: close\r\n\r\n").encode()
        wire = Wire(prefix + data)
        self.wires.append(wire)
        return wire

    class Out:
        def __init__(self):
            self.length = None
            self.data = bytearray()
        def begin_audio(self, length):
            self.length = length
        def write(self, block):
            self.data.extend(block)


    @unittest.skipUnless(hasattr(os,"memfd_create"),"Linux anonymous files")
    def test_expired_reference_signal_reaches_player_only_for_rejected_open(self):
        import music_player as music
        from music_stream import Transfer
        track=lib.RemoteTrack("Test","https://cdn.invalid/test.flac","flac")
        for code,expired in ((410,True),(403,True),(503,False)):
            self.reply(b"","text/plain",code)
            with self.subTest(status=code),Transfer(track,lambda:False) as tx:
                with self.assertRaises(music._MusicError) as error:
                    with music._progressive(tx):
                        self.fail("no media")
                self.assertEqual(isinstance(error.exception,music._RejectedReference),expired)

    def test_remote_audio_streams_and_follows_bounded_redirects(self):
        import time
        first = self.reply(b"", "text/plain", 302, "Location: https://cdn.invalid/next/song.mp3?x=1\r\n")
        body = b"ID3" + bytes(60000)
        second = self.reply(body, "audio/mpeg")
        out = self.Out()
        lib.fetch_remote("http://cdn.invalid/song.mp3", out, lambda: False, time.monotonic() + 5)
        self.assertEqual(out.length, len(body))
        self.assertEqual(bytes(out.data), body)
        self.assertIn(b"GET /next/song.mp3?x=1 HTTP/1.1", second.sent)
        self.assertNotIn(b"Referer:", second.sent)
        self.assertTrue(first.closed and second.closed)

    def test_remote_audio_rejects_private_wrong_types_and_loopback_redirects(self):
        import time
        out = self.Out()
        for url in ("file:///etc/passwd", "ftp://cdn.invalid/a.mp3", "http://localhost/a.mp3",
                    "http://127.0.0.1/a.mp3", "http://192.0.2.1/a.mp3"):
            with self.subTest(url=url), self.assertRaises(lib.LibraryError):
                lib.fetch_remote(url, out, lambda: False, time.monotonic() + 5)
        self.reply("<html></html>", "text/html")
        with self.assertRaises(lib.LibraryError):
            lib.fetch_remote("http://cdn.invalid/page", out, lambda: False, time.monotonic() + 5)
        self.reply(b"", "text/plain", 302, "Location: http://127.0.0.1/private.mp3\r\n")
        with self.assertRaises(lib.LibraryError):
            lib.fetch_remote("http://cdn.invalid/redirect", out, lambda: False, time.monotonic() + 5)
        for _ in range(4):
            self.reply(b"", "text/plain", 302, "Location: http://cdn.invalid/loop.mp3\r\n")
        with self.assertRaises(lib.LibraryError):
            lib.fetch_remote("http://cdn.invalid/loop.mp3", out, lambda: False, time.monotonic() + 5)

    def test_detect_ext_from_leading_bytes(self):
        self.assertEqual(lib.detect_ext(b"fLaC" + bytes(8)), "flac")
        self.assertEqual(lib.detect_ext(b"OggS" + bytes(8)), "ogg")
        self.assertEqual(lib.detect_ext(b"RIFF\0\0\0\0WAVEfmt "), "wav")
        self.assertEqual(lib.detect_ext(b"\0\0\0\x20ftypM4A "), "m4a")
        self.assertEqual(lib.detect_ext(b"ID3\x04\0\0\0\0\0\0\0\0"), "mp3")
        self.assertEqual(lib.detect_ext(b"\xff\xfb\x90\0" + bytes(8)), "mp3")
        self.assertEqual(lib.detect_ext(b"\xff\xf1\x50\0" + bytes(8)), "aac")
        self.assertEqual(lib.detect_ext(b"short"), "")
        self.assertEqual(lib.detect_ext(b"<html>not audio</html>"), "")

    def test_open_remote_track_sniffs_container(self):
        import time
        body = b"fLaC" + bytes(200)
        self.reply(body, "audio/flac")
        with patch.object(lib, "fetch_remote", wraps=lib.fetch_remote) as fetch:
            with lib.open_track(lib.RemoteTrack("演示 - 星河", "http://cdn.invalid/a", "")) as f:
                self.assertEqual(f.read(4), b"fLaC")
            self.assertEqual(fetch.call_args.args[0], "http://cdn.invalid/a")
        self.reply(b"<html>not audio</html>", "text/html")
        with self.assertRaises(lib.LibraryError):
            lib.open_track(lib.RemoteTrack("演示", "http://cdn.invalid/b", ""))


if __name__ == "__main__":
    unittest.main()
