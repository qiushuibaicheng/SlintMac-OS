"""Offline LinkPad protocol checks. Never use an actual PC or saved identity."""
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

if importlib.util.find_spec("cryptography") is None:
    raise unittest.SkipTest("Install cryptography for the LinkPad signaling tests")

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

spec = importlib.util.spec_from_file_location("linkpad_client", Path(__file__).with_name("linkpad_client.py"))
lp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lp)

PC, BOX, LAN = "10.23.45.1", "10.23.45.2", "192.168.7.26"
PIN = hashlib.sha256(b"test leaf").hexdigest()
TOKEN, KEY, NONCE = "T" * 43, "K" * 43, "N" * 43
URL = f"https://{PC}:41866/#v1.{TOKEN}.{PIN}"


def sdp(ip):
    return f"v=0\r\na=candidate:1 1 UDP 200 {ip} 41414 typ host\r\n"


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())) / "device"
        self.c = lp.LinkPadClient(self.directory)
        # Tests can inject individual POSTs, but no real sockets should ever open.
        self.enterContext(patch.object(lp.http.client.HTTPSConnection, "connect",
                                       side_effect=AssertionError("unexpected network request")))

    def _wireguard(self):
        self.enterContext(patch.object(lp,"wireguard_peer",return_value=(PC,PIN,BOX)))

    def test_discovery_is_not_authorization(self):
        self._wireguard()
        self.c._post=Mock(return_value={"name":"My PC","state":"ready","nonce":NONCE})
        self.assertEqual(self.c.discover(),("ready","My PC"))
        self.assertEqual(self.c._post.call_count,1)
        self.assertEqual(self.c._post.call_args.args[0],"/box/discover")
        self.assertFalse(self.c.paired)
        self.assertFalse(lp.LinkPadClient(self.directory).paired)

    def test_wg_approval_signature_then_reconnect_without_new_prompt(self):
        self._wireguard()
        codes=[]
        self.c._post=Mock(side_effect=[
            {"name":"Work","state":"ready","nonce":NONCE},
            {"key":KEY,"code":"084345"},
            {"offer":sdp(PC),"remembered":True},{}])
        self.assertEqual(self.c.connect(auto=True,on_code=codes.append),sdp(PC))
        self.c.close()
        self.assertEqual(codes,["084345"])
        post=self.c._post.call_args_list
        self.assertEqual([r.args[0] for r in post],["/box/discover","/box/request","/poll","/bye"])
        req=post[1].args[1]
        key=serialization.load_der_public_key(base64.b64decode(req["publicKey"]))
        key.verify(base64.b64decode(req["signature"]), f"LinkPad/box/v1\n{PIN}\n{NONCE}".encode(),
                   ec.ECDSA(hashes.SHA256()))
        c=lp.LinkPadClient(self.directory)
        self.assertTrue(c.paired)
        c._post=Mock(side_effect=[{"name":"Work","state":"paired"},
                                  {"nonce":NONCE},{"key":KEY},{"offer":sdp(PC)},{}])
        self.assertEqual(c.connect(auto=True,on_code=self.fail),sdp(PC))
        c.close()
        self.assertEqual([r.args[0] for r in c._post.call_args_list],
                         ["/box/discover","/challenge","/resume","/poll","/bye"])

    def test_busy_full_and_invalid_hosts_never_ask_to_pair(self):
        self._wireguard()
        for state in ("busy","full","invalid","ready"):
            self.c._post=Mock(return_value={"name":"My PC","state":state})
            with self.assertRaises(lp.LinkPadError):
                self.c.connect(auto=True)
            self.assertEqual(self.c._post.call_count,1)
        self.c._post=Mock(return_value={"name":"bad\nname","state":"paired"})
        with self.assertRaises(lp.LinkPadError):
            self.c.discover()

    def test_connection_must_use_wireguard_source(self):
        self._wireguard()
        conn=Mock()
        conn.sock.getsockname.return_value=(LAN,45678)
        with patch.object(lp,"_PinnedHTTPS",return_value=conn):
            with self.assertRaisesRegex(lp.LinkPadError,"WireGuard"):
                self.c.discover()
        self.assertEqual(conn.source_address,(BOX,0))
        conn.request.assert_not_called()

    def test_rejected_request_never_saves_a_grant(self):
        self._wireguard()
        self.c._post=Mock(side_effect=[{"name":"PC","state":"ready","nonce":NONCE},
             {"key":KEY,"code":"084345"},lp.LinkPadError("请求已取消"),{}])
        with self.assertRaisesRegex(lp.LinkPadError,"取消"):
            self.c.connect(auto=True)
        self.assertFalse(lp.LinkPadClient(self.directory).paired)
        self.assertEqual(self.c._post.call_args.args[0],"/bye")

    def test_temporary_and_remembered(self):
        codes = []
        for remember in (False, True):
            c = lp.LinkPadClient(self.directory)
            c.local_ip = BOX
            post = c._post = Mock(side_effect=[
                {"key": KEY, "code": "000032"}, {"offer": sdp(PC), "remembered": remember}, {}, {}])
            self.assertEqual(c.connect(URL, codes.append), sdp(PC))
            c.answer(sdp(BOX))
            c.close()
            c.close()
            self.assertEqual([call.args[0] for call in post.call_args_list],
                             ["/join", "/poll", "/answer", "/bye"])
            self.assertEqual(post.call_args_list[0].args[1]["token"], TOKEN)
            self.assertEqual(post.call_args_list[2].args[1], {"key": KEY, "answer": sdp(BOX)})
            self.assertEqual(post.call_args_list[3].args[1], {"key": KEY})
            self.assertEqual(lp.LinkPadClient(self.directory).paired, remember)
            path = self.directory / "identity.json"
            data = path.read_text()
            for value in (TOKEN, KEY, "000032", "a=candidate"):
                self.assertNotIn(value, data)
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(codes, ["000032", "000032"])

    def test_resume_signs_pinned_origin_challenge(self):
        public = self.c.public_key()
        self.c.trust(PC, PIN)
        again = lp.LinkPadClient(self.directory)
        self.assertEqual(again.public_key(), public)
        again._post = Mock(side_effect=[{"nonce": NONCE}, {"key": KEY}, {"offer": sdp(PC)}, {}])
        again.connect()
        again.close()
        routes = again._post.call_args_list
        self.assertEqual(routes[0].args, ("/challenge", {"publicKey": public}))
        path, body = routes[1].args
        self.assertEqual(path, "/resume")
        self.assertEqual(body["nonce"], NONCE)
        self.assertEqual(body["publicKey"], public)
        verifier = serialization.load_der_public_key(base64.b64decode(public, validate=True))
        verifier.verify(base64.b64decode(body["signature"], validate=True),
                        f"LinkPad/resume/v1\n{PIN}\n{NONCE}".encode(), ec.ECDSA(hashes.SHA256()))

    def test_rejected_certificate_sends_nothing(self):
        fake = Mock()
        fake.getpeercert.return_value = b"different leaf"
        with patch.object(lp.http.client.HTTPSConnection, "connect", lambda conn: setattr(conn, "sock", fake)):
            with self.assertRaisesRegex(lp.LinkPadError, "证书"):
                self.c.connect(URL)
        fake.sendall.assert_not_called()
        fake.close.assert_called_once()

    def test_pinned_json_origin(self):
        response = Mock(status=200)
        response.read.return_value = b'{"nonce":"test"}'
        conn = Mock()
        conn.sock.getsockname.return_value = (BOX, 52000)
        conn.getresponse.return_value = response
        self.c.trust(PC, PIN)
        self.c._pin = PIN
        with patch.object(lp, "_PinnedHTTPS", return_value=conn):
            self.assertEqual(self.c._post("/challenge", {"publicKey": "test"}), {"nonce": "test"})
        method, path, payload, headers = conn.request.call_args.args
        self.assertEqual((method, path), ("POST", "/challenge"))
        self.assertEqual(json.loads(payload), {"publicKey": "test"})
        self.assertEqual(headers["Origin"], f"https://{PC}:41866")
        self.assertEqual(self.c.local_ip, BOX)

    def test_cancellation_releases_pending_pair(self):
        cancel = threading.Event()
        self.c._post = Mock(side_effect=[{"key": KEY, "code": "123456"}, {}])
        with self.assertRaisesRegex(lp.LinkPadError, "取消"):
            self.c.connect(URL, lambda code: cancel.set(), cancel)
        self.assertEqual(self.c._post.call_args.args, ("/bye", {"key": KEY}))
        self.assertFalse(self.c.paired)

    def test_no_replacement_on_damaged_file(self):
        self.c.public_key()
        path = self.directory / "identity.json"
        path.write_text("{}")
        with self.assertRaises(lp.LinkPadError):
            lp.LinkPadClient(self.directory)
        self.assertEqual(path.read_text(), "{}")

    @unittest.skipUnless(os.name == "posix", "Unix permissions")
    def test_no_shared_directory_or_key(self):
        self.c.public_key()
        for path in (self.directory, self.directory / "identity.json"):
            old = path.stat().st_mode & 0o777
            path.chmod(old | 0o040)
            with self.assertRaises(lp.LinkPadError):
                lp.LinkPadClient(self.directory)
            path.chmod(old)

    def test_never_trust_unrelated_or_malformed_origins(self):
        self.c._post = Mock()
        for replacement in ("127.0.0.1", "169.254.169.254", "8.8.8.8", "192.168.000.1",
                            "10.1.0.333", "10.9.8.7@192.168.7.1", "localhost"):
            with self.assertRaises(lp.LinkPadError):
                self.c.connect(URL.replace(PC, replacement))
        for link in (URL.replace("https", "http"), URL[:-1], URL + "\nmore", URL.replace("41866", "443")):
            with self.assertRaises(lp.LinkPadError):
                self.c.connect(link)
        self.c._post.assert_not_called()

    def test_prefer_wireguard_fail_over_only_on_unreachability(self):
        self.c.trust(LAN, PIN)
        self.c.trust(PC, PIN)
        with patch.dict(os.environ, {"SLINT_WG_PC": PC}):
            c = lp.LinkPadClient(self.directory)
        self.assertEqual(c.host, PC)
        c._post = Mock(side_effect=lp.LinkPadError("电脑正在使用"))
        with self.assertRaisesRegex(lp.LinkPadError, "使用"):
            c.connect()
        self.assertEqual(c._post.call_count, 1)
        c._post = Mock(side_effect=[lp._Offline(), {"nonce": NONCE}, {"key": KEY}, {"offer": sdp(LAN)}, {}])
        self.assertEqual(c.connect(), sdp(LAN))
        self.assertEqual(c.host, LAN)
        c.close()

    def test_keep_only_bound_udp_host_candidates(self):
        extra = (sdp(LAN)[5:] + sdp(PC)[5:].replace("UDP", "TCP")
                 + sdp(PC)[5:].replace("host", "relay") + sdp(PC)[5:].replace("41414", "22"))
        self.assertEqual(lp._direct_sdp(sdp(PC) + extra, PC), sdp(PC))
        for bad in (None, sdp(LAN), sdp(PC) + "\x00", "v=0\r\n" + extra, sdp(PC) * 1400):
            with self.assertRaises(lp.LinkPadError):
                lp._direct_sdp(bad, PC)


if __name__ == "__main__":
    unittest.main()
