"""Offline phone keyboard regressions. No sockets, real X11 clients or user data."""
from email.message import Message
from io import BytesIO
import ipaddress
import json
import stat
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import phone_kb_server as kb


class PhoneKeyboardTests(unittest.TestCase):
    def setUp(self):
        self.marker = self.enterContext(patch.object(kb, "native_session", return_value=(1, 2, 3)))
        self.xorg = self.enterContext(patch.object(kb, "is_x11_active", return_value=False))
        self.wg = self.enterContext(patch.object(
            kb, "wg_interface", return_value=ipaddress.IPv4Interface("192.0.2.7/24")))
        self.run = self.enterContext(patch.object(kb.subprocess, "run"))
        self.forward = self.enterContext(patch.object(
            kb, "forward_to_slint", return_value={"ok": True, "mode": "slint"}))
        self.runtime = self.enterContext(patch.object(kb.os, "listdir", return_value=["slint-native-test"]))
        self.enterContext(patch.object(kb.time, "sleep"))
        account = SimpleNamespace(pw_uid=1001, pw_gid=1002)
        self.enterContext(patch.dict(sys.modules, pwd=SimpleNamespace(getpwnam=lambda _: account)))

    def request(self, body=None, path="/api/type", *, peer="192.0.2.6", local="192.0.2.7",
                host=None, origin="same", content_type="application/json", site=None, extra=()):
        handler = kb.PhoneKbHandler.__new__(kb.PhoneKbHandler)
        handler.client_address = (peer, 10000)
        handler.connection = Mock()
        handler.connection.getsockname.return_value = (local, kb.PORT)
        handler.command = "GET" if body is None else "POST"
        handler.path = path
        handler.headers = Message()
        host = host or f"{local}:{kb.PORT}"
        handler.headers["Host"] = host
        if origin is not None:
            handler.headers["Origin"] = f"http://{host}" if origin == "same" else origin
        if site:
            handler.headers["Sec-Fetch-Site"] = site
        data = json.dumps(body).encode()
        handler.headers["Content-Length"] = str(len(data))
        handler.headers["Content-Type"] = content_type
        for name, value in extra:
            handler.headers[name] = value
        handler.rfile = BytesIO(data)
        handler._send = Mock()
        if handler.command == "POST":
            handler.do_POST()
        else:
            handler.do_GET()
        handler._send.assert_called_once()
        code, mime, payload = handler._send.call_args.args
        return code, payload if mime.startswith("text/html") else json.loads(payload)

    def test_music_qr_pages_stay_local_and_discard_query(self):
        for field, (title, label, _) in kb.MUSIC_FORMS.items():
            code, page = self.request(path=f"/{field}?from=camera")
            self.assertEqual(code, 200)
            self.assertIn(f"<h1>{title}</h1>", page)
            self.assertIn(label, page)
            self.assertIn("field:'" + field + "'", page)
            self.assertEqual(page.count("<button"), 1)
            self.assertEqual(page.count("<textarea"), 1)
            self.assertEqual(page.count("fetch("), 1)
            # Avoid turning a legitimate same-origin POST into Origin: null.
            self.assertIn('name="referrer" content="same-origin"', page)
            self.assertIn("mode:'same-origin'", page)
            self.assertIn("referrerPolicy:'origin'", page)
            for forbidden in ("from=camera", "localStorage", "/api/status", "setInterval", "__FIELD__"):
                self.assertNotIn(forbidden, page)
        self.assertIn("save && !j.private", self.request(path="/")[1])
        self.forward.assert_not_called()
        self.run.assert_not_called()

    def test_private_link_needs_the_music_windows_acknowledgement(self):
        self.marker.return_value = None
        lan = dict(local="198.51.100.17", peer="198.51.100.8")
        link = "https://source.invalid/我的歌单.m3u8"
        req = dict(text=link, field="bind", enter=False, target="slint")
        # A previous desktop version only acknowledged enqueue.
        self.assertEqual(self.request(req, **lan)[0], 409)
        for field in ("bind", "add", "song"):
            for result in (dict(ok=True, detail="收到"), dict(ok=False, error="窗口已关闭")):
                self.forward.return_value = dict(private=True, **result)
                code, response = self.request(dict(req, field=field), **lan)
                self.assertEqual((code, response), (200, self.forward.return_value))
                self.forward.assert_called_with(dict(action="type", text=link, field=field, enter=False))
        self.run.assert_not_called()

    def test_music_links_cannot_send_enter_keys_or_cross_desktop_modes(self):
        req = dict(text="链接", target="slint", field="bind")
        for marker, xorg, mode in ((1, False, "native"), (None, True, "x11")):
            self.marker.return_value = marker
            self.xorg.return_value = xorg
            self.assertEqual(self.request(dict(req, target=mode))[0], 409)
        self.xorg.return_value = False
        self.assertEqual(self.request(dict(req, key="Return"), "/api/key")[0], 400)
        for fields in (dict(enter=True), dict(field="other"), dict(field=[]),
                       dict(field=None), dict(text="x"*4097)):
            code, response = self.request(dict(req, **fields))
            self.assertEqual(code, 400)
            self.assertTrue(response["private"])
        self.assertEqual(self.request(dict(text="x", field="bind"))[0], 409)
        self.forward.assert_not_called()
        self.run.assert_not_called()

    def test_native_status_and_mac_only_clipboard(self):
        self.assertEqual(self.request(path="/api/status", origin=None)[1]["mode"], "native")
        code, response = self.request({"text": "输入", "enter": True, "target": "native"},
                                      content_type="application/json; charset=UTF-8")
        self.assertEqual((code, response["mode"]), (200, "native"))
        self.runtime.assert_called_once_with("/run")
        self.assertEqual([c.args[0][-1] for c in self.run.call_args_list], ["-i", "ctrl+v", "Return"])
        for call in self.run.call_args_list:
            argv = call.args[0]
            self.assertEqual(argv[:5], ["/usr/bin/setpriv", "--reuid=1001", "--regid=1002",
                                         "--clear-groups", "--no-new-privs"])
            self.assertTrue(call.kwargs["check"])
            self.assertEqual(call.kwargs["env"]["XAUTHORITY"], "/run/slint-native-test/Xauthority")
            self.assertNotIn("输入", argv)
        self.assertEqual(self.run.call_args_list[0].kwargs["input"], "输入".encode())

    def test_native_rejects_off_network_cross_origin_and_non_json(self):
        for fields in (dict(peer="198.51.100.9"), dict(local="198.51.100.17"),
                       dict(origin=None), dict(origin="http://other.invalid"),
                       dict(host="other.invalid:8891"), dict(site="cross-site")):
            with self.subTest(fields=fields):
                self.assertEqual(self.request({"text": "x"}, **fields)[0], 403)
        self.assertEqual(self.request({"text": "x"}, content_type="text/plain")[0], 415)
        for error in (ImportError, OSError, ValueError):
            self.wg.side_effect = error
            self.assertEqual(self.request({"text": "x"})[0], 403)
        self.run.assert_not_called()
        self.forward.assert_not_called()

    def test_native_loopback_and_shortcut_allowlist(self):
        local = {"peer": "127.0.0.1", "local": "127.0.0.1", "host": "localhost:8891"}
        self.assertEqual(self.request({"key": "unknown"}, "/api/key", **local)[0], 400)
        self.assertEqual(self.request({"key": "clear"}, "/api/key", **local)[0], 200)
        self.assertEqual([c.args[0][-1] for c in self.run.call_args_list], ["ctrl+a", "BackSpace"])
        self.wg.assert_not_called()

    def test_no_return_after_clipboard_or_paste_failure(self):
        for count in (1, 2):
            self.run.reset_mock()
            self.run.side_effect = [None] * (count - 1) + [subprocess.CalledProcessError(1, "input")]
            self.assertEqual(self.request({"text": "x", "enter": True})[0], 503)
            self.assertEqual(self.run.call_count, count)
            self.assertNotIn("Return", [c.args[0][-1] for c in self.run.call_args_list])

    def test_session_change_stops_delivery_without_cross_mode_fallback(self):
        self.assertEqual(self.request({"text": "x", "target": "x11"})[0], 409)
        self.runtime.return_value = ["slint-native-a", "slint-native-b"]
        self.assertEqual(self.request({"text": "x"})[0], 503)
        self.run.assert_not_called()
        self.runtime.return_value = ["slint-native-test"]
        self.marker.side_effect = [1, 1, 1, 2]  # status, xclip, paste, Enter
        self.assertEqual(self.request({"text": "x", "enter": True})[0], 503)
        self.assertEqual(self.run.call_count, 2)
        self.forward.assert_not_called()

    def test_legacy_lan_slint_and_linkpad(self):
        self.marker.return_value = None
        lan = dict(local="198.51.100.17", peer="198.51.100.8", origin=None)
        self.assertEqual(self.request({"text": "测试"}, **lan)[1]["mode"], "slint")
        self.forward.assert_called_once_with({"action": "type", "text": "测试", "enter": False})
        self.xorg.return_value = True
        self.assertEqual(self.request({"key": "Return"}, "/api/key", **lan)[1]["mode"], "x11")
        self.assertEqual(self.run.call_args.args[0], ["/usr/bin/xdotool", "key", "--clearmodifiers", "Return"])
        self.runtime.assert_not_called()
        self.wg.assert_not_called()

    def test_lan_rejects_other_origins_and_form_posts_in_all_modes(self):
        self.marker.return_value = None
        for xorg in (False, True):
            self.xorg.return_value = xorg
            for fields in (dict(origin="null"), dict(origin="https://other.invalid"),
                           dict(origin=None, site="cross-site"), dict(site="same-site"),
                           dict(origin=None, extra=[("Referer", "http://other.invalid/")]),
                           dict(host="other.invalid:8891"),
                           dict(extra=[("Origin", "http://other.invalid")]),
                           dict(extra=[("Host", "other.invalid:8891")])):
                with self.subTest(xorg=xorg, fields=fields):
                    self.assertEqual(self.request({"text": "x"}, **fields)[0], 403)
                    self.assertEqual(self.request({"key": "Return"}, "/api/key", **fields)[0], 403)
            for fields in (dict(content_type="text/plain"), dict(content_type="application/x-www-form-urlencoded"),
                           dict(extra=[("Content-Type", "text/plain")])):
                self.assertEqual(self.request({"text": "x"}, origin=None, **fields)[0], 415)
        self.run.assert_not_called()
        self.forward.assert_not_called()

    def test_music_qr_same_origin_and_legacy_lan_send(self):
        self.marker.return_value = None
        self.forward.return_value = {"ok": True, "private": True}
        data = dict(text="https://library.invalid/test.json", field="bind", target="slint")
        lan = dict(local="198.51.100.17", peer="198.51.100.8")
        for browser in (dict(origin=None), dict(site="same-origin"),
                        dict(origin=None, extra=[("Referer", "http://198.51.100.17:8891/bind")])):
            self.assertEqual(self.request(data, **lan, **browser), (200, self.forward.return_value))
        self.assertEqual(self.forward.call_count, 3)
        self.wg.assert_not_called()


