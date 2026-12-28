"""Synthetic tags, silence and solid-color artwork. Never read a user track."""
import contextlib
import json
import os
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

import music_art as art
import inbox
import music_player


def probe(tags=None, streams=()):
    return json.dumps({"format": {"tags": tags or {}}, "streams": streams}).encode()


PICTURE = dict(index=2, codec_type="video", codec_name="mjpeg", width=1200, height=1000,
               disposition={"attached_pic": 1}, tags={"title": "Cover"})


class WaveProbeTests(unittest.TestCase):
    def test_only_plain_pcm_skips_metadata_probe(self):
        import io, wave
        from types import SimpleNamespace
        pcm = io.BytesIO()
        with wave.open(pcm,"wb") as stream:
            stream.setparams((1,2,8000,0,"NONE","NONE"))
            stream.writeframes(bytes(160))
        buf = pcm.getvalue()
        size = SimpleNamespace(st_size=len(buf))
        with patch.object(art,"_checked_fd",return_value=size), \
                patch.object(art.os,"pread",return_value=buf[:44],create=True) as pread, \
                patch.object(art,"_run",return_value=b'{"format":{"tags":{"artist":"demo"}}}') as probe:
            self.assertEqual(art.extract(8,"wav"),art.Art())
            probe.assert_not_called()
            size.st_size += 10
            self.assertEqual(art.extract(8,"wav").artist,"demo")
            size.st_size -= 10
            pread.return_value = buf[:36]+b"LIST"+buf[40:44]
            self.assertEqual(art.extract(8,"wav").artist,"demo")
            self.assertEqual(probe.call_count,2)


class Lrc(unittest.TestCase):
    def test_sorted_multiple_timestamps_enhanced_lines_and_offset(self):
        text = ("\ufeff[ti:测试]\r\n[00:08.125][00:02.1] <00:02.10>第二<00:02.25>段\r\n"
                "[00:00.05]开场\n[00:08.125]重复时间\n[01:04:25]结束\n[offset:+100]")
        self.assertEqual(art.parse_lrc(text), ((0., "开场"), (2., "第二段"),
                                              (8.025, "第二段"), (64.15, "结束")))
        self.assertEqual(art.parse_lrc("[offset:-50]\n[00:01]测试"), ((1.05, "测试"),))

    def test_enhanced_normalized_indices_repeat_and_absolute_offset(self):
        text = ("[00:42][00:12] <00:12.2>\u200b甲😀 <00:12.70>   \t乙<00:13:800>\n"
                "[00:13.8]下一段\n[offset:+100]")
        lines = art.parse_lrc(text)
        self.assertEqual(lines, ((11.9, "甲😀 乙"), (13.7, "下一段"), (41.9, "甲😀 乙")))
        self.assertIsInstance(lines[0][1], str)
        self.assertEqual(lines[0][1].marks, ((0, 12100), (3, 12600), (4, 13700)))
        self.assertEqual(lines[2][1].marks, ((0, 42100), (3, 42600), (4, 43700)))
        self.assertEqual(getattr(lines[1][1], "marks", ()), ())
        line = art.parse_lrc("[offset:-80]\n[00:01]x<00:01.05>y")[0][1]
        self.assertEqual(line.marks, ((1, 1130),))

    def test_malformed_or_truncated_anchors_fall_back_to_display_text(self):
        for words in ("<00:11>甲<00:12>乙", "<00:12.3>甲<00:12.2>乙",
                      "<00:12>甲<00:12>乙", "<00:12><00:12.5>甲乙",
                      "<00:12>甲<00:14>乙", "<00:12>甲乙<00:14.1>"):
            line = art.parse_lrc("[00:12]" + words + "\n[00:14]下一段")[0][1]
            self.assertEqual(line, "甲乙")
            self.assertEqual(getattr(line, "marks", ()), ())
        long = art.parse_lrc("[00:12]<00:12>" + "x"*241 + "<00:12.5>")[0][1]
        self.assertEqual(long, "x"*240)
        self.assertEqual(getattr(long, "marks", ()), ())
        self.assertEqual(art.parse_lrc("[00:01]https:<00:01.5>//example.invalid"), ())

    def test_catalogues_preserve_the_same_embedded_marks(self):
        import music_record_data as records
        words = "<00:12.20>甲<00:12.70>乙<00:13.80>"
        kw = {"status": 200, "data": {"songinfo": {"id": 5},
              "lrclist": [{"time": "12", "lineLyric": words}]}}
        wy = {"code": 200, "lrc": {"lyric": "[00:12]" + words}}
        for rows in (records._kw_lines(kw, "5"), records._wy_lines(wy)):
            self.assertEqual(rows, ((12., "甲乙"),))
            self.assertEqual(rows[0][1].marks, ((0, 12200), (1, 12700), (2, 13800)))
        row = kw["data"]["lrclist"][0]
        row["lineLyric"] = "[00:12]" + words
        self.assertEqual(records._kw_lines(kw, "5")[0][1].marks, rows[0][1].marks)
        row["lineLyric"] = "[00:17]" + words
        self.assertEqual(getattr(records._kw_lines(kw, "5")[0][1], "marks", ()), ())

    def test_repeated_anchor_budget_preserves_all_rows(self):
        # A compact repeated chorus must not allocate a timeline per character forever.
        text = "\n".join("".join(f"[{m:02}:{s:02}]" for s in range(60)) +
                         "".join(f"<{m:02}:00.{n:02}>X" for n in range(30))
                         for m in range(25))
        lines = art.parse_lrc(text)
        self.assertEqual(len(lines), 1500)
        self.assertEqual(lines[-1], (1499., "X"*30))
        self.assertEqual(len(lines[0][1].marks), 30)
        self.assertLessEqual(sum(len(getattr(t, "marks", ())) for _, t in lines), 16_384)

    def test_no_invented_timing_and_bounded_visible_text(self):
        for text in ("[ar:artist]\nplain text", "[00:77]bad", "[00:00.1234]bad",
                     "[0:02]https://private.invalid/?token=private", "[00:01] \n", None,
                     "[00:02]" + "x" * (128 << 10)):
            self.assertEqual(art.parse_lrc(text), ())
        lines = art.parse_lrc("[00:10]\u202e" + "x"*500)
        self.assertEqual(lines, ((10., "x"*240),))


