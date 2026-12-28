"""Exercise session-only ALSA routing without Bluetooth, X11 or player processes."""
import importlib.util
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


spec = importlib.util.spec_from_file_location("native_session", Path(__file__).with_name("native_session.py"))
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)


class NativeAudioTest(unittest.TestCase):
    def setUp(self):
        self.runtime = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = self.runtime / "asound.conf"
        self.route = Mock(return_value="")
        self.enterContext(patch.dict(sys.modules, bt_audio=SimpleNamespace(alsa_config=self.route)))
        self.owner = self.enterContext(patch.object(native.os, "chown", create=True))
        self.enterContext(patch.object(native, "_program", side_effect=lambda app: app))
        self.enterContext(patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.runtime)}, clear=True))

    def test_hdmi_keeps_defaults(self):
        native._prepare_audio(self.runtime, 1000, 1000)
        self.assertFalse(self.config.exists())
        self.owner.assert_not_called()
        self.assertEqual(native.app_command("video"), ["video"])
        self.assertNotIn("--alsa-output-device=default", native.app_command("browser"))

    def test_only_the_unprivileged_session_gets_the_config(self):
        self.route.return_value = '</usr/share/alsa/alsa.conf>\npcm.!default "test"\n'
        native._prepare_audio(self.runtime, 1000, 1001)
        self.owner.assert_called_once_with(self.config, 1000, 1001)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)
        self.assertEqual(self.config.read_text(encoding="utf-8"), self.route.return_value)
        self.assertNotIn("ALSA_CONFIG_PATH", os.environ)
        with self.assertRaises(FileExistsError):
            native._prepare_audio(self.runtime, 1000, 1001)

    def test_players_use_default_pcm_only_for_the_specific_session(self):
        os.environ["ALSA_CONFIG_PATH"] = "/some/other/config"
        self.assertEqual(native.app_command("video"), ["video"])
        os.environ["ALSA_CONFIG_PATH"] = str(self.config)
        self.assertEqual(native.app_command("video"), ["video", "--mpv-ao=alsa"])
        self.assertIn("--alsa-output-device=default", native.app_command("browser"))
        self.assertEqual(native.app_command("music"), ["music"])
        self.assertEqual(native.app_command("editor"), ["editor"])


if __name__ == "__main__":
    unittest.main()
