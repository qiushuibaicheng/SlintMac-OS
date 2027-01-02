"""Board smoke test: RKLINK_BINARY=/path/to/rklink python3 -m unittest test_rklink

Loopback only. No real host, pairing, display, audio or user input required.
This exercises the SDP answer, ICE interface selection and shutdown. Use a
real peer and the KMS counters for throughput and screen checks.
"""
import json
import os
import selectors
import socket
import subprocess
import time
import unittest


def offer(port):
    transport = [
        "a=ice-ufrag:rklinktest",
        "a=ice-pwd:rklinktestonlylocal0123456789",
        "a=fingerprint:sha-256 " + ":".join(["AC"] * 32),
        "a=setup:actpass",
    ]
    lines = [
        "v=0", "o=- 1901 2 IN IP4 127.0.0.1", "s=-", "t=0 0",
        "a=group:BUNDLE 0 1",
        "m=video 9 UDP/TLS/RTP/SAVPF 96 105 106",
        "c=IN IP4 0.0.0.0",
        f"a=candidate:1 1 UDP 2122260223 127.0.0.1 {port} typ host",
        *transport, "a=mid:0", "a=sendonly", "a=rtcp-mux",
        "a=rtpmap:96 VP8/90000",
        "a=rtpmap:105 H264/90000", "a=rtcp-fb:105 nack",
        "a=rtcp-fb:105 nack pli",
        "a=fmtp:105 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f",
        "a=rtpmap:106 rtx/90000", "a=fmtp:106 apt=105",
        "m=application 9 UDP/DTLS/SCTP webrtc-datachannel",
        "c=IN IP4 0.0.0.0", *transport, "a=mid:1", "a=sctp-port:5000",
    ]
    return "\r\n".join(lines) + "\r\n"


@unittest.skipUnless(os.getenv("RKLINK_BINARY"), "needs RK3528 and rklink")
class ReceiverTest(unittest.TestCase):
    def start(self, message):
        self.proc = subprocess.Popen([os.environ["RKLINK_BINARY"]],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
        self.addCleanup(self.finish)
        self.proc.stdin.write(json.dumps(message).encode() + b"\n")
        deadline = time.monotonic() + 8
        with selectors.DefaultSelector() as sel:
            sel.register(self.proc.stdout, selectors.EVENT_READ)
            while sel.select(max(0, deadline - time.monotonic())):
                line = self.proc.stdout.readline()
                if not line:
                    self.fail("receiver exited without an event")
                result = json.loads(line)
                if result.get("event") != "stats":
                    return result
        self.fail("timed out waiting for receiver")

    def finish(self):
        try:
            self.proc.communicate(input=b'{"op":"quit"}\n', timeout=4)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.communicate()
            self.fail("receiver failed to stop")

    def test_loopback_answer(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("127.0.0.1", 0))
            result = self.start({"op": "offer", "ip": "127.0.0.1",
                                 "sdp": offer(sock.getsockname()[1])})
            self.assertEqual(result.get("event"), "answer", result.get("reason"))
            lines = result["sdp"].splitlines()
            self.assertIn("a=recvonly", lines)
            self.assertIn("a=rtpmap:105 H264/90000", lines)
            self.assertFalse(any("VP8/" in line for line in lines))
            candidates = [line.split() for line in lines if line.startswith("a=candidate:")]
            self.assertTrue(candidates)
            self.assertTrue(all(c[2].lower() == "udp" and c[4] == "127.0.0.1" and
                                c[6:8] == ["typ", "host"] for c in candidates))

    def test_incompatible_peer(self):
        result = self.start({"op": "offer", "ip": "127.0.0.1",
                             "sdp": offer(5000).replace("H264/", "VP9/")})
        self.assertEqual(result, {"event": "error", "reason": "codec-h264"})


if __name__ == "__main__":
    unittest.main()