class CompanionFiles(unittest.TestCase):
    def setUp(self):
        self.files = {}
        self.folder = self.enterContext(patch.object(music_player, "_folder",
                                        return_value=contextlib.nullcontext((11, 1000))))
        self.pinned = self.enterContext(patch.object(music_player, "_pinned",
                                                     side_effect=self.open_file))
        self.read = self.enterContext(patch.object(art.os, "pread", create=True))
        self.checked = self.enterContext(patch.object(art, "_checked_fd"))
        self.rgb = bytes(art.SIZE * art.SIZE * 3)
        self.decode = self.enterContext(patch.object(art, "_run", return_value=self.rgb))

    def open_file(self, folder, uid, filename, limit):
        self.assertEqual((folder, uid), (11, 1000))
        if filename not in self.files:
            raise FileNotFoundError
        data = self.files[filename]
        if isinstance(data, Exception):
            raise data
        if len(data) > limit:
            raise PermissionError
        self.read.side_effect = lambda fd, size, offset: data[offset:offset+size]
        return contextlib.nullcontext(19)

    def test_exact_stem_and_mixed_case_extensions_use_pinned_files_only(self):
        name = "演示 100% - V.1"
        self.files[name + ".LrC"] = "\ufeff[00:01.2]示例".encode()
        self.files[name + ".JpEg"] = b"\xff\xd8\xffimage"
        result = art.enrich(art.Art(title="embedded", artist="demo"), name)
        self.assertEqual((result.title, result.artist, result.lyrics), ("embedded", "demo", ((1.2, "示例"),)))
        self.assertIs(result.cover, self.rgb)
        self.checked.assert_called_once_with(19, 8 << 20)
        self.assertTrue(all(c.args[2].startswith(name + ".") for c in self.pinned.call_args_list))
        self.assertEqual(self.pinned.call_args_list[0].args[3], inbox.MAX_LRC_BYTES)
        fd, cmd, size, _ = self.decode.call_args.args
        self.assertEqual((fd, size), (19, len(self.rgb)))
        self.assertNotIn(name, str(cmd))
        for flag in ("--net", "--reuid=mac", "--clear-groups", "--no-new-privs", "--bounding-set=-all"):
            self.assertIn(flag, cmd)
        for flag, value in (("-i", "pipe:0"), ("-f", "image2pipe"), ("-c:v", "mjpeg"),
                            ("-protocol_whitelist", "pipe"), ("-frames:v", "1")):
            self.assertEqual(cmd[cmd.index(flag)+1], value)

    def test_genre_survives_lyric_and_webp_companions(self):
        self.files = {"Demo.webp": PermissionError(), "Demo.webP": b"bad", "Demo.WeBp": b"RIFF0123WEBP",
                      "Demo.lrc": b"[00:01]sample"}
        result = art.enrich(art.Art(genre="Ambient"), "Demo")
        self.assertEqual(result.genre, "Ambient")
        self.assertIs(result.cover, self.rgb)
        self.assertEqual(result.lyrics, ((1., "sample"),))
        self.assertIn("webp", self.decode.call_args.args[1])

    def test_embedded_first_and_no_guessing_from_artist_or_nearby_name(self):
        saved = art.Art(title="title", artist="artist", lyrics=((0., "sample"),), cover=b"old")
        self.assertIs(art.enrich(saved, "Demo"), saved)
        self.folder.assert_not_called()
        self.files = {"Demo.lrc": b"[00:01]sample", "demo.jpg": b"\xff\xd8\xff",
                      "title.jpg": b"\xff\xd8\xff", "Demo.png": b"\x89PNG\r\n\x1a\n"}
        just_lyrics = art.enrich(art.Art(cover=b"old"), "Demo")
        self.assertEqual(just_lyrics, art.Art(cover=b"old", lyrics=((1., "sample"),)))
        self.decode.assert_not_called()
        self.pinned.reset_mock()
        result = art.enrich(art.Art(title="title", lyrics=saved.lyrics), "Demo")
        self.assertIs(result.lyrics, saved.lyrics)
        self.assertTrue(all(not c.args[2].lower().endswith(".lrc") for c in self.pinned.call_args_list))
        self.assertIn("png", self.decode.call_args.args[1])

    def test_unsafe_titles_and_cancellation_never_open_the_inbox(self):
        original = art.Art(title="unchanged")
        for name in ("", None, "../a", ".hidden", "/etc/x", "a\\b", "a\x00b", "a\u202eb",
                     "a:b", "x"*237, "a／b", "a ", "private://file"):
            self.assertIs(art.enrich(original, name), original)
        self.assertIs(art.enrich(original, "demo", lambda: True), original)
        self.folder.assert_not_called()

    def test_borrowed_picture_checks_extension_magic_size_and_cancellation(self):
        self.read.return_value = b"\xff\xd8\xffimage"
        for fd, ext in ((1, "jpg"), (6, "png"), (6, "mp3"), (6, "../jpg"), ("path", "jpg")):
            self.assertEqual(art.picture(fd, ext), b"")
        self.assertEqual(art.picture(6, ".JPG", lambda: True), b"")
        self.checked.side_effect = ValueError
        self.assertEqual(art.picture(6, "jpeg"), b"")
        self.decode.assert_not_called()
        self.checked.side_effect = None
        self.assertIs(art.picture(6, ".JPG"), self.rgb)
        self.assertEqual(self.decode.call_args.args[0], 6)
        self.decode.return_value = self.rgb + b"x"
        self.assertEqual(art.picture(6, "jpeg"), b"")

    def test_invalid_sidecars_do_not_block_or_discard_other_metadata(self):
        original = art.Art(artist="demo")
        self.files = {"demo.jpg": PermissionError(), "demo.jpeg": b"invalid"}
        for data in (b"[00:01]\xff", b"[00:01]\x00", b"x" * (inbox.MAX_LRC_BYTES+1)):
            self.files["demo.lrc"] = data
            self.assertIs(art.enrich(original, "demo"), original)
        self.decode.assert_not_called()
        self.files.update({"demo.lrc": b"[00:01]sample", "demo.jpg": b"\xff\xd8\xff"})
        for failure in (OSError("private"), b"short"):
            self.decode.side_effect = [failure]
            self.assertEqual(art.enrich(original, "demo"), art.Art(artist="demo", lyrics=((1., "sample"),)))
        self.decode.side_effect = None
        self.assertIs(art.enrich(original, "demo", lambda: self.decode.call_count > 2), original)


