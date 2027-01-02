"""No user files, media bytes, child processes or real audio devices."""
import contextlib
import json
import os
import stat
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, mock_open, patch

import music_player as music


def info(**values):
    data = dict(st_dev=7, st_ino=22, st_uid=1000, st_mode=stat.S_IFREG | 0o600,
                st_nlink=1, st_ctime_ns=34, st_mtime_ns=50, st_size=2048)
    return SimpleNamespace(**dict(data, **values))


ONE = music._Track("第一首.wav", (7, 22, 34, 2048))
TWO = music._Track("第二首.mp3", (7, 23, 35, 4096))
THREE = music._Track("下一首.m4a", (7, 24, 36, 2600))


class Library(unittest.TestCase):
    def test_supported_audio_only(self):
        for ext in ("mp3", "m4a", "ogg", "aac", "opus", "wav", "flac"):
            self.assertEqual(music._extension("测试." + ext.upper()), ext)
        for name in ("a", "../a.mp3", "/a.mp3", "a\\file.wav", ".hidden.ogg", "\r.wav",
                     "abc\u202e.mp3", "x.mp4", "y.m3u8", "x.pls", "s:demo.aac", "猫" * 89 + ".ogg"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                music._extension(name)

    def test_matching_mac_upload_and_unsafe_entries(self):
        self.assertEqual(music._identity(info(), 1000), ONE.identity)
        for bad in (dict(st_mode=stat.S_IFLNK | 0o600), dict(st_mode=stat.S_IFIFO | 0o600),
                    dict(st_mode=stat.S_IFREG | 0o666), dict(st_nlink=2), dict(st_uid=0),
                    dict(st_size=0), dict(st_size=music.inbox.MAX_BYTES + 1)):
            with self.subTest(bad=bad), self.assertRaises(PermissionError):
                music._identity(info(**bad), 1000)

    def test_scan_is_bounded_recent_first(self):
        def entries():
            for i in range(1005):
                yield SimpleNamespace(name=f"{i}.wav",
                                      stat=lambda **kw: info(st_ino=i, st_mtime_ns=i))
            yield SimpleNamespace(name="bad.ini")
            yield SimpleNamespace(name="link.wav", stat=lambda **kw: info(st_nlink=2))
        with patch.object(music, "_folder", return_value=contextlib.nullcontext((8, 1000))), \
                patch.object(os, "scandir", return_value=contextlib.nullcontext(entries())):
            tracks = music._scan()
        self.assertEqual(len(tracks), 1000)
        self.assertEqual((tracks[0].name, tracks[-1].name), ("1004.wav", "5.wav"))

    def test_folder_does_not_follow_directory_link(self):
        pwd = SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=1000))
        with patch.dict(sys.modules, pwd=pwd), \
                patch.object(os, "O_DIRECTORY", 0x10, create=True), \
                patch.object(os, "O_NOFOLLOW", 0x20, create=True), \
                patch.object(os, "open", side_effect=[3, 4, OSError]) as opened, \
                patch.object(os, "fstat", return_value=info(st_uid=0)), \
                patch.object(os, "close") as closed:
            with self.assertRaises(OSError):
                with music._folder():
                    self.fail("directory link accepted")
        self.assertTrue(all(call.args[1] & 0x20 for call in opened.call_args_list))
        self.assertEqual([call.args[0] for call in closed.call_args_list], [3, 4])

    def test_pin_file_validate_identity_and_header(self):
        for changes, header, ok in (({}, b"RIFF0000WAVE", True),
                                    (dict(st_ino=999), b"RIFF0000WAVE", False),
                                    ({}, b"#EXTM3U\n", False)):
            with patch.object(music, "_folder", return_value=contextlib.nullcontext((7, 1000))), \
                    patch.object(os, "O_PATH", 0x10, create=True), \
                    patch.object(os, "O_NOFOLLOW", 0x20, create=True), \
                    patch.object(os, "open", side_effect=(8, 9)) as opened, \
                    patch.object(os, "fstat", return_value=info(**changes)), \
                    patch.object(os, "pread", return_value=header, create=True), \
                    patch.object(os, "close") as closed:
                if ok:
                    with music._media(ONE) as result:
                        self.assertEqual(result, (9, "wav"))
                    opened.assert_called_with("/proc/self/fd/8", os.O_RDONLY)
                else:
                    with self.assertRaises((PermissionError, ValueError)), music._media(ONE):
                        pass
                self.assertEqual(opened.call_args_list[0].kwargs, dict(dir_fd=7))
                self.assertEqual(opened.call_args_list[0].args[1], 0x30)
                self.assertEqual(closed.call_count, opened.call_count)


