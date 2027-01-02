"""Exercise the private keyboard bridge without opening a listening socket."""
from email.message import Message
from io import BytesIO
import json
import unittest
from unittest.mock import Mock, patch

from test_responsiveness import load_controller


class InputServerTests(unittest.TestCase):
    def setUp(self):
        self.controller = load_controller()
        self.events = []

        def acknowledge(event):
            kind, data, future = event
            self.events.append((kind, data))
            future.set_result({"ok": True, "private": "field" in data})

        self.controller.UI_QUEUE.put = acknowledge

    def request(self, data, *, mime="application/json", host="127.0.0.1:8890", extra=()):
        cls = self.controller.InputHandler
        handler = cls.__new__(cls)
        handler.path = "/phone_input"
        handler.headers = Message()
        handler.headers["Host"] = host
        handler.headers["Content-Type"] = mime
        for name, value in extra:
            handler.headers[name] = value
        body = json.dumps(data).encode("utf-8")
        handler.headers["Content-Length"] = str(len(body))
        handler.rfile = BytesIO(body)
        handler._send = Mock()
        handler.do_POST()
        handler._send.assert_called_once()
        status, mime, response = handler._send.call_args.args
        self.assertEqual(mime, "application/json")
        return status, json.loads(response)

    def test_loopback_listener_only(self):
        with patch.object(self.controller, "HTTPServer") as server:
            self.controller.start_push_server()
            server.assert_called_once_with(("127.0.0.1", 8890), self.controller.InputHandler)
            server.return_value.serve_forever.assert_called_once()

    def test_unmodified_messages_reach_the_ui_and_return_its_ack(self):
        for payload in (dict(action="type", text="测试", enter=True), dict(action="key", key="BackSpace"),
                        dict(action="type", field="bind", text="https://library.invalid/a.json", enter=False)):
            status, result = self.request(payload, mime="application/json; charset=utf-8")
            self.assertEqual(status, 200)
            self.assertEqual(self.events.pop(), ("phone_input", payload))
            self.assertEqual(result, {"ok": True, "private": "field" in payload, "mode": "slint"})

    def test_no_browser_posts_or_untrusted_hosts(self):
        data = dict(action="type", text="x")
        for options in (dict(host="other.invalid:8890"), dict(extra=[("Host", "other.invalid:8890")]),
                        dict(extra=[("Origin", "http://127.0.0.1:8890")]),
                        dict(extra=[("Sec-Fetch-Site", "cross-site")])):
            self.assertEqual(self.request(data, **options)[0], 403)
        self.assertEqual(self.request(data, mime="text/plain")[0], 415)
        self.assertEqual(self.request(data, extra=[("Content-Type", "text/plain")])[0], 415)
        self.assertFalse(self.events)

    def test_invalid_data_never_reaches_the_ui(self):
        for payload in (None, [], 1, {}, dict(action="open"), dict(action="key", key=[]),
                        dict(action="type", text=[]), dict(action="type", text="x", enter="false"),
                        dict(action="type", text="x", field="bind", enter=True),
                        dict(action="type", text="x", field="unknown"),
                        dict(action="type", text="x" * 4097, field="bind"),
                        dict(action="type", text="\ud800"), dict(action="type", text="x", key="Return")):
            status, result = self.request(payload)
            self.assertEqual(status, 400)
            self.assertFalse(result["ok"])
        self.assertFalse(self.events)


if __name__ == "__main__":
    unittest.main()