class Extraction(unittest.TestCase):
    def test_prefer_front_cover_over_back_or_icon_without_extra_decode(self):
        images = [dict(PICTURE, index=1, tags={"comment": "Cover (back)"}),
                  dict(PICTURE, index=2, tags={"title": "icon"}),
                  dict(PICTURE, index=3, tags={"COMMENT": "Cover (front)"}, width=512, height=512),
                  dict(PICTURE, index=4, tags={"title": "front"}, width=24, height=24)]
        audio = dict(codec_type="audio", tags={"GENRE": "  Ambient  Pop  ", "artist": "演示者"})
        for streams in (images, images[::-1]):
            with patch.object(art, "_run", side_effect=[probe({}, [audio, *streams]), b""]) as run:
                tags = art.extract(9, "mp3")
            self.assertEqual((tags.artist, tags.genre), ("演示者", "Ambient Pop"))
            self.assertEqual(run.call_count, 2)
            cmd = run.call_args.args[1]
            self.assertEqual(cmd[cmd.index("-map")+1], "0:3")

    def test_invalid_tags_fall_back_without_exposing_protocols(self):
        tags = {"artist": "https:\u200b//private", "album_artist": "云舟",
                "genre": "data:image", "STYLE": "风格" * 80}
        with patch.object(art, "_run", return_value=probe(tags)):
            self.assertEqual(art.extract(7, "flac"), art.Art(artist="云舟", genre="风格" * 40))

    @unittest.skipUnless(hasattr(os, "memfd_create") and os.path.isdir("/proc/self/fd"), "Linux memfd")
    def test_picture_borrows_only_readonly_memfd_and_preserves_position(self):
        rgb = bytes(art.SIZE * art.SIZE * 3)
        with os.fdopen(os.memfd_create("test-cover"), "w+b") as writable, \
             patch.object(art, "_run", return_value=rgb) as decode:
            writable.write(b"\x89PNG\r\n\x1a\n")
            writable.flush()
            self.assertEqual(art.picture(writable.fileno(), "png"), b"")
            decode.assert_not_called()
            with open(f"/proc/self/fd/{writable.fileno()}", "rb", buffering=0) as reader:
                reader.seek(5)
                self.assertIs(art.picture(reader.fileno(), "png"), rgb)
                self.assertEqual(reader.tell(), 5)
                writable.truncate(art._MAX_PICTURE + 1)
                self.assertEqual(art.picture(reader.fileno(), "png"), b"")
            decode.assert_called_once()

    def test_only_attached_image_with_safe_dimensions_and_exact_output(self):
        rgb = bytes(art.SIZE * art.SIZE * 3)
        audio = dict(codec_type="audio", tags={"ARTIST": "测试者", "lyrics-eng": "[00:01.25]示例"})
        meta = probe({"TITLE": "标题"}, [audio, dict(PICTURE, disposition={}), PICTURE])
        with patch.object(art, "_run", side_effect=[meta, rgb]) as run:
            result = art.extract(9, "mp3")
        self.assertEqual((result.title, result.artist, result.lyrics), ("标题", "测试者", ((1.25, "示例"),)))
        self.assertIs(result.cover, rgb)
        self.assertNotIn("示例", repr(result))
        self.assertLess(len(repr(result)), 100)
        self.assertEqual(run.call_count, 2)
        decoder = run.call_args.args[1]
        self.assertEqual(decoder[decoder.index("-map")+1], "0:2")
        self.assertEqual(decoder[decoder.index("-pix_fmt")+1], "rgb24")
        self.assertEqual(decoder[decoder.index("-frames:v")+1], "1")

    def test_no_decoder_for_missing_ordinary_invalid_or_huge_video(self):
        for fields in (dict(disposition={}), dict(codec_name="h264"), dict(width=0),
                       dict(index="2,0"), dict(width=5000, height=5000)):
            with patch.object(art, "_run", return_value=probe({}, [dict(PICTURE, **fields)])) as run:
                self.assertEqual(art.extract(9, "m4a"), art.Art())
                run.assert_called_once()
        with patch.object(art, "_run", return_value=probe(
                {"title": "https://private.invalid/secret", "ALBUM_ARTIST": "演示", "LYRICS": "无时间"})):
            self.assertEqual(art.extract(9, "ogg"), art.Art(artist="演示"))

    def test_missing_or_broken_cover_keeps_verified_tags(self):
        meta = probe({"title": "测试", "LRC": "[00:00]演示"}, [PICTURE])
        for bad in (OSError("private"), b"short", bytes(art.SIZE * art.SIZE * 3 + 1)):
            with patch.object(art, "_run", side_effect=[meta, bad]):
                self.assertEqual(art.extract(5, "flac"), art.Art(title="测试", lyrics=((0., "演示"),)))

    def test_bad_input_errors_and_cancellation_never_start_decode(self):
        with patch.object(art.subprocess, "Popen") as popen:
            for fd, ext in ((-1, "mp3"), (2, "wav"), ("private", "mp3"), (4, "m3u")):
                self.assertEqual(art.extract(fd, ext), art.Art())
            self.assertEqual(art.extract(5, "aac", cancelled=lambda: True), art.Art())
            popen.assert_not_called()
        for raw in (b"", b"{", b"[]", b'{"format":{"tags":42}}', PermissionError("private")):
            with patch.object(art, "_run", side_effect=[raw]):
                self.assertEqual(art.extract(4, "opus"), art.Art())
        with patch.object(art, "_run", return_value=probe({}, [PICTURE])) as run:
            self.assertEqual(art.extract(4, "wav", cancelled=lambda: True), art.Art())
            run.assert_not_called()
            checks = iter((False, True))
            self.assertEqual(art.extract(4, "mp3", cancelled=lambda: next(checks)), art.Art())
            run.assert_called_once()

    def test_both_helpers_restricted_to_fixed_pipe_and_container(self):
        for ext, fmt in (("m4a", "mov"), ("aac", "aac"), ("mp3", "mp3"), ("flac", "flac"),
                         ("opus", "ogg"), ("ogg", "ogg"), ("wav", "wav")):
            for picture, tool in ((None, "/usr/bin/ffprobe"), (2, "/usr/bin/ffmpeg")):
                cmd = art._command(ext, picture)
                self.assertLess(cmd.index("--net"), cmd.index("--reuid=mac"))
                self.assertLess(cmd.index("--reuid=mac"), cmd.index(tool))
                for flag in ("--clear-groups", "--no-new-privs", "--bounding-set=-all", "--core=0"):
                    self.assertIn(flag, cmd)
                self.assertEqual(cmd[cmd.index("-i")+1], "pipe:0")
                self.assertEqual(cmd[cmd.index("-protocol_whitelist")+1], "pipe")
                self.assertEqual(cmd[cmd.index("-f")+1], fmt)
                if fmt == "mov":
                    self.assertEqual(cmd[cmd.index("-enable_drefs")+1], "0")

    def test_bounded_output_and_stop_terminate_the_child(self):
        for cancelled in (lambda: False, Mock(side_effect=[False, True])):
            proc = MagicMock()
            proc.__enter__.return_value = proc
            proc.poll.return_value = None
            proc.stdout.fileno.return_value = 11
            with patch.object(art, "_reader") as reader, \
                    patch.object(art.subprocess, "Popen", return_value=proc) as spawn, \
                    patch.object(art.select, "select", return_value=([11], [], [])), \
                    patch.object(art.os, "read", return_value=b"too much"):
                self.assertEqual(art._run(7, ["fake"], 5, cancelled), b"")
                proc.kill.assert_called_once()
                self.assertIs(spawn.call_args.kwargs["stdin"], reader.return_value.__enter__.return_value)
                self.assertTrue(spawn.call_args.kwargs["close_fds"])
                self.assertEqual(spawn.call_args.kwargs["stderr"], art.subprocess.DEVNULL)

    @unittest.skipUnless(hasattr(os, "O_PATH") and os.path.isdir("/proc/self/fd"), "Linux descriptors")
    def test_fd_reopen_leaves_original_playback_offset_alone(self):
        with tempfile.TemporaryFile() as tmp:
            tmp.write(b"0123456789")
            tmp.flush()
            with self.assertRaises(ValueError):
                art._reader(tmp.fileno())
            with open(f"/proc/self/fd/{tmp.fileno()}", "rb", buffering=0) as playing:
                playing.seek(6)
                with art._reader(playing.fileno()) as reader:
                    self.assertEqual(reader.read(2), b"01")
                self.assertEqual(playing.tell(), 6)


