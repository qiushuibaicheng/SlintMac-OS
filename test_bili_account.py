"""Offline tests only. All QR, login, session and recommendation data are fake."""
import importlib.util
import json
import stat
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

spec = importlib.util.spec_from_file_location("bili_account", Path(__file__).with_name("bili_account.py"))
account = importlib.util.module_from_spec(spec)
spec.loader.exec_module(account)

KEY = "test" * 8
QR = "https://account.bilibili.com/h5/account-h5/auth/scan-web?navhide=1&callback=close&qrcode_key=" + KEY
SESSION = "FAKE%2Ctest22%3D"
NAV = "https://api.bilibili.com/x/web-interface/nav"


def response(data, *, code=0, status=200, cookies=()):
    obj = MagicMock(status=status)
    obj.__enter__.return_value = obj
    obj.headers = Message()
    for c in cookies:
        obj.headers["Set-Cookie"] = c
    obj.read.return_value = json.dumps({"code": code, "data": data}).encode("utf-8")
    return obj


def video(n):
    return {"goto": "av", "bvid": f"BV{n:010d}", "cid": 1234, "title": "测试",
            "owner": {"name": "甲"}, "duration": 70, "stat": {"view": 12500},
            "pic": "http://i1.hdslb.com/bfs/archive/test.jpg"}