class Isolation(unittest.TestCase):
    def test_connected_player_requires_verified_read_only_descriptor(self):
        track = SimpleNamespace(title="音频", ext="wav", url="private")
        fcntl = SimpleNamespace(fcntl=Mock(), F_GETFL=3)
        for access in (os.O_RDONLY, os.O_RDWR):
            stream = MagicMock()
            stream.__enter__.return_value = stream
            stream.fileno.return_value = 23
            fcntl.fcntl.return_value = access
            with patch.dict(sys.modules, fcntl=fcntl), \
                    patch.object(os, "O_ACCMODE", 3, create=True), \
                    patch.object(os, "fstat", return_value=info()), \
                    patch.object(os, "pread", return_value=b"RIFF0000WAVE", create=True), \
                    patch.object(music, "_library_call", return_value=stream):
                if access == os.O_RDONLY:
                    with music._media(track) as audio:
                        self.assertEqual(audio, (23, "wav"))
                        stream.seek.assert_called_with(0)
                else:
                    with self.assertRaises(ValueError), music._media(track):
                        pass
                stream.__exit__.assert_called_once()

    def test_private_descriptor_and_non_root_decoder(self):
        options = {"env": {"HOME": "/nonexistent", "PATH": "/usr/bin:/bin"}}
        launch = Mock(return_value=contextlib.nullcontext(options))
        channel, peer = MagicMock(), MagicMock()
        peer.fileno.return_value = 31
        with patch.dict(sys.modules, launcher=SimpleNamespace(video_audio=launch)), \
                patch.object(music.bt_audio, "mpv_audio_format", return_value=("--audio-format=s16",)) as fmt, \
                patch.object(music.socket, "socketpair", return_value=(channel, peer)), \
                patch.object(music, "_media", return_value=contextlib.nullcontext((29, "wav"))), \
                patch.object(os, "dup", return_value=32) as duplicate, \
                patch.object(os, "close") as close, \
                patch.object(music.subprocess, "Popen") as spawn:
            with music._player(ONE, 0, 4.75) as session:
                peer.close.assert_called_once()
                self.assertEqual(session.art_fd, 32)
        duplicate.assert_called_once_with(29)
        close.assert_called_once_with(32)
        args, kwargs = spawn.call_args
        cmd = args[0]
        fmt.assert_called_once_with(options)
        self.assertIn("--audio-format=s16", cmd)
        self.assertLess(cmd.index("--net"), cmd.index("--reuid=mac"))
        self.assertLess(cmd.index("--reuid=mac"), cmd.index("/usr/bin/mpv"))
        for flag in ("--groups=audio", "--no-new-privs", "--bounding-set=-all", "--no-video",
                     "--no-config", "--load-scripts=no", "--ytdl=no", "--autoload-files=no",
                     "--access-references=no", "--load-unsafe-playlists=no", "--pause=yes",
                     "--demuxer=lavf", "--demuxer-lavf-format=wav", "--start=4.750",
                     "--demuxer-lavf-o=protocol_whitelist=none", "--input-ipc-client=fd://31"):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[-2:], ["--", "fd://29"])
        self.assertFalse(any(arg.startswith("--af") for arg in cmd))
        self.assertNotIn(ONE.name, str(args))
        self.assertEqual(kwargs["pass_fds"], (29, 31))
        self.assertEqual(kwargs["env"], options["env"])
        spawn.return_value.wait.assert_called_once()

    def test_missing_headset_does_not_fall_back_to_speaker(self):
        launch = Mock(return_value=contextlib.nullcontext({"env": {"ALSA_CONFIG_PATH": "fake"}}))
        with patch.dict(sys.modules, launcher=SimpleNamespace(video_audio=launch)), \
                patch.object(music.socket, "socketpair", return_value=(MagicMock(), MagicMock())), \
                patch("builtins.open", mock_open(read_data='pcm.!default { type plug slave.pcm "null" }')), \
                patch.object(music.subprocess, "Popen") as spawn, \
                patch.object(music, "_media", return_value=contextlib.nullcontext((29, "wav"))), \
                self.assertRaises(music._MusicError), music._player(ONE, 90, 0):
            pass
        spawn.assert_not_called()