@unittest.skipUnless(hasattr(os, "memfd_create") and os.getuid() == 0
                     and os.path.isfile("/usr/bin/ffmpeg"), "device FFmpeg sandbox")
class RealArtwork(unittest.TestCase):
    def test_generated_silence_with_front_cover_and_genre(self):
        import pwd
        try:
            pwd.getpwnam("mac")
        except KeyError:
            self.skipTest("mac service account")
        # FFmpeg and ffprobe must be the same distribution: older demuxers
        # enumerate multiple MP3 picture attachments in reverse order.
        prefix = art._command("mp3", 1)
        prefix = prefix[:prefix.index("/usr/bin/ffmpeg")]
        # MP3 and M4A muxers need seekable output to finalize tags. Generate
        # under the same unprivileged account, never a user-visible path.
        generate = """
import pathlib, subprocess, sys, tempfile
with tempfile.TemporaryDirectory() as folder:
    path = pathlib.Path(folder) / ("silence." + sys.argv[1])
    subprocess.run(["/usr/bin/ffmpeg", *sys.argv[2:], str(path)], check=True, timeout=4)
    sys.stdout.buffer.write(path.read_bytes())
"""
        for ext, codec in (("mp3", "libmp3lame"), ("flac", "flac"), ("m4a", "aac")):
            with self.subTest(ext=ext):
                # M4A cover atoms have no front/back designation. Supply one.
                images = ["blue"] if ext == "m4a" else ["red", "blue"]
                cmd = prefix + ["/usr/bin/python3", "-I", "-S", "-B", "-c", generate, ext,
                    "-nostdin", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
                ]
                for color in images:
                    cmd += ["-f", "lavfi", "-i", f"color={color}:s=64x64:d=0.04"]
                cmd += ["-map", "0:a", "-c:a", codec, "-c:v", "png", "-threads", "1",
                        "-filter_threads", "1", "-t", "0.5", "-metadata", "title=Demo",
                        "-metadata", "artist=Fixture", "-metadata", "genre=Ambient"]
                for n, color in enumerate(images):
                    kind = "front" if color == "blue" else "back"
                    cmd += ["-map", f"{n+1}:v", f"-disposition:v:{n}", "attached_pic",
                            f"-metadata:s:v:{n}", f"comment=Cover ({kind})"]
                data = subprocess.check_output(cmd, cwd="/", env=art._ENV, timeout=6)
                with os.fdopen(os.memfd_create("silent-art"), "wb") as mem:
                    mem.write(data)
                    mem.flush()
                    with open(f"/proc/self/fd/{mem.fileno()}", "rb", buffering=0) as fp:
                        fp.seek(7)
                        tags = art.extract(fp.fileno(), ext)
                        self.assertEqual(fp.tell(), 7)
                self.assertEqual((tags.title, tags.artist, tags.genre), ("Demo", "Fixture", "Ambient"))
                self.assertEqual(len(tags.cover), art.SIZE * art.SIZE * 3)
                r, g, b = tags.cover[:3]
                self.assertTrue(b > 220 and r < 40 and g < 40, (r, g, b))


if __name__ == "__main__":
    unittest.main()