class TestAccount(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())) / "bili"
        self.enterContext(patch.object(account, "_DIR", self.directory))
        self.https = self.enterContext(patch.object(account.http.client, "HTTPSConnection"))
        self.conn = self.https.return_value
        self.addCleanup(account.cancel)

    def fake_permissions(self):
        # Fixture files live under a normal user's temporary directory on Windows.
        self.enterContext(patch.object(account, "_private", return_value=True))
        for name in ("O_NOFOLLOW", "O_NONBLOCK"):
            self.enterContext(patch.object(account.os, name, getattr(account.os, name, 0), create=True))
        if not hasattr(account.os, "fchmod"):
            self.enterContext(patch.object(account.os, "fchmod", create=True))

    def begin(self):
        self.conn.getresponse.return_value = response({"url": QR, "qrcode_key": KEY})
        self.assertEqual(account.begin(), (QR, KEY))

    def test_full_flow_only_keeps_session_cookie_then_logout_stays_local(self):
        self.fake_permissions()
        self.begin()
        self.conn.getresponse.side_effect = [
            response({"code": 86101}), response({"code": 86090}),
            response({"code": 0, "refresh_token": "never-store"},
                     cookies=["irrelevant=test", "SESSDATA=" + SESSION + "; HttpOnly; Secure"]),
            response({"isLogin": True, "uname": "测试昵称"}),
        ]
        for state in ("waiting", "confirm", "ok"):
            self.assertEqual(account.poll(KEY), state)
            self.assertNotIn("Cookie", self.conn.request.call_args.kwargs["headers"])
        self.assertEqual(account.poll(KEY), "expired")
        self.assertTrue(account.active())
        self.assertEqual(list(self.directory.iterdir()), [self.directory / "session"])
        self.assertEqual((self.directory / "session").read_bytes(), SESSION.encode())
        self.assertEqual(account.status(), "测试昵称")
        self.assertEqual(self.conn.request.call_args.kwargs["headers"]["Cookie"], "SESSDATA=" + SESSION)
        self.assertEqual(self.https.call_args.args[0], "api.bilibili.com")
        self.https.reset_mock()
        account.logout()
        self.assertFalse(account.active())
        self.https.assert_not_called()

    def test_cancel_during_poll_keeps_previous_login(self):
        self.fake_permissions()
        account._save(SESSION)
        self.begin()

        def cancel_first():
            account.cancel()
            return response({"code": 0}, cookies=["SESSDATA=wouldreplace"])

        self.conn.getresponse.side_effect = cancel_first
        self.assertEqual(account.poll(KEY), "expired")
        self.assertEqual(account._session(), SESSION)
        self.assertEqual(account.poll(KEY), "expired")
        self.assertEqual(self.conn.getresponse.call_count, 2)

    def test_expired_and_missing_cookie_do_not_follow_callbacks(self):
        self.begin()
        self.conn.getresponse.return_value = response({"code": 86038})
        self.assertEqual(account.poll(KEY), "expired")
        self.begin()
        self.conn.getresponse.return_value = response(
            {"code": 0, "url": "https://example.invalid/?ticket=private"},
            cookies=["SESSDATA=BAD\r\nInjected:yes"])
        with self.assertRaises(account.AccountError):
            account.poll(KEY)
        self.assertEqual(self.https.call_count, 4)
        self.assertFalse(account.active())

    def test_unsafe_qr_and_error_messages(self):
        self.assertTrue(account._valid_qr(QR + "&from=", KEY))
        self.assertFalse(account._valid_qr(QR + "&from=other", KEY))
        for unsafe in (QR.replace("close", "https://example.invalid"), QR + "&callback=close",
                       QR.replace(KEY, "z" * 32), QR.replace("scan-web", "other"), QR + "#login"):
            self.assertFalse(account._valid_qr(unsafe, KEY))
        self.conn.getresponse.return_value = response({"url": QR.replace(".com/", ".com.bad/"),
                                                       "qrcode_key": KEY})
        with self.assertRaises(account.AccountError) as caught:
            account.begin()
        self.assertNotIn(KEY, str(caught.exception))
        self.begin()
        self.conn.getresponse.side_effect = OSError("network " + KEY)
        with self.assertRaises(account.AccountError) as caught:
            account.poll(KEY)
        self.assertNotIn(KEY, str(caught.exception))
        self.assertTrue(caught.exception.__suppress_context__)

    def test_whitelist_and_no_redirect(self):
        for url in (NAV.replace("https:", "http:"), NAV.replace(".com/", ".com.invalid/"),
                    NAV.replace(".com/", ".com@localhost/"), NAV.replace(".com/", ".com:443/"),
                    NAV + "#fragment", NAV + "?q=\r\nX:test", NAV + "/../admin",
                    "https://api.bilibili.com/x/unsafe", QR):
            with self.assertRaises(account.AccountError):
                account.get_json(url)
        self.https.assert_not_called()
        redirect = response(None, status=302)
        redirect.headers["Location"] = "https://example.invalid/"
        self.conn.getresponse.return_value = redirect
        with patch.object(account, "_session", return_value=SESSION):
            with self.assertRaises(account.AccountError):
                account.get_json(NAV)
        self.https.assert_called_once()
        redirect.read.assert_not_called()
        self.conn.close.assert_called_once()

    def test_authorised_get_paths_and_anonymous_headers(self):
        self.conn.getresponse.return_value = response({})
        for path in ("/x/player/playurl?bvid=BV0000000001&cid=10", "/x/web-interface/view?bvid=BV0000000001"):
            account.get_json("https://api.bilibili.com" + path, timeout=2)
            self.assertEqual(self.conn.request.call_args.args, ("GET", path))
            self.assertNotIn("Cookie", self.conn.request.call_args.kwargs["headers"])

    def test_only_clear_explicitly_expired_unchanged_session(self):
        self.fake_permissions()
        account._save(SESSION)
        self.conn.getresponse.side_effect = [TimeoutError(), response({}, code=-412),
                                             response({"isLogin": False}, code=-101)]
        for active in (True, True, False):
            self.assertEqual(account.status(), "")
            self.assertEqual(account.active(), active)
        account._save(SESSION)

        def changed():
            account._save("another-session")
            return response({"isLogin": False})

        self.conn.getresponse.side_effect = changed
        self.assertEqual(account.status(), "")
        self.assertEqual(account._session(), "another-session")

    def test_untrusted_storage_rejected(self):
        for kind, mode, directory in ((stat.S_IFDIR, 0o700, True), (stat.S_IFREG, 0o600, False)):
            info = SimpleNamespace(st_uid=0, st_mode=kind | mode, st_nlink=1)
            self.assertTrue(account._private(info, directory))
            for uid, flags in ((1, kind | mode), (0, kind | mode | 4), (0, stat.S_IFLNK | mode)):
                info.st_uid, info.st_mode = uid, flags
                self.assertFalse(account._private(info, directory))
        with patch.object(account, "_private", return_value=False):
            with self.assertRaises(account.AccountError):
                account._save(SESSION)
        self.assertFalse(account.active())

    def test_replacement_failure_has_no_partial_file(self):
        self.fake_permissions()
        account._save(SESSION)
        with patch.object(account.os, "replace", side_effect=OSError()):
            with self.assertRaises(account.AccountError):
                account._save("another-session")
        self.assertEqual(account._session(), SESSION)
        self.assertEqual(list(self.directory.iterdir()), [self.directory / "session"])

    def test_recommendation_contract(self):
        data = {"mid": 123, "item": [dict(video(1), goto="live"), dict(video(2), ad_info=True),
                                      dict(video(3), rights={"pay": 1}), video(4), video(5),
                                      *[video(n) for n in range(5, 14)]]}
        self.conn.getresponse.return_value = response(data)
        with patch.object(account, "_session", return_value=SESSION):
            rows = account.recommend(2, exclude=[video(4)["bvid"]])
        self.assertIn("fresh_idx=2", self.conn.request.call_args.args[1])
        self.assertEqual([v["bvid"] for v in rows], [video(n)["bvid"] for n in range(5, 11)])
        self.assertEqual(rows[0], {"bvid": video(5)["bvid"], "cid": "1234", "title": "测试",
                                   "pic": "https://i1.hdslb.com/bfs/archive/test.jpg",
                                   "author": "甲", "meta": "1.2万播放 · 1:10"})
        self.assertTrue(rows[-1]["has_more"])

    def test_never_present_anonymous_as_personal(self):
        with self.assertRaises(account.AccountError):
            account.recommend()
        self.https.assert_not_called()
        self.conn.getresponse.return_value = response({"mid": 0, "item": [video(1)]})
        with patch.object(account, "_session", return_value=SESSION):
            with self.assertRaises(account.AccountError):
                account.recommend()


if __name__ == "__main__":
    unittest.main()
