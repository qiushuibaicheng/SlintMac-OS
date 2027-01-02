"""Generated tag headers and synthetic metadata only. No devices, files or HTTP."""
import contextlib
from dataclasses import replace
import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import lx_personal
import music_art as art
import music_catalog as catalog
import music_library as lib
import music_player as player


LABEL = "样本甲 - 测试曲"
TRACK = lib.RemoteTrack(LABEL, "https://example.invalid/unused", "", None,
                        ("样本甲", "测试曲", "示例", 90))
TIMED = ((1.5, "合成测试"),)


class Preview(unittest.TestCase):
    def test_requires_a_complete_bounded_leading_tag_and_audio_bytes(self):
        def size(ext, data, available):
            with patch.object(art.os, "pread", create=True, side_effect=lambda f,n,i: data[i:i+n]):
                return art._prefix_size(32, ext, available)

        tag = b"ID3\x04\0\0\0\0\x01\0"  # 128-byte tag
        self.assertEqual(size("mp3", tag, 10 << 20), 138 + 65536)
        self.assertEqual(size("aac", tag, 4096), 0)
        self.assertEqual(size("mp3", tag[:6] + b"\x7f" * 4, 32 << 20), 0)
        self.assertEqual(size("mp3", tag[:6] + b"\xff" * 4, 32 << 20), 0)
        self.assertEqual(size("wav", tag, 100000), 0)
        chain = b"fLaC\0\0\0\1A\x86\0\0\2BC"
        self.assertEqual(size("flac", chain, 5000), 5000)
        self.assertEqual(size("flac", chain[:-3], 5000), 0)
        self.assertEqual(size("flac", b"fLaC\x86\x20\0\0", 4 << 20), 0)
        self.assertEqual(size("flac", b"fLaC" + b"\0"*256 + b"\x80\0\0\0", 1 << 20), 0)

    def test_probe_reads_a_separate_snapshot_and_never_touches_pipe_offsets(self):
        source = b"ID3\x04\0\0\0\0\x01\0" + bytes(1 << 20)
        data = bytearray()
        sink = Mock(fileno=lambda: 92)
        sink.write.side_effect = lambda block: data.extend(block) or len(block)
        ops = SimpleNamespace(
            memfd_create=Mock(return_value=92), MFD_CLOEXEC=1,
            pread=Mock(side_effect=lambda f,n,i: source[i:i+n]),
            fdopen=Mock(return_value=contextlib.nullcontext(sink)))
        reader = contextlib.nullcontext(SimpleNamespace(fileno=lambda: 93))
        with patch.object(art, "os", ops), \
                patch.object(art, "_checked_fd", return_value=SimpleNamespace(st_size=len(source))), \
                patch.object(art, "open", return_value=reader, create=True) as reopen, \
                patch.object(art, "extract", return_value=art.Art(lyrics=TIMED)) as probe:
            self.assertEqual(art.preview(91, "mp3", lambda: False).lyrics, TIMED)
            self.assertEqual(data, source[:138+65536])
            self.assertEqual(probe.call_args.args[:2], (93, "mp3"))
            reopen.assert_called_once_with("/proc/self/fd/92", "rb", buffering=0)
            self.assertTrue(all(c.args[0] == 91 and c.args[1] <= 65536 for c in ops.pread.call_args_list))
            self.assertEqual(art.preview(91, "mp3", lambda: True), art.Art())
            self.assertEqual(art.preview(91, "m4a", lambda: False), art.Art())
            probe.assert_called_once()

    def test_timed_text_aliases_and_no_second_image_decode(self):
        meta = {"format": {"tags": {"USLT:eng": "[00:01.50]合成测试"}},
                "streams": [{"codec_type": "video", "codec_name": "png", "index": 1,
                             "width": 32, "height": 32, "disposition": {"attached_pic": 1}}]}
        with patch.object(art, "_run", return_value=json.dumps(meta).encode()) as read:
            self.assertEqual(art.extract(5, "flac", include_cover=False), art.Art(lyrics=TIMED))
            read.assert_called_once()