class Protocol(unittest.TestCase):
    def setUp(self):
        self.channel = Mock()
        self.proc = Mock()
        self.proc.poll.return_value = None
        self.player = music._Session(self.channel, self.proc, 33, 0.)
        self.chunks = []
        self.channel.recv.side_effect = lambda _: self.chunks.pop(0)

    def step(self, paused=False, volume=33, seek=None):
        with patch.object(music.select, "select", side_effect=lambda *_: (bool(self.chunks), [], [])):
            self.player.step(paused, volume, seek)
        return [json.loads(c.args[0])["command"] for c in self.channel.sendall.call_args_list]

    def test_fragmented_progress_and_controls(self):
        self.chunks.append(b'{"event":"file-')
        self.assertNotIn(["set_property", "pause", False], self.step())
        self.chunks.append(b'loaded"}\n{"error":"success","request_id":2,"data":160.5}\n'
                           b'{"error":"success","request_id":1,"data":9.25}\n')
        commands = self.step(volume=0, seek=60)
        self.assertIn(["set_property", "pause", False], commands)
        self.assertIn(["set_property", "volume", 0], commands)
        self.assertIn(["seek", 60, "absolute+exact"], commands)
        self.assertEqual((self.player.duration, self.player.position), (160.5, 9.25))
        self.assertIn(["set_property", "pause", True], self.step(paused=True))
        self.chunks.append(b'{"event":"end-file","reason":"eof"}\n')
        self.step()
        self.assertTrue(self.player.eof)

    def test_errors_never_count_as_end_of_track(self):
        self.chunks.append(b'{"event":"end-file","reason":"error"}\n')
        with self.assertRaises(OSError):
            self.step()
        self.assertFalse(self.player.eof)
        self.player.deadline = 0
        with self.assertRaises(OSError):
            self.step()

    def test_stream_failure_does_not_advance_queue(self):
        self.player.stream = SimpleNamespace(error="文件不完整")
        self.chunks.append(b'{"event":"end-file","reason":"eof"}\n')
        with self.assertRaises(music._MusicError):
            self.step()
        self.assertFalse(self.player.eof)

    def test_no_tag_probe_on_active_pipe_pin_file_only_once(self):
        stream = self.player.stream = SimpleNamespace(error="",seconds=10.,
            done=threading.Event(),reader=Mock(return_value=contextlib.nullcontext(
                SimpleNamespace(fileno=lambda:31))))
        with patch.object(os,"dup",return_value=42) as dup:
            self.step()
            self.assertIsNone(self.player.art_fd)
            stream.done.set()
            self.step()
            self.assertEqual(self.player.art_fd,42)
            self.player.art_fd = None
            self.step()
            self.assertIsNone(self.player.art_fd)
            self.assertEqual(self.player.duration,10.)
            dup.assert_called_once_with(31)

    def test_meter_preserves_mute_and_normalizes_peak_dbfs(self):
        self.chunks.append(b'{"event":"file-loaded"}\n{"event":"playback-restart"}\n')
        commands = self.step(volume=0)
        self.assertIn(["af", "add", music._METER], commands)
        self.chunks.append(b'{"request_id":3,"error":"success"}\n')
        self.assertIn(["get_property", "af-metadata/meter"], self.step(volume=0))
        for value, expected in (("-30.00", .1), (-6, .631), (1.4, 1.), ("-inf", 0.),
                                ("nan", 0.), ("unknown", 0.), (-85, 0.), (None, 0.)):
            self.chunks.append(json.dumps({"request_id": 4, "error": "success",
                                           "data": {music._PEAK: value}}).encode() + b"\n")
            self.step(volume=0)
            self.assertAlmostEqual(self.player.level, expected, places=3)
            self.assertEqual(self.player.volume, 0)
        self.chunks.append(b'{"event":"playback-restart"}\n')
        self.assertEqual(self.step(volume=0).count(["af", "add", music._METER]), 1)

    def test_meter_stops_polling_on_pause_or_missing_metadata(self):
        self.player.loaded = self.player.meter = True
        self.player.paused = False
        self.chunks.append(b'{"request_id":4,"error":"success","data":{"lavfi.astats.Overall.Peak_level":"-5"}}\n')
        commands = self.step(paused=True)
        self.assertEqual(self.player.level, 0.)
        self.assertNotIn(["get_property", "af-metadata/meter"], commands)
        self.step()
        self.chunks.append(b'{"request_id":4,"error":"property unavailable"}\n' * 20)
        self.step()
        self.assertFalse(self.player.meter)
        self.assertFalse(self.player.eof)

    def test_background_never_starts_filter_and_resume_only_installs_once(self):
        self.player.want_meter = False
        self.chunks.append(b'{"event":"file-loaded"}\n{"event":"playback-restart"}\n')
        self.assertNotIn(["af", "add", music._METER], self.step())
        self.player.want_meter = True
        self.assertIn(["af", "add", music._METER], self.step())
        self.chunks.append(b'{"request_id":3,"error":"success"}\n')
        self.assertIn(["get_property", "af-metadata/meter"], self.step())
        self.player.want_meter = False
        self.player.level = .7
        self.player.meter_at = 0
        self.chunks.append(b'{"request_id":4,"error":"success","data":{"lavfi.astats.Overall.Peak_level":"0"}}\n')
        self.channel.sendall.reset_mock()
        commands = self.step(seek=14)
        self.assertIn(["seek", 14, "absolute+exact"], commands)
        self.assertNotIn(["get_property", "af-metadata/meter"], commands)
        self.assertEqual(self.player.level, 0)
        self.player.want_meter = True
        commands = self.step()
        self.assertIn(["get_property", "af-metadata/meter"], commands)
        self.assertNotIn(["af", "add", music._METER], commands)

    def test_meter_rate_limited_even_on_rapid_control_changes(self):
        self.player.loaded = self.player.meter = True
        self.player.paused = False
        self.player.duration = 90.
        with patch.object(music.time, "monotonic") as clock:
            for i in range(1000):
                clock.return_value = i / 1000.
                self.step()
        commands = [json.loads(c.args[0])["command"] for c in self.channel.sendall.call_args_list]
        self.assertEqual(commands.count(["get_property", "af-metadata/meter"]), 20)
        self.assertEqual(commands.count(["get_property", "time-pos"]), 4)

    def test_missing_filter_is_optional(self):
        self.chunks.append(b'{"event":"file-loaded"}\n{"event":"playback-restart"}\n'
                           b'{"request_id":3,"error":"command failed"}\n')
        commands = self.step()
        self.assertFalse(self.player.meter)
        self.assertEqual(self.player.level, 0.)
        self.assertNotIn(["get_property", "af-metadata/meter"], commands)
        self.assertIn(["set_property", "pause", False], commands)


