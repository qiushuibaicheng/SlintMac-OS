"""Offline inbox tests. HTTP tests use an ephemeral loopback socket only."""
import contextlib
import errno
import http.client
import io
import ipaddress
import json
import os
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import quote

import inbox
import net_profile


class TestProfile(unittest.TestCase):
    def setUp(self):
        self.name = b"wg0"
        self.flags = 1
        self.family = socket.AF_INET
        self.address = "10.72.15.42"
        self.mask = "255.255.255.240"
        for mocked in (patch.dict(sys.modules, {"fcntl": Mock(ioctl=self.ioctl)}),
                       patch.object(net_profile.socket, "socket")):
            mocked.start()
            self.addCleanup(mocked.stop)

    def ioctl(self, fd, op, request):
        self.assertEqual(request, struct.pack("16s24x", b"wg0"))
        if op == 0x8913:
            return struct.pack("16sH22x", self.name, self.flags)
        value = {0x8915: self.address, 0x891B: self.mask}[op]
        return struct.pack("16sH2x4s16x", self.name, self.family, ipaddress.IPv4Address(value).packed)

    def test_live_interface(self):
        self.assertEqual(str(net_profile.wg_interface()), "10.72.15.42/28")
        self.address = "172.21.14.5"
        self.mask = "255.255.255.0"
        self.assertEqual(str(net_profile.wg_interface()), "172.21.14.5/24")
        self.flags = 0
        with self.assertRaises(OSError):
            net_profile.wg_interface()
        self.assertEqual(str(net_profile.wg_interface(require_up=False)), "172.21.14.5/24")

    def test_invalid_interface(self):
        for field, value in (("name", b"wg1"), ("family", socket.AF_INET6),
                             ("address", "0.0.0.0"), ("mask", "255.0.255.0"),
                             ("mask", "0.0.0.255"), ("mask", "0.0.0.0")):
            with self.subTest(field=field, value=value), patch.object(self, field, value):
                with self.assertRaises(ValueError):
                    net_profile.wg_interface()


class TestBounds(unittest.TestCase):
    def test_listen_address(self):
        for ip in ("192.168.77.15", "10.72.15.42", "172.21.14.5"):
            self.assertEqual(ip, inbox._address(ip))
        for ip in ("", 0x0A000001, "0.0.0.0", "127.0.0.1", "169.254.1.2", "203.0.113.9", "::"):
            with self.assertRaises(ValueError):
                inbox.start(ip, None)
        with self.assertRaises(ValueError):
            inbox.start("10.72.15.42", None, mode="wg1")

    @patch.object(net_profile, "wg_interface")
    def test_changed_address_and_peer_limits(self, profile):
        profile.return_value = ipaddress.IPv4Interface("10.72.15.42/28")
        self.assertEqual(str(inbox._binding("10.72.15.42", "wg")), "10.72.15.32/28")
        profile.assert_called_once_with(require_up=True)
        for ip, mode in (("10.72.15.42", "lan"), ("10.72.15.43", "wg"),
                         ("10.72.15.43", "lan"), ("192.168.77.15", "wg")):
            with self.assertRaises(ValueError):
                inbox._binding(ip, mode)
        self.assertEqual(str(inbox._binding("192.168.77.15", "lan")), "192.168.77.0/24")
        profile.assert_called_with(require_up=False)
        profile.return_value = ipaddress.IPv4Interface("172.21.14.5/20")
        with self.assertRaises(ValueError):
            inbox._binding("10.72.15.42", "wg")
        with self.assertRaises(ValueError):
            inbox._binding("172.21.13.90", "lan")
        self.assertEqual(str(inbox._binding("172.21.14.5", "wg")), "172.21.14.0/24")

    @patch.object(net_profile, "wg_interface")
    def test_no_tunnel_and_failed_probe(self, profile):
        for code in (errno.ENODEV, errno.ENXIO, errno.EADDRNOTAVAIL):
            profile.side_effect = OSError(code, "not configured")
            self.assertEqual(str(inbox._binding("10.72.15.42", "lan")), "10.72.15.0/24")
            with self.assertRaises(OSError):
                inbox._binding("10.72.15.42", "wg")
        for failure in (OSError(errno.EPERM, "denied"), ValueError("invalid interface")):
            profile.side_effect = failure
            for mode in ("lan", "wg"):
                with self.assertRaises(type(failure)):
                    inbox._binding("10.72.15.42", mode)

    @patch.object(net_profile, "wg_interface", return_value=ipaddress.IPv4Interface("10.72.15.42/28"))
    def test_worker_checks_identity_and_mode_before_bind(self, profile):
        for uid, ip, mode, allowed in ((0, "10.72.15.42", "wg", False),
                                       (1001, "10.72.15.42", "lan", False),
                                       (1001, "10.72.15.43", "wg", False),
                                       (1001, "10.72.15.42", "wg", True)):
            record = json.dumps([ip, "test", 0, mode]).encode()
            with self.subTest(uid=uid, ip=ip, mode=mode), contextlib.ExitStack() as stack:
                stack.enter_context(patch.object(sys, "stdin", Mock(buffer=io.BytesIO(record))))
                stack.enter_context(patch.object(os, "geteuid", return_value=uid, create=True))
                stack.enter_context(patch.object(inbox, "_directory", return_value=11))
                stack.enter_context(patch.object(os, "close"))
                receiver = stack.enter_context(patch.object(inbox, "_Receiver"))
                receiver.return_value.__enter__.return_value.remaining.return_value = 0
                output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                inbox._worker()
                self.assertEqual(json.loads(output.getvalue())[0], "expired" if allowed else "error")
                if allowed:
                    self.assertEqual(receiver.call_args.args[0], (ip, inbox.PORT))
                    self.assertEqual(str(receiver.call_args.kwargs["subnet"]), "10.72.15.32/28")
                else:
                    receiver.assert_not_called()
        self.assertEqual(profile.call_count, 3)

    def test_token_and_close(self):
        with patch.object(inbox._Session, "_run", return_value=None):
            one, two = [inbox.start("10.72.15.42", None, mode="wg") for _ in range(2)]
            self.assertRegex(one.url, r"^http://10\.72\.15\.42:8892/#[A-Za-z0-9_-]{32}$")
            self.assertNotEqual(one.url, two.url)
            one.close()
            one.close()
            self.assertTrue(one._stop.is_set())
            two.close()

    def test_name_restrictions(self):
        self.assertEqual(inbox._name(quote("晚霞 2.JPG")), "晚霞 2.JPG")
        for name in ("..%2Fsecret.txt", "/tmp/a.jpg", ".profile.txt", "a%00.gif", "x%5Cy.txt",
                     "..%2Fsource.js", ".hidden.js", "source.js%00", "source.js.html", "source.mjs",
                     "C:a.txt", "a\u202E.mp4", "a.bat", "a.svg", "a.html", "a" * 237 + ".txt"):
            with self.assertRaises(ValueError, msg=name):
                inbox._name(name)

    def test_reject_mislabeled_media(self):
        for ext in inbox._TYPES - {"txt", "lrc", "js"}:
            self.assertFalse(inbox._matches(ext, b"fake content"))
        self.assertTrue(inbox._matches("png", b"\x89PNG\r\n\x1a\n"))

    def test_js_limit_applies_before_opening_output(self):
        self.assertEqual(inbox.MAX_JS_BYTES, 512 * 1024)
        with patch.object(inbox, "_output") as output:
            for size in (0, -1, 512 * 1024 + 1):
                with self.assertRaises(ValueError):
                    inbox._receive(None, "source.JS", size, io.BytesIO())
            output.assert_not_called()


