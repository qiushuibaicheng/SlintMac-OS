from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import check_device as check


class DeviceProfileTests(unittest.TestCase):
    def test_only_exact_framebuffer_matches(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.assertFalse(check.reference_display(root))
        (root / "virtual_size").write_bytes(b"2048,1536\n")
        (root / "bits_per_pixel").write_bytes(b"32\n")
        self.assertTrue(check.reference_display(root))
        (root / "bits_per_pixel").write_bytes(b"16\n")
        self.assertFalse(check.reference_display(root))

    def test_metadata_without_opening_binary(self):
        path = Mock()
        info = SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_size=1, st_uid=0)
        path.lstat.return_value = info
        self.assertTrue(check.packaged(path))
        self.assertFalse(check.packaged(path, executable=True))
        info.st_mode = stat.S_IFREG | 0o755
        self.assertTrue(check.packaged(path, executable=True))
        for mode, uid in ((stat.S_IFREG | 0o755, 1000), (stat.S_IFREG | 0o775, 0),
                          (stat.S_IFLNK | 0o755, 0)):
            info.st_mode, info.st_uid = mode, uid
            self.assertFalse(check.packaged(path))
        path.open.assert_not_called()

    def test_missing_and_mismatched_packages(self):
        with patch.object(check.metadata, "version", side_effect=["0.0", check.metadata.PackageNotFoundError()]):
            problems = list(check.dependencies())
        self.assertIn("slint==", problems[0])
        self.assertIn("缺失", problems[1])

    def test_linkpad_checks_only_metadata_and_never_reads_identity(self):
        seen = []
        def packaged(path, *, executable=False):
            seen.append(path.as_posix())
            self.assertEqual(executable, path.name == "rklink")
            return path.name not in ("peer.json", "libgstwebrtc.so")
        with patch.object(check, "packaged", side_effect=packaged), \
                patch.object(Path, "read_bytes", side_effect=AssertionError("unexpected file read")):
            self.assertEqual(list(check.linkpad_files()), ["webrtc", "peer.json"])
        self.assertFalse(any("identity" in name or "var/lib/" in name for name in seen))
