"""Offline BlueZ / BlueALSA regressions. No system bus, audio devices or real preferences."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import bt_audio as bt


ADAPTER = "/org/bluez/hci0"
HEADSET = "AA:BB:CC:DD:EE:01"
KEYBOARD = "AA:BB:CC:DD:EE:02"
OTHER = "AA:BB:CC:DD:EE:03"
PCM = f"bluealsa:DEV={HEADSET},PROFILE=a2dp"


def path(mac):
    return ADAPTER + "/dev_" + mac.replace(":", "_")


def objects(*devices, powered=True):
    result = {ADAPTER: {bt.ADAPTER: {"Powered": powered}}}
    for mac, fields in devices:
        result[path(mac)] = {bt.DEVICE: {"Address": mac, **fields}}
    return result


def stream(mac=HEADSET, transport="A2DP-source", mode="sink"):
    return {"/pcm": {"org.bluealsa.PCM1": {
        "Device": path(mac), "Transport": transport, "Mode": mode, "Running": False,
    }}}


def headset(*, paired=True, connected=True, ready=False, powered=True, choice=HEADSET):
    data = {"Name": "耳机", "Paired": paired, "Connected": connected, "UUIDs": [bt.AUDIO_SINK]}
    return bt.parse_state(objects((HEADSET, data), powered=powered), stream() if ready else {}, choice)


class TelevisionOutput(unittest.TestCase):
    def setUp(self):
        self.edid = self.enterContext(patch.object(bt, "HDMI_EDID"))
        self.block = bytearray(128)
        self.block[:10] = b"\x00\xff\xff\xff\xff\xff\xff\x00\x50\x6c"
        self.block[90:108] = b"\x00\x00\x00\xfc\x00TCL MT55\n    "
        self.block[127] = -sum(self.block) % 256
        self.edid.read_bytes.return_value = bytes(self.block)

    def test_hdmi_pcm_only_for_the_expected_sink(self):
        self.assertEqual(bt.mpv_audio_format({"env": {}}), (
            "--audio-format=s16", "--audio-channels=stereo", "--audio-samplerate=48000"))
        for change in (8, 96, 105):
            other = self.block.copy()
            other[change] ^= 1
            other[127] = -sum(other[:127]) % 256
            self.edid.read_bytes.return_value = bytes(other)
            self.assertEqual(bt.mpv_audio_format({"env": {}}), ())
        for data in (b"", bytes(self.block[:108]), bytes(self.block[:127]) + b"\0"):
            self.edid.read_bytes.return_value = data
            self.assertEqual(bt.mpv_audio_format({"env": {}}), ())
        self.edid.read_bytes.side_effect = OSError
        self.assertEqual(bt.mpv_audio_format({"env": {}}), ())

    def test_headset_and_protected_silence_skip_tv_probe(self):
        self.assertEqual(bt.mpv_audio_format({"env": {"ALSA_CONFIG_PATH": "private"}}), ())
        with patch.dict(bt.os.environ, {"ALSA_CONFIG_PATH": "inherited"}):
            self.assertEqual(bt.mpv_audio_format({}), ())
        self.edid.read_bytes.assert_not_called()


class StateTests(unittest.TestCase):
    def test_quick_outputs_filter_hid_and_unpaired_devices(self):
        state = bt.parse_state(objects(
            (HEADSET, {"Name": "耳机", "Paired": True, "UUIDs": [bt.AUDIO_SINK]}),
            (OTHER, {"Name": "耳机", "Connected": True}),
            (KEYBOARD, {"Name": "键鼠", "Paired": True, "Connected": True})),
            stream(OTHER), OTHER)
        view = state.view()
        rows = bt.quick_outputs(view[3] + [dict(audio=True, paired=False, ready=False)])
        self.assertEqual([r["mac"] for r in rows], [OTHER, HEADSET])
        self.assertEqual(bt.output_key(view), OTHER)
        self.assertEqual(bt.output_key(headset(ready=True).view()), HEADSET)
        self.assertEqual(bt.output_key(headset(ready=False).view()), "null")

    def test_output_probe_respects_muting_and_does_not_fall_back_to_speakers(self):
        import contextlib
        import launcher
        with patch.object(launcher, "video_audio") as route, patch.object(bt.subprocess, "run") as run:
            self.assertIn("静音", bt.test_output(0))
            route.assert_not_called()
            route.return_value = contextlib.nullcontext({"env": {"ALSA_CONFIG_PATH": "fake"}})
            with patch.object(Path, "read_text", return_value=bt.alsa_config("null")):
                self.assertIn("未就绪", bt.test_output(40))
            run.assert_not_called()
            route.return_value = contextlib.nullcontext({"env": {}})
            run.return_value.returncode = 1
            self.assertIn("占用", bt.test_output(40))
            self.assertEqual(run.call_count, 1)
            self.assertIn("-N", run.call_args.args[0])
            self.assertEqual(len(run.call_args.kwargs["input"]), 8640 * 4)

    def test_only_playback_pcm_is_ready_even_before_a_player_opens_it(self):
        devices = objects((HEADSET, {"Alias": "  我的\n耳机  ", "Connected": True}))
        for transport, mode in (("A2DP-sink", "source"), ("A2DP-source", "source"),
                                ("A2DP-sink", "sink"), ("HFP-AG", "sink")):
            with self.subTest(transport=transport, mode=mode):
                state = bt.parse_state(devices, stream(HEADSET, transport, mode), "auto")
                self.assertFalse(state.find(HEADSET).ready)
                self.assertFalse(state.find(HEADSET).audio)
                self.assertEqual(state.target, "speaker")
        state = bt.parse_state(devices, stream(), "auto")
        self.assertEqual(state.pcm, PCM)
        power, speaker, output, rows = state.view()
        self.assertTrue(power)
        self.assertFalse(speaker)
        self.assertIn("我的 耳机", output)
        self.assertEqual(rows, [dict(name="我的 耳机", mac=HEADSET, paired=False,
                                     connected=True, audio=True, ready=True, selected=True)])

    def test_bonded_keyboard_precedes_nearby_audio_and_anonymous_noise_is_hidden(self):
        devices = objects((HEADSET, {"Name": "A", "UUIDs": [bt.AUDIO_SINK]}),
                          (KEYBOARD, {"Alias": "Z", "Bonded": True}),
                          (OTHER, {"Alias": OTHER.replace(":", "-")}))
        state = bt.parse_state(devices, {}, "auto")
        self.assertEqual([d.mac for d in state.devices], [KEYBOARD, HEADSET])
        self.assertTrue(state.find(KEYBOARD).paired)
        self.assertFalse(state.find(KEYBOARD).audio)
        self.assertTrue(state.find(HEADSET).audio)
        self.assertFalse(state.find(HEADSET).ready)

    def test_missing_selected_output_cannot_leak_to_hdmi_or_another_headset(self):
        for state in (headset(choice="auto"), headset(ready=True, powered=False),
                      headset(ready=True, connected=False), headset(ready=True, choice=OTHER),
                      bt.parse_state({}, {}, HEADSET)):
            with self.subTest(state=state):
                self.assertEqual(state.pcm, "null")
                self.assertFalse(state.view()[1])
                self.assertIn("暂停外放", state.view()[2])
                self.assertIn('slave.pcm "null"', bt.alsa_config(state.pcm))
        speaker = headset(ready=True, choice="speaker")
        self.assertIsNone(speaker.pcm)
        self.assertTrue(speaker.view()[1])
        self.assertFalse(speaker.view()[3][0]["selected"])
        self.assertEqual(bt.alsa_config(speaker.pcm), "")


class BusError(Exception):
    def get_dbus_name(self):
        return self.args[0]


class BluetoothTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(bt, "PREFERENCE", Path(folder) / "bt_output"))
        self.run = self.enterContext(patch.object(bt.subprocess, "run"))
        self.conn = bt.Bluetooth()
        dbus = SimpleNamespace(DBusException=BusError, Dictionary=lambda d, **kw: d, SystemBus=Mock())
        self.enterContext(patch.dict(sys.modules, dbus=dbus))
        self.conn.dbus = dbus
        self.enterContext(patch.object(bt, "Bluetooth", return_value=self.conn))
        self.conn._set = Mock()
        self.conn._interface = Mock()
        self.iface = self.conn._interface.return_value
        self.conn.state = Mock()
        self.now = 0
        self.enterContext(patch.object(bt, "time", SimpleNamespace(
            monotonic=lambda: self.now, sleep=self.advance)))
        self.stop = Mock()
        self.stop.is_set.return_value = False
        self.stop.wait.side_effect = self.advance

    def advance(self, seconds):
        self.now += seconds
        return self.stop.is_set()

    def test_preference_roundtrip_bad_input_and_failed_replace_preserve_selection(self):
        self.assertEqual(bt.preference(), "auto")
        bt.select_output(HEADSET)
        self.assertEqual(bt.preference(), HEADSET)
        with self.assertRaises(ValueError):
            bt.select_output("bogus")
        with patch.object(bt.os, "replace", side_effect=OSError), self.assertRaises(OSError):
            bt.select_output("speaker")
        self.assertEqual(bt.preference(), HEADSET)
        self.assertEqual(list(bt.PREFERENCE.parent.iterdir()), [bt.PREFERENCE])
        bt.select_output("speaker")
        self.assertEqual(bt.preference(), "speaker")
        self.assertIsNone(bt.playback_device())
        self.conn.state.assert_not_called()

    def test_corrupt_preference_and_bus_failure_do_not_enable_speaker(self):
        bt.PREFERENCE.write_bytes(b"\xff")
        self.assertEqual(bt.preference(), "unavailable")
        self.assertEqual(headset(ready=True, choice=bt.preference()).pcm, "null")
        bt.select_output(HEADSET)
        self.conn.state.side_effect = BusError("offline")
        self.assertEqual(bt.playback_device(recover=True), "null")
        self.conn.bus.close.assert_called_once()

    def test_properties_set_wraps_boolean_in_dbus_variant(self):
        # No introspection on the hot path. A bare boolean produces ssb,
        # which the actual org.freedesktop.DBus.Properties.Set rejects.
        self.conn.dbus.Boolean = Mock(return_value="variant")
        type(self.conn)._set(self.conn, ADAPTER, bt.ADAPTER, "Powered", True)
        self.conn.dbus.Boolean.assert_called_once_with(True, variant_level=1)
        self.iface.Set.assert_called_once_with(bt.ADAPTER, "Powered", "variant", timeout=3)

    def test_missing_bluealsa_keeps_audio_pending(self):
        bt.select_output(HEADSET)
        devices = objects((HEADSET, {"Connected": True, "UUIDs": [bt.AUDIO_SINK]}))
        self.conn._objects = Mock(side_effect=[devices, BusError("offline")])
        state = type(self.conn).state(self.conn)
        self.assertTrue(state.find(HEADSET).audio)
        self.assertFalse(state.find(HEADSET).ready)
        self.assertEqual(state.pcm, "null")

    def test_recovery_requires_a_paired_connected_audio_device_and_rechecks_pcm(self):
        bt.select_output(HEADSET)
        self.conn.ensure_audio = Mock(return_value=True)
        for state in (headset(paired=False), headset(connected=False)):
            self.conn.state.return_value = state
            self.assertEqual(bt.playback_device(recover=True), "null")
        self.conn.ensure_audio.assert_not_called()
        self.conn.state.side_effect = [headset(), headset(), headset(), headset(ready=True)]
        self.assertEqual(bt.playback_device(recover=True), "null")
        self.assertEqual(bt.playback_device(recover=True), PCM)

    def test_scan_emits_known_devices_before_discovery_then_only_changes(self):
        known = (KEYBOARD, {"Name": "键盘", "Paired": True})
        initial = bt.parse_state(objects(known), {}, "auto")
        updated = bt.parse_state(objects(known, (HEADSET, {"Name": "耳机"})), {}, "auto")
        self.conn.state.side_effect = [initial, initial, updated, updated]
        events = []
        self.iface.StartDiscovery.side_effect = lambda **kw: events.append("start")
        self.iface.StopDiscovery.side_effect = lambda **kw: events.append("stop")
        self.conn.scan(self.stop, events.append, duration=1)
        self.assertEqual(events, [initial, "start", updated, "stop"])

    def test_scan_releases_discovery_on_cancel_and_error(self):
        initial = headset()
        self.conn.state.return_value = initial
        self.stop.wait.side_effect = [True]
        emit = Mock()
        self.assertIn("停止", self.conn.scan(self.stop, emit))
        emit.assert_called_once_with(initial)
        self.iface.StopDiscovery.assert_called_once()
        self.iface.reset_mock()
        self.stop.wait.side_effect = [False]
        self.conn.state.side_effect = [initial, BusError("adapter lost")]
        with self.assertRaises(BusError):
            self.conn.scan(self.stop, emit)
        self.iface.StopDiscovery.assert_called_once()

    def test_no_discovery_when_powered_off_or_already_cancelled(self):
        self.conn.state.return_value = headset(powered=False)
        self.assertIn("开启蓝牙", self.conn.scan(self.stop, Mock()))
        self.conn.state.return_value = headset()
        self.stop.is_set.return_value = True
        self.assertIn("停止", self.conn.scan(self.stop, Mock()))
        self.conn._interface.assert_not_called()
        self.conn._set.assert_not_called()
        self.run.assert_not_called()

    def test_paired_device_skips_pair_and_waits_for_actual_playback_endpoint(self):
        self.conn.state.side_effect = [headset(connected=False), headset(), headset(ready=True)]
        self.assertIn("已切换", self.conn.connect(HEADSET))
        self.run.assert_not_called()
        self.iface.ConnectProfile.assert_called_once()
        self.assertEqual(self.iface.ConnectProfile.call_args.args, (bt.AUDIO_SINK,))
        self.assertEqual(bt.preference(), HEADSET)

    def test_switch_from_speaker_to_ready_endpoint_without_reconnecting(self):
        bt.select_output("speaker")
        self.conn.state.return_value = headset(ready=True, choice="speaker")
        self.assertIn("已切换", self.conn.connect(HEADSET))
        self.assertEqual(bt.preference(), HEADSET)
        self.run.assert_not_called()
        self.iface.Connect.assert_not_called()
        self.iface.ConnectProfile.assert_not_called()

    def test_disappeared_or_rejected_device_is_not_reported_connected(self):
        self.conn.state.return_value = bt.parse_state(objects(), {}, "auto")
        self.assertIn("离开", self.conn.connect(HEADSET))
        self.conn._set.assert_not_called()
        self.conn.state.return_value = headset(connected=False)
        self.conn._set.side_effect = BusError("org.bluez.Error.Rejected")
        with self.assertRaises(BusError):
            self.conn.connect(HEADSET)
        self.iface.ConnectProfile.assert_not_called()
        self.assertEqual(bt.preference(), "auto")

    def test_failed_profile_or_unconfirmed_success_stays_silent(self):
        self.conn.state.return_value = headset()
        for result in (None, BusError("org.bluez.Error.Failed"), BusError("org.bluez.Error.InProgress")):
            with self.subTest(result=result):
                bt.select_output("speaker")
                self.iface.ConnectProfile.side_effect = result
                self.assertIn("未就绪", self.conn.connect(HEADSET))
                self.assertEqual(bt.preference(), HEADSET)
                self.assertEqual(bt.playback_device(), "null")
        self.run.assert_not_called()

    def test_pair_command_success_without_bond_is_failure(self):
        self.conn.state.return_value = headset(paired=False, connected=False)
        self.run.return_value.returncode = 0
        self.assertIn("配对失败", self.conn.connect(HEADSET))
        self.run.assert_called_once()
        self.conn._set.assert_not_called()
        self.iface.ConnectProfile.assert_not_called()
        self.assertEqual(bt.preference(), "auto")

    def test_keyboard_connection_is_verified_and_does_not_change_audio(self):
        bt.select_output(HEADSET)
        offline = bt.parse_state(objects((KEYBOARD, {"Paired": True})), {}, HEADSET)
        online = bt.parse_state(objects((KEYBOARD, {"Paired": True, "Connected": True})), {}, HEADSET)
        self.conn.state.side_effect = [offline, offline, offline, online]
        self.assertIn("未连接", self.conn.connect(KEYBOARD))
        self.assertIn("已连接", self.conn.connect(KEYBOARD))
        self.run.assert_not_called()
        self.iface.ConnectProfile.assert_not_called()
        self.assertEqual(bt.preference(), HEADSET)


if __name__ == "__main__":
    unittest.main()