class TestPage(unittest.TestCase):
    def setUp(self):
        self.events, self.buffer = [], io.BytesIO()
        self.srv = inbox._Receiver(("127.0.0.1", 0), "secret", time.monotonic() + 60, None,
                                   lambda *args: self.events.append(args),
                                   subnet=ipaddress.IPv4Network("127.0.0.0/24"))
        thread = threading.Thread(target=self.srv.serve_forever, args=(.02,), daemon=True)
        thread.start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        out = patch.object(inbox, "_output", side_effect=lambda *args: contextlib.nullcontext(self.buffer))
        self.output = out.start()
        self.addCleanup(out.stop)

    def request(self, path="/upload", body=b"received", method="POST", **kwargs):
        conn = http.client.HTTPConnection(*self.srv.server_address, timeout=3)
        try:
            headers = {"X-Inbox-Token": "secret", "X-File-Name": quote("读我.txt")}
            headers.update(kwargs)
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def test_root_only_and_unauthorized(self):
        code, body = self.request("/", b"", "GET")
        self.assertEqual(code, 200)
        self.assertNotIn(b"secret", body)
        self.assertEqual(self.request("/upload", b"", "GET")[0], 404)
        for header in ({"Origin": "http://another"}, {"Host": "untrusted"}, {"X-Inbox-Token": "wrong"}):
            self.assertEqual(self.request(**header)[0], 403)
        self.srv.deadline = 0
        self.assertFalse(self.srv.verify_request(None, ("127.0.0.1", 36)))
        self.output.assert_not_called()

    def test_size_and_type(self):
        self.assertEqual(self.request(body=b"")[0], 413)
        self.assertEqual(self.request(**{"Content-Length": str(inbox.MAX_BYTES + 1)})[0], 413)
        self.assertEqual(self.request(**{"X-File-Name": "malware.sh"})[0], 400)
        self.output.assert_not_called()
        self.assertEqual(self.request(body=b"\xff")[0], 400)
        self.assertEqual(self.request(body=b"\x00")[0], 400)
        self.assertEqual(self.request(**{"X-File-Name": "fake.jpg"})[0], 400)
        self.assertFalse(self.events)

    def test_utf8_and_progress(self):
        payload = b"a" * 131071 + "苹果".encode()
        self.assertEqual(self.request(body=payload)[0], 201)
        self.assertEqual(self.buffer.getvalue(), payload)
        self.assertEqual(self.events, [("received", inbox.DEST + "/读我.txt")])
        code, response = self.request("/progress", b"")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(response)["done"], len(payload))
        self.assertNotIn("读我", response.decode())

    def test_lrc_upload_is_small_utf8_and_has_no_read_endpoint(self):
        name = "样本 1.LrC"
        headers = {"X-File-Name": quote(name)}
        status, page = self.request("/", b"", "GET")
        self.assertEqual(status, 200)
        self.assertIn(b".lrc", page)
        self.assertEqual(self.request(body=b"x", **headers,
                         **{"Content-Length": str(inbox.MAX_LRC_BYTES + 1)})[0], 413)
        self.output.assert_not_called()
        for payload in (b"[00:01]\xff", b"[00:01]\x00", b"\xe4\xb8"):
            self.assertEqual(self.request(body=payload, **headers)[0], 400)
        self.assertFalse(self.events)
        payload = "\ufeff[00:01.2]示例".encode()
        self.assertEqual(self.request(body=payload, **headers)[0], 201)
        self.assertEqual(self.buffer.getvalue(), payload)
        self.assertEqual(self.events, [("received", inbox.DEST + "/" + name)])
        self.assertEqual(self.request("/" + quote(name), b"", "GET")[0], 404)

    def test_js_is_upload_only_utf8_and_never_returned(self):
        name = "测试源.Js"
        headers = {"X-File-Name": quote(name)}
        _, page = self.request("/", b"", "GET")
        self.assertIn(b".js", page)
        self.assertIn(b"512 KiB", page)
        self.assertIn("手动导入".encode(), page)
        self.assertEqual(self.request(body=b"sample", **headers, **{"X-Inbox-Token": "wrong"})[0], 403)
        self.assertEqual(self.request(body=b"", **headers)[0], 413)
        self.assertEqual(self.request(body=b"x", **headers,
                                     **{"Content-Length": str(512 * 1024 + 1)})[0], 413)
        self.output.assert_not_called()
        for data in (b"//\xff", b"//\x00", b"//\xe4\xb8"):
            self.assertEqual(self.request(body=data, **headers)[0], 400)
        self.assertFalse(self.events)
        # A multibyte UTF-8 sequence straddles the receiver's first 128 KiB chunk.
        data = (b"// private-fixture".ljust(131071) + "样本".encode()).ljust(512 * 1024)
        status, response = self.request(body=data, **headers)
        self.assertEqual(status, 201)
        self.assertEqual(self.buffer.getvalue(), data)
        self.assertEqual(self.events, [("received", inbox.DEST + "/" + name)])
        self.assertNotIn(b"private-fixture", response)
        for path in ("/" + quote(name), "/upload/" + quote(name), "/download"):
            self.assertEqual(self.request(path, b"", "GET")[0], 404)
        for status, body in (self.request("/", b"", "GET"), self.request("/progress", b"")):
            self.assertEqual(status, 200)
            self.assertNotIn(b"private-fixture", body)
            self.assertNotIn(name.encode(), body)

    def test_busy_and_truncated(self):
        with self.srv.upload:
            self.assertEqual(self.request()[0], 409)
        with self.assertRaises(ValueError):
            inbox._receive(self.srv, "clip.txt", 100, io.BytesIO(b"incomplete"))
        self.assertFalse(self.events)


@unittest.skipUnless(sys.platform == "linux", "uses Linux dirfd and /proc")
class TestStorage(unittest.TestCase):
    def test_atomic_and_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "Downloads" / "Inbox"
            fd = inbox._directory(str(folder))
            try:
                target = folder / "a.txt"
                with inbox._output(fd, target.name, 5) as out:
                    out.write(b"hello")
                    self.assertFalse(target.exists())
                self.assertEqual(target.stat().st_mode & 0o777, 0o600)
                (folder / "symlink.txt").symlink_to(target)
                for name in ("a.txt", "symlink.txt"):
                    with self.assertRaises(FileExistsError), inbox._output(fd, name, 3) as out:
                        out.write(b"bad")
                with self.assertRaises(ValueError), inbox._output(fd, "interrupted.txt", 2):
                    raise ValueError("interrupted")
                self.assertEqual(target.read_bytes(), b"hello")
                self.assertEqual(len(list(folder.iterdir())), 2)
            finally:
                os.close(fd)
            (Path(tmp) / "link").symlink_to(folder)
            with self.assertRaises(OSError):
                inbox._directory(str(Path(tmp) / "link"))
