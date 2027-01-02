"""A release must be testable without local files or privileged access."""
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
                     "lyric-mv-tools/node_modules/test.js", "push_linkpad_to_box.ps1",
                     ".env", "settings.key", "rk-lib/libavutil.so.60", "docs/screen.png",
                     "pair_linkpad.py", "rklink", "linkpad-runtime/python/PIL/__init__.py",
                     "upper.bar", "linkpad-runtime/layouts/lower.bar",
                     "peer.json", "box-discovery.json", "identity.json", "plugins.bin",
                     "assets/unknown.png", "assets/keyboard.png", "assets/current_user.png"):
            with self.subTest(name=name):
                self.assertFalse(check.allowed(name))

    def tree(self, text):
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / check.MANIFEST).write_text(text, encoding="utf8")
        return root

    def test_missing_tests_are_reported(self):
        root = self.tree("PUBLIC_FILES.txt\n")
        (root / "test_extra.py").touch()
        with self.assertRaisesRegex(ValueError, "test_extra.py"):
            check.verify(root)

    def test_private_pairing_helper_never_required_or_accepted(self):
        root = self.tree("PUBLIC_FILES.txt\n")
        (root / "pair_linkpad.py").touch()
        with self.assertRaisesRegex(ValueError, "Review missing") as result:
            check.verify(root)
        self.assertNotIn("pair_linkpad.py", str(result.exception))
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            check.regular(root, "pair_linkpad.py")

    def test_missing_ui_asset_is_reported(self):
        root = self.tree("app.slint\n")
        (root / "app.slint").write_text('@image-url("assets/icon.png")', encoding="utf8")
        with self.assertRaisesRegex(ValueError, "assets/icon.png"):
            check.verify(root)

    def test_missing_private_build_header_is_reported(self):
        root = self.tree("rklink.c\n")
        (root / "rklink.c").write_text('#include "rklink_mpp.h"\n', encoding="utf8")
        with self.assertRaisesRegex(ValueError, "rklink_mpp.h"):
            check.verify(root)

    def test_pairing_data_is_rejected_without_printing_it(self):
        for text in ('"pin":"' + "a" * 64 + '"', "-----BEGIN " + "PRIVATE KEY-----",
                     "#v1." + "X" * 43 + "." + "a" * 64,
                     "10.2.3.45", "172.18.12.4", "192.168.99.1"):
            with self.assertRaisesRegex(ValueError, "linkpad_client.py") as result:
                check.review_text("linkpad_client.py", text)
            self.assertNotIn(text, str(result.exception))
        check.review_text("linkpad_client.py", "10.0.0.0/8 172.16.0.0/12 192.168.0.0/16")

    def test_carriage_returns_rejected(self):
        root = self.tree("build.sh\n")
        (root / "build.sh").write_bytes(b"echo hello\r\n")
        with self.assertRaisesRegex(ValueError, "require LF"):
            check.verify(root)

    def test_symlink_rejected(self):
        root = self.tree("test.py\n")
        with patch.object(Path, "is_symlink", return_value=True):
            with self.assertRaisesRegex(ValueError, "Link"):
                check.regular(root, "test.py")

    def test_unlisted_tracked_file_is_rejected(self):
        with patch("source_check.subprocess.check_output",
                   side_effect=[b"\n", b"100644 hash 0\tstate.json\0"]):
            with self.assertRaisesRegex(ValueError, "state.json"):
                check.check_index(Path("."), [])
