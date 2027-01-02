"""Exercise the cinema queue offline, without Slint, a player or a sound device."""
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cinema_app as app


ALBUM = dict(title="示例剧", url="https://tv.cctv.com/2026/01/02/VIDA12345678.shtml",
             id="VIDA12345678", has_more=True)
EPISODE = dict(title="第 1 集", url="https://tv.cctv.com/2026/01/02/VIDE12345678.shtml",
               id="VIDE12345678", guid="12345678" * 4, has_more=True)
STREAM = "https://newcntv.qcloudcdn.com/videos/test.m3u8"


class HallTests(unittest.TestCase):
    def setUp(self):
        self.search = self.enterContext(patch.object(app.source, "search", return_value=[ALBUM]))
        self.episodes = self.enterContext(patch.object(app.source, "episodes", return_value=[EPISODE]))
        self.resolve = self.enterContext(patch.object(app.source, "play_url", return_value=STREAM))
        self.audio = self.enterContext(patch.object(app.bt_audio, "playback_device", return_value="default"))
        self.qr = self.enterContext(patch.object(app.subprocess, "run", return_value=SimpleNamespace(stdout=b"QR")))
        self.posters = self.enterContext(patch.object(app, "_posters"))
        self.enterContext(patch.object(app, "_lookup", self.enterContext(ThreadPoolExecutor(2))))
        self.out = Queue()
        self.ui = SimpleNamespace(film_scan=False, film_open=False, film_busy=False, film_keyword="",
                                  _delete_text=Mock(), _warm_ime=Mock(), _launch_feed=Mock())
        self.hall = app.Hall(self.out, SimpleNamespace(ListModel=list, Image=object),
                             SimpleNamespace(Film=SimpleNamespace))
        self.hall._image = Mock(return_value=object())

    def dispatch(self):
        event = self.out.get(timeout=3)
        self.assertEqual(event[0], "cinema")
        self.hall.event(self.ui, event)
        self.assertFalse(self.ui.film_busy)

    def act(self, name, index=0):
        self.hall.action(self.ui, name, index)
        if self.ui.film_busy:
            self.dispatch()

    def test_search_and_episode_paging_return_to_same_shelf(self):
        self.act("enter")
        self.act("doc")
        self.act("search")
        self.ui._delete_text.assert_called_once_with("film_query", clear=True)
        self.ui._warm_ime.assert_called_once()
        self.assertTrue(self.ui.film_typing)
        # main.film_action submits the completed IME query to Hall.start.
        self.ui.film_typing = False
        self.hall.start(self.ui, ("doc", "示例剧", 1))
        self.dispatch()
        self.act("page", 1)
        self.search.assert_called_with("示例剧", 2, "doc")
        self.act("open")
        self.episodes.assert_called_once_with(ALBUM, 1)
        self.assertEqual(self.ui.film_album, ALBUM["title"])
        self.act("page", 1)
        self.episodes.assert_called_with(ALBUM, 2)
        self.act("back")
        self.search.assert_called_with("示例剧", 2, "doc")
        self.assertEqual((self.ui.film_album, self.ui.film_keyword, self.ui.film_page), ("", "示例剧", 2))
        self.act("back")
        self.assertFalse(self.ui.film_open)
        self.assertFalse(self.ui.films)

    def test_replacing_lookup_discards_already_queued_result(self):
        self.hall.action(self.ui, "enter", 0)
        stale = self.out.get(timeout=3)
        self.search.return_value = [dict(ALBUM, title="新片")]
        self.hall.action(self.ui, "movie", 0)
        self.assertTrue(stale[1].is_set())
        self.hall.event(self.ui, stale)
        self.assertTrue(self.ui.film_busy)
        self.assertFalse(self.hall.rows)
        self.dispatch()
        self.assertEqual(self.ui.films[0].title, "新片")

    def test_back_cancels_play_even_when_resolution_is_in_progress(self):
        self.act("enter")
        self.act("open")
        started, release = threading.Event(), threading.Event()

        def resolve(row):
            started.set()
            release.wait(timeout=3)
            return STREAM

        self.resolve.side_effect = resolve
        # Join the worker before asserting that it did not post a late event.
        with ThreadPoolExecutor(1) as worker, patch.object(app, "_lookup", worker):
            try:
                self.hall.action(self.ui, "open", 0)
                self.assertTrue(started.wait(timeout=2))
                self.hall.action(self.ui, "open", 0)
                self.hall.action(self.ui, "back", 0)
                self.assertFalse(self.ui.film_busy)
                self.assertTrue(self.ui.film_open)
            finally:
                release.set()
        self.resolve.assert_called_once_with(EPISODE)
        self.assertTrue(self.out.empty())
        self.ui._launch_feed.assert_not_called()

    def test_blocked_episode_allows_only_official_page_qr(self):
        self.episodes.return_value = [dict(EPISODE, blocked="请在央视网查看播放权限")]
        self.act("enter")
        self.act("open")
        self.act("open")
        self.assertIn("权限", self.ui.film_status)
        self.audio.assert_not_called()
        self.resolve.assert_not_called()
        self.act("qr")
        self.assertEqual(self.qr.call_args.kwargs["input"], EPISODE["url"].encode())
        self.hall._image.assert_called_once_with(b"QR")
        self.assertTrue(self.ui.film_scan)
        self.act("back")
        self.assertFalse(self.ui.film_scan)
        self.assertEqual(self.ui.film_album, ALBUM["title"])
        self.hall.start(self.ui, ("qr", "https://example.org/other", 0))
        self.dispatch()
        self.qr.assert_called_once()
        self.assertFalse(self.ui.film_scan)
        self.ui._launch_feed.assert_not_called()

    def test_missing_audio_invalid_stream_and_resolver_error_do_not_launch(self):
        self.act("enter")
        self.act("open")
        self.audio.return_value = "null"
        self.act("open")
        self.assertIn("耳机", self.ui.film_status)
        self.resolve.assert_not_called()
        self.audio.return_value = "default"
        self.resolve.side_effect = [None, "https://example.org/private.m3u8", OSError("private")]
        for _ in range(3):
            self.act("open")
            self.assertIn("扫码", self.ui.film_status)
            self.assertNotIn("private", self.ui.film_status)
        self.ui._launch_feed.assert_not_called()

    def test_play_and_return_preserve_episode_page_and_resolve_fresh_stream(self):
        second = dict(EPISODE, title="第 8 集", id="VIDE23456789", guid="23456789" * 4,
                      url=EPISODE["url"].replace("12345678", "23456789"))
        self.episodes.return_value = [EPISODE, second]
        self.act("enter")
        self.act("open")
        self.act("page", 1)
        self.act("open", 1)
        self.audio.assert_called_once_with(recover=True)
        self.resolve.assert_called_once_with(second)
        self.ui._launch_feed.assert_called_once_with(dict(source="cinema", mode="cinema", album=ALBUM,
            shelf=("tv", "", 1), items=[EPISODE, second], index=1, page=2, url=STREAM))
        # The player's return file holds metadata only. It has no resolved URL.
        state = dict(shelf=["tv", "", 1], album=ALBUM, items=[EPISODE, second], page=2, index=1, error="播放中断")
        self.hall = app.Hall(self.out, self.hall.slint, self.hall.module)
        self.hall.restore(self.ui, state)
        self.assertEqual(self.ui.film_cursor, 1)
        self.assertEqual((self.ui.film_album, self.ui.film_page, self.ui.film_status), ("示例剧", 2, "播放中断"))
        self.assertEqual(self.ui.films[1].title, second["title"])
        self.resolve.return_value = STREAM.replace("test", "fresh")
        self.act("open", 1)
        self.assertEqual(self.ui._launch_feed.call_args.args[0]["url"], self.resolve.return_value)
        self.assertEqual(self.resolve.call_count, 2)

    def test_error_does_not_replace_shelf_and_retry_uses_same_request(self):
        self.act("enter")
        self.search.side_effect = [OSError("private"), [dict(ALBUM, title="恢复")]]
        self.act("page", 1)
        self.assertNotIn("private", self.ui.film_status)
        self.assertEqual((self.ui.film_page, self.ui.films[0].title), (1, ALBUM["title"]))
        self.act("retry")
        self.search.assert_called_with("", 2, "tv")
        self.assertEqual((self.ui.film_page, self.ui.films[0].title), (2, "恢复"))

    def test_episode_number_comes_first_on_the_tv_card_only(self):
        title = "《示例剧》（修复版） 第12集 山谷"
        self.episodes.return_value = [dict(EPISODE, title=title)]
        self.act("enter")
        self.act("open")
        self.assertEqual(self.ui.films[0].title, "第12集 山谷")
        self.assertEqual(self.hall.rows[0]["title"], title)

    def test_pending_and_late_posters_are_dropped_on_page_change(self):
        pic = "https://p4.img.cctvpic.com/photoAlbum/example.jpg"
        self.search.return_value = [dict(ALBUM, pic=pic), dict(ALBUM, pic=pic)]
        self.act("enter")
        self.posters.submit.assert_called_once()
        token = self.hall.pictures
        event = ("cinema", token, "poster", (pic, b"unused"))
        self.hall.event(self.ui, event)
        self.assertTrue(self.hall.pending)
        self.act("page", 1)
        self.assertTrue(token.is_set())
        self.hall.event(self.ui, event)
        self.hall.decode_one(self.ui)
        self.hall._image.assert_not_called()
        self.assertFalse(self.ui.films[0].ready)
