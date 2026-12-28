"""Offline preview tests. Never invokes setpriv, ffmpeg or the actual Inbox."""
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

if __package__:
    from . import quicklook as q
else:
    import quicklook as q


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.inbox = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "Inbox"
        self.enterContext(patch.dict(sys.modules, native_session=SimpleNamespace(INBOX=self.inbox)))
        self.run = self.enterContext(patch.object(q.subprocess, "run"))

    def test_rejects_other_paths_hidden_files_and_mismatched_types(self):
        for path in ("https://example.invalid/a.png", self.inbox.parent / "a.png",
                     self.inbox / "sub" / "a.png", self.inbox / ".." / "a.png",
                     self.inbox / ".a.png", self.inbox / "bad.txt", self.inbox / "a.svg"):
            self.assertIsNone(q.preview("photos", path)[1])
        q.preview("browser", self.inbox / "a.png")
        self.run.assert_not_called()

    def test_only_fixed_worker_receives_filename_on_stdin(self):
        self.run.return_value = SimpleNamespace(returncode=0, stdout=bytes(q.SIZE))
        text, rgba = q.preview("photos", self.inbox / "图 1.JPG")
        self.assertEqual(text, "")
        self.assertEqual(rgba.shape, (800, 1280, 4))
        self.assertTrue(rgba.c_contiguous)
        args, kw = self.run.call_args
        self.assertEqual(args[0][:5], ["/usr/bin/setpriv", "--reuid=mac", "--regid=mac",
                                      "--clear-groups", "--no-new-privs"])
        self.assertNotIn("图 1.JPG", str(args))
        self.assertEqual(kw["input"].decode(), "图 1.JPG")
        self.assertEqual(args[0][-2:], ["--worker", "photos"])

    def test_timeout_bad_output_and_text(self):
        self.run.return_value = SimpleNamespace(returncode=0, stdout=b"short")
        self.assertIsNone(q.preview("photos", self.inbox / "a.jpg")[1])
        self.assertEqual(q.preview("editor", self.inbox / "a.txt"), ("short", None))
        self.run.side_effect = subprocess.TimeoutExpired("worker", 7)
        self.assertIn("超时", q.preview("editor", self.inbox / "a.txt")[0])

    def test_text_is_bounded_and_utf8_only(self):
        self.assertEqual(q._text("中文".encode("utf-8-sig")).decode(), "中文")
        self.assertIn("仅显示", q._text(b"line\n" * 125).decode())
        self.assertIn("仅显示", q._text(("图" * 20000).encode()).decode())
        for data in (b"\xff", b"x\0"):
            with self.assertRaises(ValueError):
                q._text(data)

    def test_decoder_accepts_only_matching_signature_and_pipe_input(self):
        with self.assertRaises(ValueError):
            q._image("test.png", b"\xff\xd8\xff")
        self.run.assert_not_called()
        self.run.return_value.stdout = bytes(q.SIZE)
        q._image("test.png", b"\x89PNG\r\n\x1a\n")
        cmd = self.run.call_args.args[0]
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "png")
        self.assertEqual(cmd[cmd.index("-protocol_whitelist") + 1], "pipe")
        self.assertEqual(cmd[cmd.index("-i") + 1], "pipe:0")
        self.assertEqual(cmd[-1], "pipe:1")

    def test_worker_rejects_privileged_identity_before_file_open(self):
        pwd = SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=1001, pw_gid=1001))
        with patch.dict(sys.modules, pwd=pwd, resource=Mock()), \
                patch.object(q.os, "getresuid", create=True, return_value=(0, 0, 0)), \
                patch.object(q, "_read") as read:
            with self.assertRaises(PermissionError):
                q._worker("editor")
            read.assert_not_called()

    def test_pinned_directory_and_file_metadata(self):
        for key in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK", "O_NOCTTY"):
            self.enterContext(patch.object(q.os, key, 32, create=True))
        op = self.enterContext(patch.object(q.os, "open", return_value=3))
        self.enterContext(patch.object(q.os, "close"))
        file = self.enterContext(patch.object(q.os, "fdopen")).return_value.__enter__.return_value
        fstat = self.enterContext(patch.object(q.os, "fstat"))
        directory = SimpleNamespace(st_uid=1001, st_mode=stat.S_IFDIR | 0o755)
        valid = dict(st_uid=1001, st_mode=stat.S_IFREG | 0o600, st_nlink=1, st_size=4, st_ctime_ns=1)
        for bad in (dict(st_uid=0), dict(st_nlink=2), dict(st_mode=stat.S_IFIFO),
                    dict(st_mode=stat.S_IFREG | 0o666), dict(st_size=q.IMAGE_LIMIT + 1)):
            fstat.side_effect = [directory, SimpleNamespace(**{**valid, **bad})]
            with self.assertRaises(PermissionError):
                q._read(Path("/Inbox"), "a.jpg", 1001, "photos")
        file.read.assert_not_called()
        self.assertEqual(op.call_args.kwargs["dir_fd"], 3)
        self.assertTrue(op.call_args.args[1] & q.os.O_NOFOLLOW)


if __name__ == "__main__":
    unittest.main()