class MarkerTests(unittest.TestCase):
    def test_forward_long_chinese_link_uses_utf8(self):
        data = dict(action="type", text="https://source.invalid/" + "字"*4000 + ".json",
                    field="bind", enter=False)
        with patch.object(kb, "HTTPConnection") as connection:
            response = connection.return_value.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"ok":true,"private":true}'
            self.assertTrue(kb.forward_to_slint(data)["private"])
        connection.assert_called_once_with("127.0.0.1", 8890, timeout=3)
        method, path, body, headers = connection.return_value.request.call_args.args
        self.assertEqual((method, path, headers), ("POST", "/phone_input", {"Content-Type": "application/json"}))
        connection.return_value.close.assert_called_once()
        self.assertLess(len(body), 16384)
        self.assertEqual(json.loads(body), data)

    def test_bridge_refuses_redirects_and_non_acknowledgements(self):
        for status, body in ((307, b'{"ok":true}'), (200, b'[]'), (200, b'{"ok":1}')):
            with patch.object(kb, "HTTPConnection") as connection:
                response = connection.return_value.getresponse.return_value.__enter__.return_value
                response.status, response.read.return_value = status, body
                with self.assertRaises(OSError):
                    kb.forward_to_slint({"action": "key", "key": "Return"})
                connection.return_value.request.assert_called_once()
                connection.return_value.close.assert_called_once()

    def test_marker_must_be_private_and_root_owned(self):
        info = SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o600, st_size=12,
                               st_dev=1, st_ino=2, st_mtime_ns=3)
        with patch.object(kb.os, "stat", return_value=info) as check:
            self.assertEqual(kb.native_session(), (1, 2, 3))
            check.assert_called_once_with(kb.NATIVE_AUTH, follow_symlinks=False)
            info.st_uid = 1001
            with self.assertRaises(PermissionError):
                kb.native_session()
            check.side_effect = FileNotFoundError
            self.assertIsNone(kb.native_session())


if __name__ == "__main__":
    unittest.main()
