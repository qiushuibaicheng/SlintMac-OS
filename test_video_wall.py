"""Offline tests for video_wall. No display, user files, FFmpeg or network."""
import importlib.util
import os
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


spec = importlib.util.spec_from_file_location("video_wall", Path(__file__).with_name("video_wall.py"))
wall = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wall)


class Decoder:
    def __init__(self, blocked=False, color=1):
        self.stdout = self
        self.count = 0
        self.color = color
        self.blocked = blocked
        self.reading = threading.Event()
        self.killed = threading.Event()
        self.reaped = threading.Event()

    def readinto(self, out):
        self.count += 1
        self.reading.set()
        if self.blocked:
            self.killed.wait(timeout=2)
            return 0
        out[0] = self.color
        return len(out)

    def kill(self):
        self.killed.set()

    def wait(self):
        self.reaped.set()

    def close(self):
        pass


def until(predicate):
    end = time.monotonic() + 2
    while time.monotonic() < end:
        result = predicate()
        if result:
            return result
        time.sleep(.003)
    raise AssertionError("decoder did not reach expected state")


class VideoWallTests(unittest.TestCase):
    def start(self, *decoders):
        self.enterContext(patch.object(wall, "_start", side_effect=decoders))
        instance = wall.VideoWall()
        self.addCleanup(instance._worker.join, 2)
        self.addCleanup(instance.close)
        instance.set_source("anime")
        return instance

    def test_inbox_only(self):
        self.assertEqual(wall._path("anime"), wall.ANIME)
        for name in ("a b.MOV", "foo.m4v", "video.mp4"):
            self.assertEqual(wall._path(str(wall.INBOX / name)), wall.INBOX / name)
        for bad in ("http://example.org/movie.mp4", "file:///x", "../video.m4v",
                    "/tmp/v.mp4", str(wall.INBOX / "a.m3u8"), str(wall.INBOX / "../a.mp4")):
            with self.assertRaises(ValueError):
                wall._path(bad)

    def test_decoder_uses_fd_and_drops_all_extra_groups(self):
        account = SimpleNamespace(pw_uid=1001, pw_gid=1002)
        source = str(wall.INBOX / "示例.mp4")
        with patch.dict(sys.modules, pwd=SimpleNamespace(getpwnam=lambda _: account)), \
                patch.object(wall, "_open_file", return_value=42), \
                patch.object(wall.os, "close") as close, \
                patch.object(wall.subprocess, "Popen") as popen:
            wall._start(source)
            close.assert_called_once_with(42)
            args, kwargs = popen.call_args.args[0], popen.call_args.kwargs
            self.assertEqual((kwargs["user"], kwargs["group"], kwargs["extra_groups"]),
                             (1001, 1002, []))
            self.assertEqual(kwargs["pass_fds"], (42,))
            self.assertIn("/proc/self/fd/42", args)
            self.assertNotIn(source, args)
            self.assertIn("--pdeathsig", args)
            self.assertEqual(args[args.index("-protocol_whitelist") + 1], "file")
            self.assertIn("fps=12", args[args.index("-vf") + 1])
            self.assertNotIn("-vf", wall._command(42, True))

    def test_reads_complete_rgb_even_with_short_pipe_reads(self):
        stream = Mock()
        stream.readinto.side_effect = [301, wall.FRAME_BYTES - 301]
        frame = wall._read_frame(stream)
        self.assertEqual(frame.shape, (720, 960, 3))
        self.assertEqual(frame.format, "B")
        self.assertEqual(frame.nbytes, wall.FRAME_BYTES)
        stream.readinto.side_effect = [1, 0]
        with self.assertRaises(EOFError):
            wall._read_frame(stream)

    def test_pause_and_one_pending_frame(self):
        decoder = Decoder()
        instance = self.start(decoder)
        self.assertIsNone(instance.poll(True, False))
        self.assertFalse(decoder.reading.wait(.03))
        instance.poll(True, True)
        until(lambda: instance._frame is not None)
        time.sleep(.12)
        self.assertEqual(decoder.count, 1)
        self.assertIsNone(instance.poll(False, True))
        self.assertIsNone(instance.poll(True, False))
        frame = until(lambda: instance.poll(True, True))
        self.assertEqual(frame[0, 0, 0], 1)
        until(lambda: decoder.count == 2)
        instance.close()
        self.assertTrue(decoder.reaped.wait(1))

    def test_slow_decoder_does_not_block_poll_or_source_change(self):
        old, new = Decoder(blocked=True), Decoder(color=8)
        instance = self.start(old, new)
        instance.poll(True, True)
        self.assertTrue(old.reading.wait(1))
        self.assertIsNone(instance.poll(True, True))
        instance.set_source(str(wall.INBOX / "clip.mp4"))
        self.assertTrue(old.reaped.wait(1))
        frame = until(lambda: instance.poll(True, True))
        self.assertEqual(frame[0, 0, 0], 8)
        self.assertFalse(instance.error)

    def test_failure_is_reported_and_same_source_can_retry(self):
        instance = self.start(EOFError(), Decoder())
        instance.poll(True, True)
        until(lambda: instance.error)
        instance.set_source("anime")
        self.assertFalse(instance.error)
        self.assertEqual(until(lambda: instance.poll(True, True)).shape, wall.SHAPE)

    def fake_channel(self):
        # Run the same packet and ownership checks on Windows without AF_UNIX.
        sock = SimpleNamespace(SOL_SOCKET=1, SCM_RIGHTS=2, MSG_DONTWAIT=64)
        self.enterContext(patch.object(wall, "socket", sock))
        return SimpleNamespace(sendmsg=Mock(return_value=48))

    def test_attach_reuses_pending_frame_and_only_delivery_sends(self):
        channel = self.fake_channel()
        file = self.enterContext(tempfile.TemporaryFile())
        workers = []

        def prepare(frame):
            workers.append(threading.current_thread())
            return os.dup(file.fileno())

        self.enterContext(patch.object(wall, "_seal_frame", side_effect=prepare))
        decoder = Decoder()
        instance = self.start(decoder)
        instance.poll(True, True)
        until(lambda: instance._frame is not None)
        self.assertFalse(workers)
        instance.set_compositor(channel)
        until(lambda: instance._frame and instance._frame[1] is not None)
        self.assertIsNone(instance.poll(False, True))
        self.assertIsNone(instance.poll(True, False))
        channel.sendmsg.assert_not_called()
        self.assertEqual(decoder.count, 1)
        self.assertEqual(workers, [instance._worker])
        fd = instance._frame[1]
        self.assertEqual(until(lambda: instance.poll(True, True))[0, 0, 0], 1)
        packet = struct.pack("=12i", 18, *([0] * 11))
        channel.sendmsg.assert_called_once_with([packet], [(1, 2, struct.pack("=i", fd))], 64)
        instance.set_compositor(channel)
        instance.poll(False, True)
        self.assertEqual(channel.sendmsg.call_count, 1)
        instance.set_compositor(None)
        channel.sendmsg.assert_called_with([packet], [], 64)
        instance.close()
        instance._worker.join(1)
        self.assertFalse(instance._worker.is_alive())
        self.assertEqual(channel.sendmsg.call_count, 2)
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_slow_seal_does_not_block_poll_or_send_old_source(self):
        channel = self.fake_channel()
        file = self.enterContext(tempfile.TemporaryFile())
        reading, release = threading.Event(), threading.Event()
        prepared = []

        def prepare(frame):
            if not prepared:
                reading.set()
                release.wait(2)
            prepared.append(frame[0, 0, 0])
            return os.dup(file.fileno())

        self.enterContext(patch.object(wall, "_seal_frame", side_effect=prepare))
        instance = self.start(Decoder(), Decoder(color=9))
        self.addCleanup(release.set)
        instance.set_compositor(channel)
        instance.poll(True, True)
        self.assertTrue(reading.wait(1))
        self.assertIsNone(instance.poll(True, True))
        instance.set_source(str(wall.INBOX / "second.mp4"))
        self.assertFalse(prepared)
        release.set()
        self.assertEqual(until(lambda: instance.poll(True, True))[0, 0, 0], 9)
        self.assertEqual(prepared[:2], [1, 9])
        self.assertEqual(channel.sendmsg.call_count, 1)
        instance.close()
        self.assertEqual(channel.sendmsg.call_count, 2)
        self.assertEqual(channel.sendmsg.call_args.args[1], [])

    def test_backpressure_does_not_stall_or_clear_the_last_good_image(self):
        channel = self.fake_channel()
        channel.sendmsg.side_effect = [48, BlockingIOError(), 48]
        file = self.enterContext(tempfile.TemporaryFile())
        self.enterContext(patch.object(wall, "_seal_frame", side_effect=lambda _: os.dup(file.fileno())))
        instance = self.start(Decoder())
        instance.set_compositor(channel)
        for _ in range(2):
            self.assertEqual(until(lambda: instance.poll(True, True)).shape, wall.SHAPE)
        self.assertFalse(instance.error)
        self.assertEqual(channel.sendmsg.call_count, 2)
        instance.close()
        self.assertEqual(channel.sendmsg.call_args.args[1], [])

    @unittest.skipUnless(hasattr(os, "memfd_create") and hasattr(socket, "SOCK_SEQPACKET"),
                         "requires Linux memfd and Unix packet sockets")
    def test_sealed_rgb_frame_via_local_packet_socket(self):
        import fcntl
        tx, rx = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(tx.close)
        self.addCleanup(rx.close)
        tx.setblocking(False)
        rx.settimeout(1)
        instance = self.start(Decoder(color=23))
        instance.set_compositor(tx)
        frame = until(lambda: instance.poll(True, True))
        packet, rights, _, _ = rx.recvmsg(48, socket.CMSG_SPACE(4))
        level, key, raw = rights[0]
        fd, = struct.unpack("=i", raw)
        try:
            self.assertEqual(packet, struct.pack("=12i", 18, *([0] * 11)))
            self.assertEqual((level, key), (socket.SOL_SOCKET, socket.SCM_RIGHTS))
            self.assertEqual(os.fstat(fd).st_size, frame.nbytes)
            self.assertEqual(os.pread(fd, 1, 0), bytes([frame[0, 0, 0]]))
            required = fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_WRITE | fcntl.F_SEAL_SEAL
            self.assertEqual(fcntl.fcntl(fd, fcntl.F_GET_SEALS) & required, required)
        finally:
            os.close(fd)
        instance.close()
        self.assertEqual(rx.recvmsg(48, socket.CMSG_SPACE(4))[:2], (packet, []))


if __name__ == "__main__":
    unittest.main()