class FakeSession:
    art_fd = None
    meter = True
    level = .6

    def __init__(self, track, volume, position):
        self.track, self.volume, self.position = track, volume, position
        self.duration = 100.
        self.eof = self.closed = self.loaded = False

    def step(self, paused, volume, seek):
        self.loaded = True
        self.paused, self.volume = paused, volume
        if seek is not None:
            self.position = seek


class Controls(unittest.TestCase):
    def setUp(self):
        self.calls = []
        scan = patch.object(music, "_scan", return_value=(ONE, TWO))
        player = patch.object(music, "_player", self.start)
        self.scan = scan.start()
        player.start()
        self.addCleanup(scan.stop)
        self.addCleanup(player.stop)
        self.audio = music.MusicPlayer(33)
        self.addCleanup(self.audio.close, wait=True)

    @contextlib.contextmanager
    def start(self, track, volume, position, cancelled):
        session = FakeSession(track, volume, position)
        self.calls.append(session)
        try:
            yield session
        finally:
            session.closed = True

    def wait(self, predicate):
        end = time.monotonic() + 2
        while time.monotonic() < end:
            snapshot = self.audio.snapshot()
            if predicate(snapshot):
                return snapshot
            time.sleep(.005)
        self.fail(f"Timeout: {self.audio.snapshot()}")

    def local(self):
        self.audio.refresh()
        return self.wait(lambda s: not s.scanning)

    def test_no_autoplay_on_refresh_and_immutable_snapshots(self):
        m = self.audio
        self.scan.assert_not_called()
        m.toggle()
        m.next()
        m.previous()
        m.output_changed()
        state = self.local()
        self.assertIs(state, m.snapshot())
        self.assertEqual((state.tracks, state.index, state.state), (("第一首", "第二首"), -1, "stopped"))
        m.play(-1)
        m.play(2)
        m.play(True)
        self.assertEqual(self.calls, [])

    def test_pause_volume_seek_and_headset_reopen(self):
        m = self.audio
        names = self.local().tracks
        m.toggle()
        self.assertEqual(self.wait(lambda s: s.state == "playing").level, .6)
        m.toggle()
        self.assertEqual(self.wait(lambda s: s.state == "paused").level, 0.)
        m.set_volume(90, True)
        m.seek(40)
        state = self.wait(lambda s: s.position == 40 and self.calls[0].volume == 0)
        self.assertIs(state.tracks, names)
        m.output_changed()
        self.wait(lambda s: len(self.calls) == 2 and s.state == "paused")
        self.assertTrue(self.calls[0].closed)
        self.assertEqual((self.calls[1].position, self.calls[1].volume), (40., 0))
        m.set_volume(101)
        m.toggle()
        self.wait(lambda s: s.state == "playing" and self.calls[1].volume == 100)
        m.stop()
        self.assertEqual(m.snapshot().level, 0.)
        self.wait(lambda s: s.state == "stopped" and self.calls[1].closed)
        m.output_changed()
        self.assertEqual(len(self.calls), 2)

    def test_playlist_order_natural_end_and_manual_wrap(self):
        m = self.audio
        self.local()
        for order in ((5,), (True,), (0, 0), ("1",)):
            with self.assertRaises(ValueError):
                m.set_order(order)
        m.set_order((1, 0))
        m.toggle()
        self.wait(lambda s: s.state == "playing" and s.index == 1)
        self.calls[-1].eof = True
        self.wait(lambda s: s.state == "playing" and s.index == 0)
        self.calls[-1].eof = True
        self.wait(lambda s: s.state == "stopped")
        self.assertEqual(len(self.calls), 2)
        m.previous()
        self.wait(lambda s: s.state == "playing" and s.index == 0)
        m.next()
        self.wait(lambda s: s.state == "playing" and s.index == 1)
        self.assertTrue(all(c.closed for c in self.calls[:-1]))

    def test_queue_survives_reopening_but_not_track_replacement(self):
        self.local()
        self.audio.set_order((1,))
        self.assertEqual(self.local().order, (1,))
        self.scan.return_value = (THREE, ONE)
        self.assertIsNone(self.local().order)
        self.audio.toggle()
        self.wait(lambda s: s.state == "playing" and s.index == 0)

    def finish(self):
        previous = self.calls[-1]
        with self.audio._cv:
            previous.eof = True
            self.audio._cv.notify()
        return self.wait(lambda s: previous.closed and s.state in ("playing","stopped","error"))

    def test_mode_changes_do_not_restart_or_resume_audio(self):
        m = self.audio
        self.local()
        self.assertEqual((m.snapshot().mode,m.snapshot().next_index),("order",-1))
        m.set_order((1,0))
        m.play(0)
        self.wait(lambda s:s.state=="playing")
        m.toggle()
        self.wait(lambda s:s.state=="paused")
        with self.assertRaises(ValueError):
            m.set_mode("bad")
        for mode,predicted in (("one",0),("shuffle",1),("order",-1),("repeat",1)):
            m.set_mode(mode)
            s = m.snapshot()
            self.assertEqual((s.state,s.mode,s.next_index),("paused",mode,predicted))
        self.assertEqual(len(self.calls),1)
        self.assertEqual(m.snapshot().order,(1,0))
        m.toggle()
        self.wait(lambda s:s.state=="playing")
        self.assertEqual(self.finish().index,1)
        m.set_mode("order")
        self.assertEqual(self.finish().index,0)
        self.assertEqual(self.finish().state,"stopped")
        self.assertEqual(m.snapshot().next_index,-1)

    def test_one_manual_navigation_and_cancel(self):
        m = self.audio
        m.set_mode("one")
        self.local()
        m.play(0)
        self.wait(lambda s:s.state=="playing")
        self.assertEqual(self.finish().index,0)
        m.next()
        self.wait(lambda s:s.state=="playing" and s.index==1)
        self.assertEqual(self.finish().next_index,1)
        m.previous()
        self.wait(lambda s:s.state=="playing" and s.index==0)
        m.stop()
        self.wait(lambda s:s.state=="stopped" and self.calls[-1].closed)
        self.assertEqual([c.track for c in self.calls],[ONE,ONE,TWO,TWO,ONE])
        self.assertEqual(m.snapshot().mode,"one")

    def test_one_open_transfer_multiple_decoders(self):
        import music_library
        import music_stream
        m = self.audio
        m.set_mode("one")
        track = music_library.Track("Demo","https://fixture.invalid/silent.mp3","mp3")
        handle = MagicMock()
        handle.__enter__.return_value = handle
        with patch.object(os,"memfd_create",create=True), \
                patch.object(music_stream,"Transfer",return_value=handle) as begin:
            m.play_results((track,),0)
            self.wait(lambda s:s.state=="playing")
            for _ in range(5):
                self.assertEqual(self.finish().index,0)
            m.stop()
            self.wait(lambda s:not m._decoding)
            begin.assert_called_once()
            self.assertTrue(all(c.track is handle and c.closed for c in self.calls))
            handle.__exit__.assert_called_once()

    def test_shuffle_preview_round_history_and_output_switch(self):
        m = self.audio
        m.set_mode("shuffle")
        results = [ONE,TWO,THREE]
        m.play_results(results,1)
        results.clear()
        first = self.wait(lambda s:s.state=="playing")
        self.assertEqual(first.order[0],1)
        self.assertEqual(set(first.order),{0,1,2})
        observed = [first.index]
        for _ in range(3):
            current = m.snapshot()
            m.set_mode("shuffle")
            self.assertEqual(self.finish().index,current.next_index)
            observed.append(m.snapshot().index)
        self.assertEqual(tuple(observed[:3]),first.order)
        self.assertNotEqual(observed[2],observed[3])
        second = m.snapshot()
        self.assertEqual(second.index,second.order[0])
        m.previous()
        prev = self.wait(lambda s:s.state=="playing" and s.index==observed[2])
        self.assertEqual((prev.next_index,prev.order),(observed[3],first.order))
        m.output_changed()
        self.wait(lambda s:s.state=="playing")
        self.assertEqual(m.snapshot().next_index,observed[3])
        m.next()
        self.wait(lambda s:s.state=="playing" and s.index==observed[3])
        self.assertEqual(m.snapshot().order,second.order)
        m.set_mode("order")
        self.assertIsNone(m.snapshot().order)

    def test_shuffle_history_stays_bounded_on_long_runs(self):
        m = self.audio
        self.scan.return_value = (ONE,TWO,THREE)
        self.local()
        with m._cv:
            m.set_order((0,2))
            m.set_mode("shuffle")
            m.play(2)
            for _ in range(2000):
                s = m.snapshot()
                self.assertNotEqual(s.index,s.next_index)
                self.assertEqual(set(s.order),{0,2})
                self.assertLessEqual(len(m._shuffle),4)
                m.next()
                self.assertEqual(m.snapshot().index,s.next_index)
            m.set_order((1,))
            self.assertEqual(m.snapshot().next_index,-1)
            m.play(1)
            self.assertEqual(m.snapshot().next_index,1)
            m.stop()
            self.assertFalse(m._shuffle)

    def test_queue_jump_preserves_remaining_shuffle_and_previous(self):
        m = self.audio
        m.set_mode("shuffle")
        m.play_results((ONE,TWO,THREE),0)
        s = self.wait(lambda s:s.state=="playing")
        first,second,third = s.order
        m.play(third)
        picked = self.wait(lambda s:s.state=="playing" and s.index==third)
        self.assertEqual(picked.order,(first,third,second))
        self.assertEqual(picked.next_index,second)
        m.previous()
        self.assertEqual(m.snapshot().index,first)
        self.assertIs(m.snapshot().order,picked.order)
        self.assertEqual(m.snapshot().next_index,third)

    def test_preload_matches_preview_and_is_released_on_mode_switch(self):
        import music_stream
        m = self.audio
        entries = tuple(SimpleNamespace(title=str(i),ext="mp3",mirror="synthetic") for i in range(3))
        handle = MagicMock()
        handle.__enter__.return_value = handle
        handle.track, handle.error = entries[0], ""
        with patch.object(music_stream,"Transfer",return_value=handle) as begin:
            m.set_mode("repeat")
            m.play_results(entries,2)
            self.wait(lambda s:s.state=="playing")
            m.seek(5)
            self.wait(lambda s:m._warm is handle)
            self.assertIs(begin.call_args.args[0],entries[m.snapshot().next_index])
            m.set_mode("one")
            self.wait(lambda s:m._warm is None)
            handle.__exit__.assert_called_once()
            self.assertEqual(m.snapshot().next_index,2)
            self.assertEqual(len(self.calls),1)
            m.stop()

    def test_refresh_tracks_identity_or_stops_on_replacement(self):
        self.local()
        self.audio.play(1)
        self.wait(lambda s: s.state == "playing")
        self.scan.return_value = (THREE, ONE, TWO)
        self.assertEqual(self.local().index, 2)
        self.assertEqual(len(self.calls), 1)
        self.scan.return_value = (music._Track(TWO.name, ONE.identity),)
        self.assertEqual(self.local().state, "stopped")
        self.wait(lambda s: self.calls[0].closed)

    def test_connected_library_is_opt_in_and_session_only(self):
        entry = SimpleNamespace(title="示例", ext="ogg", url="sensitive")
        load = Mock(return_value=(entry,))
        import music_library
        with patch.object(music_library, "load", load):
            self.audio.connect("private")
            view = self.wait(lambda s: not s.scanning)
            self.assertTrue(view.remote)
            self.assertEqual(view.tracks, ("示例",))
            self.assertNotIn("sensitive", str(view))
            self.assertEqual(self.calls, [])
            self.audio.play(0)
            self.wait(lambda s: s.state == "playing")
            self.assertIs(self.calls[-1].track, entry)
            load.side_effect = music_library.LibraryError("曲库暂时无法连接")
            self.audio.connect("another")
            failed = self.wait(lambda s: not s.scanning)
            self.assertTrue(self.calls[-1].closed)
            self.assertEqual(failed.state, "stopped")
            self.assertEqual(failed.error, "曲库暂时无法连接")
            self.assertFalse(self.local().remote)
            self.assertEqual(len(self.calls), 1)

    def test_direct_url_connect_never_fetches_or_autoplays(self):
        import music_library
        with patch.object(music_library, "_fetch") as fetch, \
                patch.object(music_library, "open_track") as opened:
            self.audio.connect("https://music.example.invalid/track.opus?signature=private")
            state = self.wait(lambda s: not s.scanning)
            self.assertEqual((state.tracks, state.remote, state.state), (("track",), True, "stopped"))
            self.assertNotIn("private", str(state))
            opened.assert_not_called()
            fetch.assert_not_called()
            self.assertEqual(self.calls, [])

    def test_stop_cancels_slow_connection_and_discards_stale_results(self):
        started, done = threading.Event(), threading.Event()

        def load(url, cancelled):
            started.set()
            end = time.monotonic() + 1
            while not cancelled() and time.monotonic() < end:
                time.sleep(.005)
            if cancelled():
                done.set()
            return (SimpleNamespace(title="旧结果"),)

        self.local()
        with patch.object(music, "_library_call", side_effect=lambda op, value, fn: load(value, fn)):
            self.audio.connect("private")
            self.assertTrue(started.wait(1))
            self.audio.play(0)
            self.audio.stop()
            self.assertTrue(done.wait(1))
            self.assertEqual(self.local().tracks, ("第一首", "第二首"))
            self.assertFalse(self.calls)

    def test_close_cancels_pending_track_without_starting_audio(self):
        started, done = threading.Event(), threading.Event()

        def blocked(track, volume, start, cancelled):
            started.set()
            end = time.monotonic() + 1
            while not cancelled() and time.monotonic() < end:
                time.sleep(.005)
            if cancelled():
                done.set()
            raise InterruptedError

        self.local()
        with patch.object(music, "_player", blocked):
            self.audio.play(0)
            self.assertTrue(started.wait(1))
            self.audio.close(wait=True)
            self.assertTrue(done.is_set())
            self.assertEqual(self.audio.snapshot(), music.Snapshot())

    def test_new_selection_wins_while_prior_request_is_in_flight(self):
        started, resume = threading.Event(), threading.Event()
        obsolete = []

        def delayed(track, volume, start, cancelled):
            if track == ONE:
                started.set()
                resume.wait(1)
                obsolete.append(cancelled())
                raise OSError
            return self.start(track, volume, start, cancelled)

        self.local()
        with patch.object(music, "_player", delayed):
            self.audio.play(0)
            self.assertTrue(started.wait(1))
            self.audio.next()
            resume.set()
            state = self.wait(lambda s: s.state == "playing")
        self.assertEqual((state.index, state.error), (1, ""))
        self.assertEqual(obsolete, [True])
        self.assertEqual([c.track for c in self.calls], [TWO])

    def test_old_cover_cannot_delay_or_replace_new_track(self):
        started, resume = threading.Event(), threading.Event()
        titles = []
        current = SimpleNamespace(title="新封面")

        def extract(fd, ext, cancelled):
            titles.append(ext)
            if ext == "wav":
                started.set()
                resume.wait(1)
                return SimpleNamespace(title="旧封面" if cancelled() else "未取消")
            return current

        self.local()
        with patch.dict(sys.modules, music_art=SimpleNamespace(extract=extract)), \
                patch.object(FakeSession, "art_fd", 51), patch.object(os, "close") as close:
            self.audio.play(0)
            try:
                self.assertTrue(started.wait(1))
                self.audio.next()
                view = self.wait(lambda s: s.state == "playing" and s.index == 1)
                self.assertIsNone(view.art)
                self.assertEqual(titles, ["wav"])
            finally:
                resume.set()
            self.wait(lambda s: s.art is current)
            self.assertEqual(titles, ["wav", "mp3"])
            self.assertEqual(close.call_count, 2)
            self.audio.stop()
            self.assertIsNone(self.audio.snapshot().art)

    def test_quit_does_not_wait_for_stalled_library_io(self):
        started, resume = threading.Event(), threading.Event()

        def stalled(*args):
            started.set()
            resume.wait(2)
            return (SimpleNamespace(title="旧结果"),)

        with patch.object(music, "_library_call", side_effect=stalled):
            self.audio.connect("private")
            try:
                self.assertTrue(started.wait(1))
                now = time.monotonic()
                self.audio.close(wait=True)
                self.assertLess(time.monotonic() - now, .8)
            finally:
                resume.set()
                self.audio.close(wait=True)
        self.assertEqual(self.audio.snapshot(), music.Snapshot())


if __name__ == "__main__":
    unittest.main()
