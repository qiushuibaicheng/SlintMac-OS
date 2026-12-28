"""Exercise boot recovery against a fake proc/sys tree, without device access."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
import uuid

import display_guard as g


LOG = """[    4.750155] EDID block 0 is all zeroes
[    5.009117] dwhdmi-rockchip ff8d0000.hdmi: failed to get edid
[    5.283350] rockchip-vop2 ff840000.vop: [drm:vop2_crtc_atomic_enable] Update mode to 1280x720p60, type: 11"""
HDMI = "sys/class/drm/card0-HDMI-A-1/"
FB = "sys/class/graphics/fb0/"
SUMMARY = "sys/kernel/debug/dri/0/summary"


def panel(product=1):
    data = bytearray(256)
    data[:8] = bytes.fromhex("00ffffffffffff00")
    data[8:12] = bytes([0x63, 0x18, product, 9])
    data[18:20] = bytes([1, 3])
    data[54:72] = bytes.fromhex("1c5700e08000646030203400c5930000001a")
    data[126] = 1
    data[127] = -sum(data[:127]) % 256
    data[128:131] = bytes([2, 3, 4])
    data[255] = -sum(data[128:255]) % 256
    return bytes(data)


class GuardTests(unittest.TestCase):
    def write(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value if isinstance(value, bytes) else (value + "\n").encode())

    def new_boot(self, native=False):
        self.checked.unlink(missing_ok=True)
        self.write("proc/sys/kernel/random/boot_id", str(uuid.uuid4()))
        self.write("proc/uptime", "21.10 52.04")
        mode = "2048x1536" if native else "1280x720"
        self.write(FB + "virtual_size", mode.replace("x", ","))
        self.write(FB + "stride", "8192" if native else "5120")
        self.write(HDMI + "modes", mode + "\n800x600")
        self.write(SUMMARY, "Video Port0: ACTIVE\n    Display mode: " + mode + "p60")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.checked = self.root / "run/slint-display-guard.checked"
        self.retry = self.root / "var/lib/slint-display-guard/retry"
        self.checked.parent.mkdir()
        self.retry.parent.mkdir(parents=True)
        self.write("proc/device-tree/compatible", b"rockchip,cd1000\0rockchip,rk3528\0")
        self.write("sys/class/input/input3/name", "UsbHID SingWon-CTP-V1.18B")
        self.write(HDMI + "status", "connected")
        self.write(HDMI + "enabled", "enabled")
        self.write(HDMI + "edid", panel())
        self.write(FB + "name", "rockchipdrmfb")
        self.write(FB + "bits_per_pixel", "32")
        self.expected = hashlib.sha256(panel()).hexdigest()
        self.restart = Mock(return_value=True)
        self.new_boot()

    def check(self, *, boot=True, pause=lambda seconds: None, log=LOG, idle=True):
        return g.evaluate(self.root, self.expected, boot=boot, pause=pause,
                          kernel_log=lambda: log, idle=lambda: idle, restart=self.restart)

    def test_native_fast_path(self):
        self.new_boot(native=True)
        self.assertEqual(self.check(pause=Mock(side_effect=AssertionError)), "native")
        self.assertFalse(self.retry.exists())
        self.restart.assert_not_called()

    def test_read_only_probe_cannot_consume_retry(self):
        self.check(boot=False)
        self.assertFalse(self.checked.exists())
        self.assertFalse(self.retry.exists())
        self.restart.assert_not_called()
        self.assertEqual(self.check(), "requested")
        self.assertTrue(self.retry.exists())
        self.check()
        self.restart.assert_called_once()

    def test_repeated_bad_boot_and_rearm_only_on_matching_native_screen(self):
        self.assertEqual(self.check(), "requested")
        self.new_boot()
        self.check()
        self.new_boot(native=True)
        self.write(HDMI + "edid", panel(2))
        self.check()
        self.assertTrue(self.retry.exists())
        self.restart.assert_called_once()
        self.new_boot(native=True)
        self.write(HDMI + "edid", panel())
        self.assertEqual(self.check(), "recovered")
        self.assertFalse(self.retry.exists())
        self.new_boot()
        self.assertEqual(self.check(), "requested")
        self.assertEqual(self.restart.call_count, 2)

    def test_command_failure_does_not_loop(self):
        self.restart.return_value = False
        self.check()
        self.check()
        self.new_boot()
        self.check()
        self.restart.assert_called_once()

    def test_wrong_or_unstable_panel(self):
        self.write(HDMI + "edid", panel(2))
        self.check()
        self.new_boot()
        self.write(HDMI + "edid", panel())
        self.check(pause=lambda seconds: self.write(HDMI + "edid", panel(2)))
        self.restart.assert_not_called()

    def test_no_startup_fault_or_busy_or_too_late(self):
        self.check(log="[ 5.79] dwhdmi-rockchip ff8d0000.hdmi: ddc read failed")
        self.new_boot()
        self.check(idle=False)
        self.new_boot()
        self.write("proc/uptime", "600.0 1120.0")
        self.check()
        self.restart.assert_not_called()

    def test_disconnected_or_inconsistent_output(self):
        self.write(HDMI + "status", "disconnected")
        self.check()
        self.new_boot()
        self.write(HDMI + "status", "connected")
        self.write(SUMMARY, "Display mode: 2048x1536p60")
        self.check()
        self.restart.assert_not_called()

    def test_empty_edid_can_be_probed_before_desktop(self):
        self.write(HDMI + "edid", b"")
        probe = Mock(side_effect=lambda: self.write(HDMI + "edid", panel()))
        options = dict(pause=lambda _: None, kernel_log=lambda: LOG, idle=lambda: True,
                       restart=self.restart, probe=probe)
        g.evaluate(self.root, self.expected, **options)
        probe.assert_not_called()
        self.assertEqual(g.evaluate(self.root, self.expected, boot=True, **options), "requested")
        probe.assert_called_once()
        self.restart.assert_called_once()

    def test_no_restart_if_retry_cannot_be_saved(self):
        self.retry.parent.rmdir()
        self.check()
        self.restart.assert_not_called()

    def test_native_modes_and_missing_touch_are_left_alone(self):
        self.write(HDMI + "modes", "2048x1536\n1280x720")
        self.check()
        self.new_boot()
        (self.root / "sys/class/input/input3/name").unlink()
        self.check()
        self.restart.assert_not_called()

    def test_late_ddc_failure_is_not_the_initial_mode(self):
        self.check(log=LOG.replace("1280x720p60", "2048x1536p60") + "\n" + LOG)
        self.restart.assert_not_called()


if __name__ == "__main__":
    unittest.main()
