"""Synthetic personal playlists only. No script engine, real store or network."""
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import lx_personal as lx
import music_library
import music_online
from lx_store import Item
from music_art import Art
from music_library import Track


SOURCE = Item("a"*32, "测试", "1", "", "", "// fixture", "", ("local",), True)
TRACKS = (Track("甲 - 样本", "https://nas.invalid/one.mp3", "mp3", "10.1.2.3"),
          Track("乙 - 片段", "https://nas.invalid/two%20b.ogg?sig=abc", "ogg", "10.1.2.3"))
TIMED = {"lyric": {"lyric": "[00:01.25]测试"}}


class Personal(unittest.TestCase):
    def setUp(self):
        self.store = Mock(path=Path(self.enterContext(tempfile.TemporaryDirectory())) / "fixture.json")
        self.run = Mock()
        self.enterContext(patch.multiple(lx, Store=Mock(return_value=self.store), run=self.run,
                                         _generation=None, _selected=None, _failures=0, _retry_at=0.))
        self.enterContext(patch.object(music_library, "_response", side_effect=AssertionError))
        self.clock = self.enterContext(patch.object(lx, "time")).monotonic
        self.clock.return_value = 100.
        self.stopped = False
        self.publish(SOURCE)

    def publish(self, value):
        self.store.active.return_value = value
        tmp = self.store.path.with_suffix(".tmp")
        tmp.write_bytes(b"fixture")
        tmp.replace(self.store.path)

    def cancelled(self):
        return self.stopped

    def test_active_reloads_only_after_atomic_update_disable_or_removal(self):
        self.assertIs(lx.active(), SOURCE)
        self.assertIs(lx.active(), SOURCE)
        self.store.active.assert_called_once()
        changed = replace(SOURCE, code="// changed")
        self.publish(changed)
        self.assertIs(lx.active(), changed)
        self.publish(None)
        self.assertIsNone(lx.active())
        self.assertEqual(lx.supplement(Art(), TRACKS[0], self.cancelled), Art())
        self.run.assert_not_called()
        self.publish(SOURCE)
        self.assertIs(lx.active(), SOURCE)
        self.store.path.unlink()
        self.assertIsNone(lx.active())

    def test_match_returns_only_current_index_including_exact_query(self):
        self.run.return_value = "https://NAS.invalid:443/two b.ogg?sig=abc"
        self.assertEqual(lx.match(SOURCE, "片段", "乙", TRACKS, self.cancelled), 1)
        _, event, binding, _ = self.run.call_args.args
        self.assertIs(binding, TRACKS[0])
        self.assertEqual(event["action"], "musicUrl")
        self.assertNotIn("sig=", str(event))
        for bad in ("https://nas.invalid/two%20b.ogg?sig=changed", "https://nas.invalid/other.mp3",
                    "https://elsewhere.invalid/one.mp3", "file:///one.mp3", None, {"url": TRACKS[0].url}):
            self.run.return_value = bad
            with self.assertRaises(lx.ScriptError):
                lx.match(SOURCE, "样本", "甲", TRACKS, self.cancelled)

    def test_missing_source_or_unbound_track_never_runs(self):
        for item, tracks in ((None, TRACKS), (replace(SOURCE, platforms=()), TRACKS),
                             (SOURCE, ()), (SOURCE, (replace(TRACKS[0], _ip=""),))):
            with self.assertRaises(lx.ScriptError):
                lx.match(item, "样本", "甲", tracks, self.cancelled)
        self.run.assert_not_called()

    def test_only_missing_timed_lyrics_are_added_without_a_picture_request(self):
        self.run.return_value = TIMED
        original = Art(cover=b"embedded")
        enriched = lx.supplement(original, TRACKS[0], self.cancelled)
        self.assertEqual(enriched, replace(original, lyrics=((1.25, "测试"),)))
        _, event, binding, _ = self.run.call_args.args
        self.assertEqual(event["actions"], ["lyric"])
        self.assertEqual(event["info"]["musicInfo"]["singer"], "甲")
        self.assertIs(binding, TRACKS[0])
        self.assertIs(lx.supplement(enriched, TRACKS[0], self.cancelled), enriched)
        self.run.assert_called_once()
        self.run.return_value = {"lyric": {"lyric": "没有时标"}}
        local = replace(TRACKS[0], _ip="")
        self.assertEqual(lx.supplement(Art(), local, self.cancelled), Art())
        self.assertIsNone(self.run.call_args.args[2])
        self.assertEqual(self.run.call_args.args[1]["actions"], ["lyric"])

    def test_same_source_uses_sanitized_music_url_info_and_ignores_old_source(self):
        base = music_library.web_url("https://nas.invalid/files/lib.json?key=private")
        data = dict(title="测试", artist="甲 - 乙", id=123, album="专辑", seconds=64,
                    ext="wav", filePath="/private/file", token="private")
        track, = music_online._json_tracks([data], base, "10.1.2.3", SOURCE)
        self.run.return_value = TIMED
        self.assertTrue(lx.supplement(Art(), track, self.cancelled).lyrics)
        _, event, binding, _ = self.run.call_args.args
        self.assertEqual(event["actions"], ["lyric", "pic"])
        self.assertIs(binding, track)
        self.assertEqual(event["info"], track.request()["info"])
        self.assertIsNone(event["info"]["type"])
        info = event["info"]["musicInfo"]
        self.assertEqual(info["interval"], "01:04")
        self.assertEqual(info["meta"], dict(songId=123, albumName="专辑", ext="wav"))
        self.assertNotIn("private", str(event))
        self.assertNotIn("nas.invalid", str(event))
        self.publish(replace(SOURCE, code="// other"))
        original = Art()
        self.assertIs(lx.supplement(original, track, self.cancelled), original)
        self.run.assert_called_once()

    def test_folder_script_stays_offline_and_never_receives_other_platform_ids(self):
        item = replace(SOURCE, platforms=("local", "kw"), folder=True)
        self.publish(item)
        track = music_online.Deferred("甲 - 样本", "wav", TRACKS[0].url, "10.1.2.3",
                                      item, "kw", "sensitive-id", "128k")
        self.run.return_value = dict(TIMED, pic="https://nas.invalid/picture.jpg")
        with patch.object(lx, "_picture", side_effect=AssertionError) as picture:
            self.assertTrue(lx.supplement(Art(), track, self.cancelled).lyrics)
            self.assertTrue(lx.supplement(Art(), TRACKS[0], self.cancelled).lyrics)
            picture.assert_not_called()
        for call in self.run.call_args_list:
            _, event, binding, _ = call.args
            self.assertIsNone(binding)
            self.assertEqual(event["actions"], ["lyric"])
            self.assertIsNone(event["info"]["type"])
            self.assertEqual(event["info"]["musicInfo"]["meta"], {})
            self.assertNotIn("sensitive-id", str(event))

    def test_empty_invalid_and_rejected_outputs_share_backoff(self):
        original = Art()
        self.run.side_effect = [{}, None, {"lyric": {"lyric": "没有时标"}}, TIMED]
        for _ in range(5):
            self.assertIs(lx.supplement(original, TRACKS[0], self.cancelled), original)
        self.assertEqual(self.run.call_count, 3)
        self.clock.return_value += 120
        self.assertTrue(lx.supplement(original, TRACKS[0], self.cancelled).lyrics)
        self.assertEqual((lx._failures, lx._retry_at), (0, 0.))

    def test_failed_cover_preserves_usable_lyrics_and_clears_backoff(self):
        self.run.side_effect = [{}, {}, dict(TIMED, pic="https://nas.invalid/picture.jpg"), TIMED]
        with patch.object(music_library, "artwork", side_effect=music_library.LibraryError("test")):
            for i in range(4):
                art = lx.supplement(Art(), TRACKS[0], self.cancelled)
                self.assertEqual(bool(art.lyrics), i >= 2)
        self.assertEqual(self.run.call_count, 4)
        self.assertEqual(lx._failures, 0)

    def test_disable_during_lyrics_discards_reply(self):
        def disable(*args):
            self.publish(None)
            return TIMED
        self.run.side_effect = disable
        original = Art(cover=b"embedded")
        self.assertIs(lx.supplement(original, TRACKS[0], self.cancelled), original)
        self.assertIsNone(lx.active())

    def test_match_discards_result_if_cancelled_during_run(self):
        def stop(*args):
            self.stopped = True
            return TRACKS[0].url
        self.run.side_effect = stop
        with self.assertRaises(lx.ScriptError):
            lx.match(SOURCE, "样本", "甲", TRACKS, self.cancelled)

    def test_cancelled_picture_does_not_publish_stale_lyrics(self):
        def stop(*args):
            self.stopped = True
            return b""
        original = Art()
        self.run.return_value = dict(TIMED, pic="https://nas.invalid/picture.jpg")
        with patch.object(lx, "_picture", side_effect=stop):
            self.assertEqual(lx.supplement(original, TRACKS[0], self.cancelled), original)
        self.assertEqual(lx.supplement(original, TRACKS[0], self.cancelled), original)
        self.assertEqual(lx._failures, 0)
        self.run.assert_called_once()

    def test_three_failures_back_off_until_timeout_or_source_update(self):
        original = Art(cover=b"existing")
        self.run.side_effect = lx.ScriptError("模拟异常")
        for _ in range(4):
            self.assertIs(lx.supplement(original, TRACKS[0], self.cancelled), original)
        self.clock.return_value += 119
        lx.supplement(original, TRACKS[0], self.cancelled)
        self.assertEqual(self.run.call_count, 3)
        self.clock.return_value += 2
        lx.supplement(original, TRACKS[0], self.cancelled)
        self.assertEqual(self.run.call_count, 4)
        changed = replace(SOURCE, code="// replacement")
        self.publish(changed)
        self.run.side_effect, self.run.return_value = None, TIMED
        self.assertTrue(lx.supplement(original, TRACKS[0], self.cancelled).lyrics)
        self.assertEqual(self.run.call_args.args[0], changed.code)

    def test_success_interrupts_failure_streak_and_picture_preserves_lyrics(self):
        original = Art(lyrics=((2., "保留"),))
        fail = lx.ScriptError("模拟异常")
        ok = {"pic": "https://nas.invalid/picture.jpg", **TIMED}
        self.run.side_effect = [fail, fail, ok, fail, fail, ok]
        with patch.object(lx, "_picture", return_value=b"cover") as fetch:
            for i in range(6):
                expected = replace(original, cover=b"cover") if i % 3 == 2 else original
                self.assertEqual(lx.supplement(original, TRACKS[0], self.cancelled), expected)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(self.run.call_args.args[1]["actions"], ["pic"])
        self.assertIs(fetch.call_args.args[1], TRACKS[0])

    def test_empty_picture_uses_fixed_origin_and_counts_as_failure(self):
        self.run.return_value = {"pic": "https://nas.invalid/picture.jpg"}
        original = Art(lyrics=((2., "保留"),))
        with patch.object(music_library, "artwork", return_value=(b"", "")) as fetch:
            for _ in range(4):
                self.assertIs(lx.supplement(original, TRACKS[0], self.cancelled), original)
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(fetch.call_args.kwargs["library_url"], TRACKS[0].url)
        self.assertEqual(fetch.call_args.kwargs["pinned"], TRACKS[0]._ip)


if __name__ == "__main__":
    unittest.main()
