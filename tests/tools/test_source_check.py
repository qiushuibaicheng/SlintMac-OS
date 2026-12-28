"""A release must be testable without local files or privileged access."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import source_check as check


class SourceTests(unittest.TestCase):
    def test_non_source_paths(self):
        for name in ("/app.slint", "../app.slint", "assets/../a.py", "state.json",
                     "assets/coast.png", "assets/anna.jpg", "assets/anna30.mp4",
                     "docs/before-coast.zip", "lyric-pet.zst", "public_domain.json",
                     "lyric-mv-tools/node_modules/test.js", "push_to_device.ps1",
                     ".env", "settings.key", "rk-lib/libavutil.so.60", "docs/screen.png",
                     "session.json", "identity.json", "plugins.bin", "local/private.py",
                     "ui/assets/coast.png", "ui/assets/unknown.png", "ui/assets/anna.jpg",
                     "src/desktop/../desktop/main.py", "src/misc/private.py", "src/music/state.json",
                     "tests/desktop/not_a_test.py", "benchmarks/private.py", "ui/assets/../main.py",
                     "tools/lyric-mv/node_modules/test.js", "src/input/Test.py", "assets/unknown.png", "assets/keyboard.png", "assets/current_user.png"):
            with self.subTest(name=name):
                self.assertFalse(check.allowed(name))

    def tree(self, text):
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / check.MANIFEST).write_text(text, encoding="utf8")
        return root

    def test_missing_tests_are_reported(self):
        root = self.tree("PUBLIC_FILES.txt\n")
        (root / "tests/desktop").mkdir(parents=True)
        (root / "tests/desktop/test_extra.py").touch()
        with self.assertRaisesRegex(ValueError, "test_extra.py"):
            check.verify(root)

    def test_missing_ui_asset_is_reported(self):
        root = self.tree("ui/app.slint\n")
        (root / "ui").mkdir(parents=True)
        (root / "ui/app.slint").write_text('@image-url("assets/icon.png")', encoding="utf8")
        with self.assertRaisesRegex(ValueError, "assets/icon.png"):
            check.verify(root)

    def test_missing_private_build_header_is_reported(self):
        root = self.tree("native/player.c\n")
        (root / "native").mkdir(parents=True)
        (root / "native/player.c").write_text('#include "player_abi.h"\n', encoding="utf8")
        with self.assertRaisesRegex(ValueError, "player_abi.h"):
            check.verify(root)

    def test_sensitive_data_is_rejected_without_printing_it(self):
        for text in ('"pin":"' + "a" * 64 + '"', "-----BEGIN " + "PRIVATE KEY-----",
                     "#v1." + "X" * 43 + "." + "a" * 64,
                     "10.2.3.45", "172.18.12.4", "192.168.99.1"):
            with self.assertRaisesRegex(ValueError, "network.py") as result:
                check.review_text("network.py", text)
            self.assertNotIn(text, str(result.exception))
        check.review_text("network.py", "10.0.0.0/8 172.16.0.0/12 192.168.0.0/16")

    def test_carriage_returns_rejected(self):
        root = self.tree("scripts/build_example.sh\n")
        (root / "scripts").mkdir(parents=True)
        (root / "scripts/build_example.sh").write_bytes(b"echo hello\r\n")
        with self.assertRaisesRegex(ValueError, "require LF"):
            check.verify(root)

    def test_symlink_rejected(self):
        root = self.tree("tests/desktop/test_link.py\n")
        (root / "tests/desktop").mkdir(parents=True)
        with patch.object(Path, "is_symlink", return_value=True):
            with self.assertRaisesRegex(ValueError, "Link"):
                check.regular(root, "tests/desktop/test_link.py")

    def test_unlisted_tracked_file_is_rejected(self):
        with patch("source_check.subprocess.check_output",
                   side_effect=[b"\n", b"100644 hash 0\tstate.json\0"]):
            with self.assertRaisesRegex(ValueError, "state.json"):
                check.check_index(Path("."), [])

    def test_device_layout(self):
        sources = ["ui/app.slint", "ui/assets/dock.rgba", "ui/assets/lyric-scenes.zst",
                   "src/desktop/main.py", "src/music/sources/lx_api.js", "tools/check_device.py",
                   "requirements.txt", "native/rkcomp.c", "benchmarks/bench_mv.c",
                   "tests/desktop/test_workspace.py", "source_check.py", "board/cd1000/README.md",
                   "tools/artwork/pack_dock.ps1", "scripts/build_release.sh", *check.CONFIG]
        runtime = check.layout(sources)
        self.assertEqual(set(runtime), {"app.slint", "assets/dock.rgba", "lyric-scenes.zst",
                         "main.py", "lx_api.js", "check_device.py", "requirements.txt",
                         "rkplay_session.sh", "native_xsession.sh", "native-xorg.conf",
                         "phone-kb.service", "start.html"})
        extra = set(check.layout(sources, dev=True)) - set(runtime)
        self.assertEqual(extra, {"rkcomp.c", "bench_mv.c", "test_workspace.py",
                                 "source_check.py", "board/cd1000/README.md"})

    def test_reject_ambiguous_runtime_modules(self):
        with self.assertRaisesRegex(ValueError, "Duplicate runtime path"):
            check.layout(["src/desktop/worker.py", "src/input/worker.py"])
        with self.assertRaisesRegex(ValueError, "Duplicate runtime path"):
            check.layout(["src/system/source_check.py", "source_check.py"], dev=True)

    def test_stage_only_selected_files_and_never_overwrite(self):
        root = self.tree("")
        (root / "config").mkdir()
        script = "config/native_xsession.sh"
        (root / script).write_bytes(b"#!/bin/sh\n")
        (root / "config/other.txt").touch()
        dest = root / "build/runtime"
        self.assertEqual(check.stage(root, [script], dest), 1)
        self.assertEqual([p.name for p in dest.iterdir()], ["native_xsession.sh"])
        output = dest / "native_xsession.sh"
        if os.name == "posix":
            self.assertEqual(output.stat().st_mode & 0o777, 0o755)
        output.write_bytes(b"new")
        with self.assertRaises(FileExistsError):
            check.stage(root, [script], dest)
        self.assertEqual(output.read_bytes(), b"new")