class Companions(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(patch.object(player, "_folder",
            return_value=contextlib.nullcontext((6, 1000))))
        self.read = self.enterContext(patch.object(art.os, "pread", create=True))
        self.pin = self.enterContext(patch.object(player, "_pinned", side_effect=self.file))
        self.photo = self.enterContext(patch.object(art, "picture", return_value=b"photo"))

    def file(self, folder, uid, name, limit):
        self.assertEqual((folder, uid), (6, 1000))
        self.assertLessEqual(limit, 8 << 20)
        files = {LABEL + ".LRC": "[00:01.50]合成测试".encode(), LABEL + ".JPG": b"\xff\xd8\xff"}
        if name not in files:
            raise FileNotFoundError
        self.read.return_value = files[name]
        return contextlib.nullcontext(18)

    def test_remote_uses_exact_user_supplied_pair_after_embedded_fields(self):
        result = art.companions(art.Art(), TRACK, (LABEL,), None, lambda: False)
        self.assertEqual((result.lyrics, result.cover), (TIMED, b"photo"))
        self.assertTrue(all(c.args[2].startswith(LABEL+".") for c in self.pin.call_args_list))
        self.photo.assert_called_once()
        self.photo.reset_mock()
        result = art.companions(art.Art(cover=b"embedded"), TRACK, (LABEL,), None, lambda: False)
        self.assertEqual((result.lyrics, result.cover), (TIMED, b"embedded"))
        self.photo.assert_not_called()

    def test_never_probe_track_titles_only_ambiguous_names_conflicts_or_paths(self):
        original = art.Art()
        for artist, title in (("", "测试曲"), ("甲", ""), ("../甲", "曲"), ("甲", "目录／曲"),
                              ("甲", "目录\\曲"), ("甲 - 乙", "丙"), ("甲", "曲\u202e")):
            track = replace(TRACK, details=(artist, title, "", 0))
            self.assertIs(art.companions(original, track, (LABEL,), None, lambda: False), original)
        conflict = art.Art(artist="另一个人")
        self.assertIs(art.companions(conflict, TRACK, (LABEL,), None, lambda: False), conflict)
        entry = catalog.Entry("测试曲", "样本甲")
        with patch.object(catalog.Entry, "_cached", return_value=b""):
            directory = catalog.Directory((), (entry, entry))
        self.assertIs(art.companions(original, TRACK, (LABEL,), directory, lambda: False), original)
        self.assertIs(art.companions(original, TRACK, (LABEL, LABEL), None, lambda: False), original)
        self.folder.assert_not_called()
        self.pin.assert_not_called()


class Stages(unittest.TestCase):
    def setUp(self):
        self.p = p = player.MusicPlayer()
        p._serial = 7
        p._tracks = (TRACK,)
        self.directory = Mock()
        self.directory.supplement.side_effect = lambda value,*_: value
        p._state = player.Snapshot(tracks=(LABEL,), index=0, state="playing", directory=self.directory)
        stream = SimpleNamespace(done=threading.Event(), fd=61)
        self.s = SimpleNamespace(stream=stream, ext="mp3", ready=False, art_fd=None)
        self.ops = self.enterContext(patch.object(player, "os"))
        self.ops.dup.return_value = 62
        self.preview = self.enterContext(patch.object(art, "preview", return_value=art.Art()))
        self.final = self.enterContext(patch.object(art, "extract", return_value=art.Art()))
        self.extras = self.enterContext(patch.object(art, "companions", side_effect=lambda value,*_: value))
        self.script = self.enterContext(patch.object(lx_personal, "supplement", side_effect=lambda value,*_: value))

    def step(self, wait=True):
        with self.p._cv:
            self.p._start_art(self.p._serial, self.s)
            if wait:
                self.assertTrue(self.p._cv.wait_for(lambda: not self.p._extracting, 1))
        return self.p.snapshot().art

    def complete(self):
        self.s.stream.done.set()
        self.s.art_fd = 63
        return self.step()

    def test_audio_first_then_partial_then_complete_once(self):
        self.assertIsNone(self.step())
        self.ops.dup.assert_not_called()
        self.s.ready = True
        self.preview.return_value = art.Art(cover=b"existing")
        self.assertEqual(self.step(), art.Art("测试曲", "样本甲", b"existing"))
        for _ in range(8):
            self.step()
        self.ops.dup.assert_called_once_with(61)
        self.assertEqual(self.preview.call_args.args[:2], (62, "mp3"))
        self.script.assert_not_called()
        self.final.return_value = art.Art(lyrics=TIMED)
        self.assertEqual(self.complete(), art.Art("测试曲", "样本甲", b"existing", TIMED))
        self.step()
        self.assertFalse(self.final.call_args.kwargs["include_cover"])
        self.preview.assert_called_once()
        self.final.assert_called_once()
        self.extras.assert_called_once()
        self.directory.supplement.assert_called_once()
        self.assertEqual([c.args[0] for c in self.ops.close.call_args_list], [62, 63])

    def test_publish_lyrics_before_optional_cover_and_do_not_repeat_on_completion(self):
        self.s.ready = True
        self.preview.return_value = art.Art(lyrics=TIMED)
        published = []
        def supplement(value,track,cancelled):
            published.append(self.p.snapshot().art)
            return replace(value,cover=b"from search")
        with patch("music_search_art.supplement", side_effect=supplement) as optional:
            self.assertEqual(self.step().cover,b"from search")
            self.assertEqual(published,[art.Art("测试曲","样本甲",lyrics=TIMED)])
            self.assertEqual(self.complete().cover,b"from search")
            optional.assert_called_once()

    def test_preview_complete_skips_late_work_and_releases_descriptor(self):
        self.s.ready = True
        self.preview.return_value = art.Art(cover=b"complete", lyrics=TIMED)
        first = self.step()
        self.assertIs(self.complete(), first)
        self.assertIsNone(self.s.art_fd)
        self.assertEqual([c.args[0] for c in self.ops.close.call_args_list], [62, 63])
        self.final.assert_not_called()
        self.script.assert_not_called()

    def test_failed_snapshot_pin_waits_for_complete_file_and_never_retries_per_tick(self):
        self.ops.dup.side_effect = OSError("fixture")
        self.s.ready = True
        for _ in range(100):
            self.assertIsNone(self.step())
        self.ops.dup.assert_called_once()
        self.preview.assert_not_called()
        self.assertEqual(self.complete().title, "测试曲")
        self.final.assert_called_once()

    def test_extensionless_selection_keeps_the_format_detected_by_the_decoder(self):
        session = SimpleNamespace(ext="flac")
        with patch.object(player, "os", SimpleNamespace()), \
                patch.object(player, "_player", return_value=contextlib.nullcontext(session)), \
                patch.object(self.p, "_drive", return_value=None) as drive:
            self.p._play_track(TRACK, 7, 0., 50)
        self.assertEqual(drive.call_args.args[1].ext, "flac")

    def test_alias_uses_structured_details_and_conflicting_final_tags_drop_prior_art(self):
        self.s.ready = True
        self.p._tracks = (replace(TRACK, title="无法拆分的显示别名"),)
        entries = (catalog.Entry("测试曲", "样本乙"), catalog.Entry("测试曲", "样本甲", "[00:01.50]合成测试"))
        with patch.object(catalog.Entry, "_cached", return_value=b""):
            self.p._state = replace(self.p._state, directory=catalog.Directory((), entries))
        self.assertEqual(self.step().lyrics, TIMED)
        self.final.return_value = art.Art("不同版本", "另一位", b"other")
        self.assertEqual(self.complete(), self.final.return_value)
        self.script.assert_called_once()

    def test_late_embedded_replaces_provisional_companions(self):
        self.s.ready = True
        self.extras.side_effect = lambda value,*_: replace(value, cover=b"local", lyrics=TIMED)
        self.assertEqual(self.step().cover, b"local")
        self.final.return_value = art.Art(cover=b"embedded")
        self.assertEqual(self.complete(), art.Art("测试曲", "样本甲", b"embedded", TIMED))
        self.assertTrue(self.final.call_args.kwargs["include_cover"])
        self.extras.assert_called_once()

    def test_changing_serial_discards_inflight_result_and_does_not_queue_work(self):
        started, release = threading.Event(), threading.Event()
        def blocked(*args):
            started.set()
            release.wait(1)
            return art.Art(cover=b"old")
        self.s.ready = True
        self.preview.side_effect = blocked
        self.step(wait=False)
        try:
            self.assertTrue(started.wait(1))
            with self.p._cv:
                self.p._serial += 1
                self.s.art_fd = 63
            self.step(wait=False)
            self.final.assert_not_called()
        finally:
            release.set()
        with self.p._cv:
            self.assertTrue(self.p._cv.wait_for(lambda: not self.p._extracting, 1))
        self.assertIsNone(self.p.snapshot().art)
        self.extras.assert_not_called()
        self.final.return_value = art.Art(cover=b"new")
        self.assertEqual(self.step().cover, b"new")
        self.final.assert_called_once()


class LocalHandler(unittest.TestCase):
    def test_local_raw_timed_text_and_stale_source(self):
        item = SimpleNamespace(platforms=("local",), code="// test")
        track = replace(TRACK, item=item)
        with patch.object(lx_personal, "active", return_value=item), \
                patch.multiple(lx_personal, _retry_at=0., _generation=None, _failures=0), \
                patch.object(lx_personal, "run", return_value={"lyric":"[00:01.50]合成测试"}) as run, \
                patch("lx_host.actions_for", return_value=("lyric",)):
            self.assertEqual(lx_personal.supplement(art.Art(), track, lambda: False).lyrics, TIMED)
            self.assertIsNone(run.call_args.args[2])
            self.assertEqual(run.call_args.args[1]["source"], "local")
            self.assertEqual(lx_personal.supplement(art.Art(), TRACK, lambda: False), art.Art())
            run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
