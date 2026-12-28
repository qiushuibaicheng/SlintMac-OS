"""In-memory protocol replay. No Slint, subprocess, network, or evdev access."""
from concurrent.futures import Future, ThreadPoolExecutor
from http.client import HTTPException
import json
import sys
import threading
import unittest
from unittest.mock import Mock, call, patch

import feed_session as feed


def complete(fn, *args, **kwargs):
    future = Future()
    try:
        future.set_result(fn(*args, **kwargs))
    except Exception as exc:
        future.set_exception(exc)
    return future


def url(vid):
    return f"https://media.invalid/{vid}.mp4"


def dash(vid):
    return url(vid + "-video") + "\t" + url(vid + "-audio")


def rows(*ids):
    return [{"bvid": vid, "cid": "cid-" + vid} for vid in ids]


def info(*ids, index=0, page=1, mode="feed", keyword=""):
    return dict(source="bili", items=rows(*ids), page=page, index=index,
                mode=mode, keyword=keyword, url=url(ids[index]))


class TestFeedSession(unittest.TestCase):
    def setUp(self):
        self.bili, self.dy = Mock(), Mock()
        self.bili.fetch_bili_play_url.side_effect = lambda vid, cid: url(vid)
        self.bili.fetch_bili_search.return_value = []
        self.bili.fetch_bili_popular.return_value = []
        self.dy.discover.return_value = []
        self.dy.resolve.side_effect = url
        self.lines = []
        self.read = Mock(return_value="[]")
        for mocked in (
            patch.object(feed._POOL, "submit", side_effect=complete),
            patch.dict(sys.modules, bili_source=self.bili, douyin_source=self.dy),
            patch.object(feed.Path, "read_text", autospec=True, side_effect=self.read),
            patch("builtins.print"),
        ):
            mocked.start()
            self.addCleanup(mocked.stop)

    def start(self, data):
        session = feed.Session(feed.Playlist(data), self.lines.append)
        session.start()
        self.addCleanup(session.close)
        return session

    def test_start_overlaps_next_url_and_never_warms_two_decoders(self):
        s = self.start(info("A", "B", "C", "D", "E"))

        def pump(proc, fd, wake):
            self.assertEqual(self.bili.fetch_bili_play_url.call_args_list, [call("B", "cid-B")])
            self.assertEqual(self.lines, ["play 1 0 0 " + url("A")])
            s.event("playing 1")
            s.resolve()
            self.assertEqual(self.lines[-1], "warm 2 1 0 " + url("B"))
            self.assertEqual(self.bili.fetch_bili_play_url.call_args_list,
                             [call("B", "cid-B"), call("C", "cid-C")])
            for _ in range(5):
                s.resolve()
            self.assertEqual(len(self.lines), 2)
            s.input("next")  # B is still preparing. Promote its existing serial.
            s.input("next")  # Queued C reuses N+2's address after playing B.
            self.assertEqual(self.lines[-1], "play 2 1 0 " + url("B"))
            s.event("ready 2")
            s.event("playing 2")
            s.resolve()
            self.assertEqual(self.lines[-1], "play 3 1 0 " + url("C"))
            self.assertEqual(s.front.vid, "B")
            self.assertEqual([c.args[0] for c in self.bili.fetch_bili_play_url.call_args_list], list("BCD"))

        with patch.object(s, "_pump", side_effect=pump):
            s.run(None, 0)

    def test_peek_follows_play_and_warm_once_then_promotes_by_full_url(self):
        self.bili.fetch_bili_play_url.side_effect = lambda vid, cid: dash(vid)
        s = self.start(info("A", "B", "C", "D"))

        def pump(proc, fd, wake):
            self.assertEqual(self.lines, ["play 1 0 0 " + url("A"), "peek 2 1 0 " + dash("B")])
            self.assertIsNone(s.warm)
            s.event("playing 1")
            s.resolve()
            self.assertEqual(self.lines[-2:], ["warm 2 1 0 " + dash("B"), "peek 3 1 0 " + dash("C")])
            for _ in range(8):
                s.resolve()
            s.input("next")
            s.input("next")
            s.event("playing 2")
            s.resolve()
            self.assertEqual(self.lines[-2:], ["play 3 1 0 " + dash("C"), "peek 4 1 0 " + dash("D")])
            self.assertEqual([line for line in self.lines if line.startswith("peek ")],
                             [f"peek {i} 1 0 " + dash(k) for i, k in enumerate("BCD", 2)])
            self.assertEqual(s.front.vid, "B")
            self.assertIsNone(s.warm)

        with patch.object(s, "_pump", side_effect=pump):
            s.run(None, 0)

    def test_late_peek_completion_wakes_loop_and_reverse_drops_cancelled_result(self):
        s = self.start(info("A", "B", "C", "D", index=1))
        ahead, late = Future(), Future()
        late.set_running_or_notify_cancel()

        def pump(proc, fd, wake):
            wake.settimeout(1)
            ahead.set_result(feed.Entry(1, 2, s.front.rows, dash("C"), fetched=feed.time.monotonic()))
            self.assertTrue(wake.recv(1))
            self.assertEqual(len(self.lines), 1)  # Callback never writes player commands.
            s.resolve()
            self.assertEqual(self.lines[-1], "peek 2 1 0 " + dash("C"))
            s.event("playing 1")
            s.resolve()
            old = s.ahead
            s.input("prev")
            s.resolve()
            self.assertTrue(old.stop.is_set())
            self.assertEqual(self.lines[-1], "play 3 -1 0 " + url("A"))
            late.set_result(feed.Entry(1, 3, s.front.rows, dash("D"), fetched=feed.time.monotonic()))
            self.assertTrue(wake.recv(1))
            s.resolve()
            self.assertEqual([x for x in self.lines if x.startswith("peek ")], ["peek 2 1 0 " + dash("C")])
            self.assertEqual(s.target.vid, "A")

        jobs = iter((ahead, late))
        def submit(fn, *args):
            future = next(jobs, None)
            return future if future is not None else complete(fn, *args)

        with patch.object(feed._POOL, "submit", side_effect=submit), patch.object(s, "_pump", side_effect=pump):
            s.run(None, 0)

    def test_mid_page_entry_can_reverse_without_another_address_lookup(self):
        self.bili.fetch_bili_play_url.side_effect=lambda vid,cid:dash(vid)
        data=info("A","B","C","D","E",index=2)
        data["url"]=dash("C")
        s=self.start(data)
        def pump(*args):
            self.assertEqual([c.args[0] for c in self.bili.fetch_bili_play_url.call_args_list],["D","B"])
            s.event("playing 1")
            s.resolve()
            s.input("prev")
            s.resolve()
            self.assertEqual(s.target.vid,"B")
            s.event(f"playing {s.target.serial}")
            s.resolve()
            self.assertEqual(s.warm.vid,"C")
            self.assertTrue(self.lines[-1].endswith(dash("A")))
            self.assertTrue(self.lines[-1].startswith("peek "))
            s.input("prev")
            s.resolve()
            self.assertEqual(s.target.vid,"A")
            self.assertEqual(sum(c.args[0]=="B" for c in self.bili.fetch_bili_play_url.call_args_list),1)
        with patch.object(s,"_pump",side_effect=pump):
            s.run(None,0)

    def test_recommendation_crossing_prepared_two_cards_early_once(self):
        self.bili.fetch_bili_play_url.side_effect=lambda vid,cid:dash(vid)
        account=Mock()
        account.recommend.return_value=rows("D","E")
        data=info("A","B","C",mode="recommend")
        data["url"]=dash("A")
        s=self.start(data)
        def pump(*args):
            account.recommend.assert_called_once()
            self.assertEqual(s.front.page,1)
            for serial in (1,2,3):
                s.event(f"playing {serial}")
                s.resolve()
                s.input("next")
            self.assertEqual((s.target.page,s.target.vid),(2,"D"))
            account.recommend.assert_called_once()
        with patch.dict(sys.modules,bili_account=account),patch.object(s,"_pump",side_effect=pump):
            s.run(None,0)

    def test_no_peek_for_other_sources_mux_malformed_oversized_or_expired(self):
        now = feed.time.monotonic()
        for source, link, ts in (
            ("douyin", dash("B"), now), ("other", dash("B"), now), ("bili", url("B"), now),
            ("bili", dash("B") + "\nquit", now), ("bili", dash("B" * feed.PEEK_LIMIT), now),
            ("bili", dash("B"), now - feed.URL_TTL),
        ):
            with self.subTest(source=source, length=len(link), timestamp=ts):
                s = self.start(dict(info("A", "B"), source=source))
                result = feed.Entry(1, 1, s.front.rows, link, fetched=ts)
                with patch.object(feed._POOL, "submit", return_value=complete(lambda: result)):
                    s._plan(s.front)
                s.resolve()
                self.assertFalse(any(x.startswith("peek ") for x in self.lines))

    def test_expired_peek_is_never_promoted_with_old_address(self):
        with patch.object(feed.time, "monotonic", return_value=10) as clock:
            self.bili.fetch_bili_play_url.side_effect = [dash("B"), dash("C"), dash("C-fresh")]
            s = self.start(info("A", "B", "C"))
            s.event("playing 1")
            s.resolve()
            self.assertEqual(self.lines[-1], "peek 3 1 0 " + dash("C"))
            clock.return_value += feed.URL_TTL
            s.input("next")
            s.event("playing 2")
            s.resolve()
            s.resolve()
            self.assertEqual(self.lines[-1], "warm 3 1 0 " + dash("C-fresh"))

    def test_pipe_backpressure_discards_whole_peek_and_preserves_normal_writes(self):
        self.bili.fetch_bili_play_url.side_effect = lambda vid, cid: dash(vid)
        proc, touch = Mock(), Mock()
        proc.stdin.fileno.return_value = 9
        proc.stdin.write.side_effect = len
        proc.communicate.return_value = (b"", None)

        def pump(s, proc, fd, wake):
            s.resolve()
            s.event("playing 1")
            s.resolve()
            s.input("exit")

        with patch.object(feed.subprocess, "Popen") as popen, patch.object(feed.Session, "_pump", pump), \
             patch.object(feed.os, "set_blocking") as blocking, \
             patch.object(feed.os, "write", side_effect=BlockingIOError) as write:
            popen.return_value.__enter__.return_value = proc
            resume, ok = feed.play(info("A", "B"), ["fake"], {}, touch)
        self.assertTrue(ok)
        self.assertEqual(blocking.call_args_list, [call(9, False), call(9, True)])
        write.assert_called_once_with(9, ("peek 2 1 0 " + dash("B") + "\n").encode("ascii"))
        self.assertEqual([bytes(c.args[0]).decode("ascii") for c in proc.stdin.write.call_args_list],
                         ["play 1 0 0 " + url("A") + "\n", "warm 2 1 0 " + dash("B") + "\n", "quit\n"])

    def test_boundary_prefetch_uses_original_source_and_displays_only_committed_page(self):
        for mode in ("feed", "search", "recommend"):
            with self.subTest(mode=mode):
                self.bili.reset_mock()
                account = Mock()
                account.recommend.return_value = rows("C", "D")
                self.bili.fetch_bili_popular.return_value = rows("C", "D")
                self.bili.fetch_bili_search.return_value = rows("C", "D")
                keyword = "风景" if mode == "search" else ""
                data = info("A", "B", page=3, mode=mode, keyword=keyword)
                with patch.dict(sys.modules, bili_account=account):
                    s = self.start(data)
                    s.event("playing 1")
                    s.resolve()
                    if mode == "recommend":
                        account.recommend.assert_called_once_with(4, exclude={"A", "B"})
                        self.bili.fetch_bili_popular.assert_not_called()
                    elif mode == "search":
                        self.bili.fetch_bili_search.assert_called_once_with(keyword, 4)
                    else:
                        self.bili.fetch_bili_popular.assert_called_once_with(4)
                    self.assertEqual(s.ahead.future.result().vid, "C")
                    s.input("next")
                    s.event("playing 2")
                    s.resolve()
                    self.assertEqual(self.lines[-1], "warm 3 1 0 " + url("C"))
                    self.assertEqual(s.list.resume(s.front, "")["page"], 3)
                    s.input("next")
                    s.event("playing 3")
                    self.assertEqual(s.front.page, 4)
                    self.assertEqual([c.args[0] for c in self.bili.fetch_bili_play_url.call_args_list], list("BCD"))

    def test_douyin_boundary_uses_fresh_feed_addresses_without_extra_resolve(self):
        self.dy.discover.return_value = [dict(id=k, url=url(k)) for k in "BCD"]
        s = self.start(dict(source="douyin", page=1, index=0, items=[dict(id="A"), dict(id="B", url=url("B"))],
                            url=url("A")))
        s.event("playing 1")
        s.resolve()
        self.dy.discover.assert_called_once_with(2, exclude={"A", "B"})
        self.assertEqual(s.ahead.future.result().vid, "C")
        s.input("next")
        s.event("playing 2")
        s.resolve()
        self.assertEqual(self.lines[-1], "warm 3 1 1 " + url("C"))
        self.dy.resolve.assert_not_called()
        self.bili.fetch_bili_play_url.assert_not_called()

    def test_reverse_does_not_wait_for_forward_request_or_replay_its_late_result(self):
        s = self.start(info("A", "B", "C", "D"))
        blocked = Future()
        blocked.set_running_or_notify_cancel()
        s.event("playing 1")
        with patch.object(feed._POOL, "submit", return_value=blocked):
            s.resolve()
        s.input("next")
        s.event("playing 2")
        job = s.pending
        self.assertFalse(job.future.done())
        s.input("prev")
        self.assertTrue(job.stop.is_set())
        self.assertEqual(self.lines[-1], "play 3 -1 0 " + url("A"))
        blocked.set_result(feed.Entry(1, 2, s.front.rows, url("C")))
        s.resolve()
        self.assertEqual(s.target.vid, "A")
        s.event("playing 3")
        s.resolve()
        self.assertEqual(self.lines[-1], "warm 4 1 0 " + url("B"))

    def test_last_popular_page_does_not_trigger_another_request(self):
        data = info("A", "B")
        data["items"][-1]["has_more"] = False
        s = self.start(data)
        s.event("playing 1")
        s.resolve()
        s.input("prev")
        self.assertEqual(self.lines[-1], "edge")
        s.input("next")
        self.assertEqual(self.lines[-1], "play 2 1 0 " + url("B"))
        s.event("playing 2")
        s.event("ended 2")
        s.resolve()
        self.assertTrue(s.exit)
        self.bili.fetch_bili_popular.assert_not_called()

    def test_single_worker_cross_page_and_notification_do_not_deadlock(self):
        gate = threading.Event()
        def load(page):
            gate.wait(timeout=2)
            return rows("B", "C")
        self.bili.fetch_bili_popular.side_effect = load
        s = self.start(info("A"))

        def pump(proc, fd, wake):
            s.event("playing 1")
            gate.set()
            wake.settimeout(2)
            self.assertTrue(wake.recv(1))
            s.resolve()
            self.assertEqual(self.lines[-1], "warm 2 1 0 " + url("B"))
            self.assertEqual(s.ahead.future.result(timeout=2).vid, "C")

        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(feed, "_POOL", pool), \
             patch.object(s, "_pump", side_effect=pump):
            s.run(None, 0)

    def test_expired_lookahead_is_refetched_and_cache_hits_do_not_extend_ttl(self):
        with patch.object(feed.time, "monotonic", return_value=100) as clock:
            s = self.start(info("A", "B", "C"))
            s.event("playing 1")
            s.resolve()
            clock.return_value = 260
            self.assertEqual(s.list.neighbour(s.warm, -1).url, url("A"))
            clock.return_value = 281
            self.bili.fetch_bili_play_url.side_effect = lambda vid, cid: url(vid + "-new")
            s.input("next")
            s.event("playing 2")
            s.resolve()
            s.resolve()
            self.assertEqual(self.lines[-1], "warm 3 1 0 " + url("C-new"))
            self.assertEqual(s.list.neighbour(s.front, -1).url, url("A-new"))

    def test_retry_refreshes_original_quality_before_single_mux_fallback_then_skips(self):
        pair = url("B-video") + "\t" + url("B-audio")
        def lookup(vid, cid, progressive=False):
            return pair if vid == "B" and not progressive else url(vid)
        self.bili.fetch_bili_play_url.side_effect = lookup
        s = self.start(info("A", "B", "C", "D"))
        s.event("playing 1")
        s.resolve()
        s.input("next")
        s.event("fail 2 -2")
        s.resolve()
        self.assertEqual(self.lines[-1], "play 3 1 0 " + pair)
        s.event("fail 3 -2")
        s.resolve()
        self.assertEqual(self.lines[-1], "play 4 1 0 " + url("B"))
        s.event("fail 4 -2")
        s.resolve()
        self.assertEqual(self.lines[-1], "play 5 1 0 " + url("C"))
        self.assertEqual([c for c in self.bili.fetch_bili_play_url.call_args_list if c.args[0] == "B"],
                         [call("B", "cid-B"), call("B", "cid-B"), call("B", "cid-B", progressive=True)])

    def test_timing_includes_queued_gesture_without_logging_addresses(self):
        with patch.object(feed.time, "monotonic", return_value=10) as clock, patch("builtins.print") as log:
            s = self.start(info("A", "B", "C"))
            s.event("playing 1")
            s.resolve()
            s.event("ready 2")
            clock.return_value = 10.1
            s.input("next")
            clock.return_value = 10.2
            s.input("next")
            clock.return_value = 10.3
            s.event("playing 2")
            s.resolve()
            clock.return_value = 10.4
            s.event("ready 3")
            s.event("prep 3 dir=1 warm=0 ready_ms=100 wait_ms=100")
            clock.return_value = 10.5
            s.event("playing 3")
            s.event("prefix 3 video=1 audio=0 peek=1")
            for prefix in ("prep 3 ", "prefix 3 video=1 audio=1 peek=1 ", "rkplay status=", "switch ", "paused ", "slide steps="):
                s.event(prefix + url("secret"))
            msgs = str(log.call_args_list)
            self.assertIn("origin=touch dir=1 stage=ready dispatch_ms=0 wait_ms=0 total_ms=200", msgs)
            self.assertIn("origin=touch dir=1 stage=cold dispatch_ms=100 wait_ms=100 total_ms=300", msgs)
            self.assertIn("prep 3 dir=1 warm=0 ready_ms=100 wait_ms=100", msgs)
            self.assertIn("prefix 3 video=1 audio=0 peek=1", msgs)
            self.assertNotIn("media.invalid", msgs)

    def test_warm_ready_is_not_a_switch_and_back_uses_cached_url(self):
        s = self.start(info("A", "B", "C"))
        s.event("ready 1")
        self.assertFalse(s.played)
        self.assertEqual(self.lines, ["play 1 0 0 " + url("A")])
        s.event("playing 1")
        s.resolve()
        self.assertEqual(self.lines[-1], "warm 2 1 0 " + url("B"))
        s.event("ready 2")
        s.input("next")
        self.assertEqual(self.lines[-1], "play 2 1 0 " + url("B"))
        self.assertEqual(s.front.index, 0)
        s.event("playing 2")
        self.assertEqual(s.front.index, 1)
        s.resolve()
        s.event("ready 3")
        s.input("prev")
        s.resolve()
        self.assertEqual(self.lines[-2:], ["wait", "play 4 -1 0 " + url("A")])
        s.event("playing 4")
        self.assertEqual(s.front.index, 0)
        self.assertEqual(self.bili.fetch_bili_play_url.call_args_list,
                         [call("B", "cid-B"), call("C", "cid-C")])

    def test_stale_events_do_not_change_front_or_clear_a_new_target(self):
        s = self.start(info("A", "B", "C"))
        s.event("playing 1")
        s.resolve()
        s.input("next")
        s.event("playing 2")
        s.resolve()
        s.input("next")
        before = self.lines.copy()
        for line in ("ended 1", "fail 2 -12", "ready 1", "playing 2", "playing xx", ""):
            s.event(line)
        self.assertEqual(self.lines, before)
        self.assertFalse(s.ended or s.exit)
        self.assertEqual((s.front.serial, s.target.serial), (2, 3))
        s.event("playing 3")
        self.assertEqual(s.front.index, 2)

    def test_rapid_swipes_retain_only_latest_intention(self):
        s = self.start(info("A", "B", "C", "D"))
        s.input("next")
        s.event("playing 1")
        s.resolve()
        self.assertEqual(self.lines[-1], "play 2 1 0 " + url("B"))
        for action in ("next", "next", "prev"):
            s.input(action)
        self.assertEqual(len([line for line in self.lines if line.startswith("play ")]), 2)
        s.event("playing 2")
        s.resolve()
        self.assertEqual(self.lines[-1], "play 3 -1 0 " + url("A"))
        s.event("playing 3")
        self.assertEqual((s.front.index, s.queued), (0, 0))

    def test_reverse_during_warm_lookup_discards_forward_result(self):
        s = self.start(info("A", "B", "C", index=1))
        s.event("playing 1")
        s.input("prev")
        s.resolve()
        s.resolve()
        self.assertEqual(self.lines, ["play 1 0 0 " + url("B"), "wait", "play 2 -1 0 " + url("A")])
        s.event("playing 2")
        s.input("prev")
        s.resolve()
        s.resolve()
        self.assertEqual(self.lines[-1], "edge")
        self.assertFalse(s.exit)

    def test_pause_exit_and_unconfirmed_first_failure(self):
        s = self.start(info("A", "B"))
        s.input("pause")
        self.assertNotIn("toggle", self.lines)
        s.event("playing 1")
        s.input("pause")
        s.input("pause")
        self.assertEqual(self.lines[-2:], ["toggle", "toggle"])
        s.input("exit")
        self.assertTrue(s.exit)
        self.assertFalse(s.error)
        failed = self.start(info("A"))
        failed.event("fail 1 -8")
        self.assertTrue(failed.error and failed.exit)
        self.assertFalse(failed.played)

    def test_eof_selects_next_and_then_returns_at_end(self):
        s = self.start(info("A", "B"))
        s.event("playing 1")
        s.resolve()
        s.event("ended 1")
        self.assertEqual(self.lines[-1], "play 2 1 0 " + url("B"))
        s.input("pause")
        self.assertNotIn("toggle", self.lines)
        s.event("playing 2")
        s.event("ended 2")
        s.resolve()
        self.assertTrue(s.exit)
        self.assertFalse(s.error)
        self.assertEqual(s.front.index, 1)

    def test_unavailable_url_then_failed_warm_and_failed_requested_item(self):
        self.bili.fetch_bili_play_url.side_effect = lambda vid, cid: None if vid == "B" else url(vid)
        s = self.start(info("A", "B", "C", "D", "E"))
        s.event("playing 1")
        s.resolve()
        self.assertEqual(self.lines[-1], "warm 2 1 0 " + url("C"))
        s.event("fail 2 -7")
        s.resolve()
        self.assertEqual(self.lines[-1], "warm 3 1 0 " + url("D"))
        s.input("next")
        s.event("fail 3 -4")
        s.resolve()
        self.assertEqual(self.lines[-1], "play 4 1 0 " + url("E"))
        self.assertEqual(s.front.index, 0)
        s.event("playing 4")
        self.assertEqual(s.front.index, 4)
        self.assertFalse(s.rejected)

    def test_one_bad_resolver_result_skips_to_next_clip_in_same_page(self):
        for exc in (ValueError, OSError, HTTPException, KeyError, TypeError):
            with self.subTest(error=exc.__name__):
                self.bili.fetch_bili_play_url.reset_mock()
                self.bili.fetch_bili_play_url.side_effect = [exc("missing media"), url("C")]
                s = self.start(info("A", "B", "C"))
                s.event("playing 1")
                s.input("next")
                s.resolve()
                self.assertEqual(self.bili.fetch_bili_play_url.call_args_list,
                                 [call("B", "cid-B"), call("C", "cid-C")])
                self.assertEqual(self.lines[-1], "play 2 1 0 " + url("C"))
                self.assertEqual(s.front.index, 0)
                s.event("playing 2")
                self.assertEqual(s.front.index, 2)
                self.assertFalse(s.exit or s.error)

    def test_bili_search_resume_only_follows_committed_pages(self):
        keyword = "海岸 4K / 旅行"
        self.bili.fetch_bili_search.return_value = rows("C", "D")
        data = info("A", "B", index=1, page=4, mode="search", keyword=keyword)
        s = self.start(data)
        s.event("playing 1")
        s.resolve()
        self.bili.fetch_bili_search.assert_called_once_with(keyword, 5)
        self.bili.fetch_bili_popular.assert_not_called()
        s.input("next")
        self.assertEqual(s.list.resume(s.front, "")["page"], 4)
        s.event("playing 2")
        self.assertEqual(s.list.resume(s.front, ""),
                         dict(page=5, items=rows("C", "D"), mode="search",
                              keyword=keyword, source="bili", error=""))

    def test_local_favourites_paging_and_resume_for_both_sources(self):
        for source, size, filename in (("bili", 6, "bili_favs.json"), ("douyin", 4, "douyin_favs.json")):
            with self.subTest(source=source):
                saved = rows(*"ABCDEFGH") if source == "bili" else [{"id": i, "url": url(i)} for i in "ABCDEFGH"]
                self.read.return_value = json.dumps(saved)
                s = self.start(dict(source=source, mode="favs", index=size-1, page=1,
                                    items=saved[:size], url=url(feed.item_id(saved[size-1]))))
                s.event("playing 1")
                s.resolve()
                self.assertEqual(self.read.call_args.args[0].name, filename)
                s.input("next")
                s.event("playing 2")
                self.assertEqual(s.list.resume(s.front, ""), dict(
                    source=source, mode="favs", page=2, items=saved[size:size*2], keyword="", error=""))
                self.assertEqual(s.list.neighbour(s.front, -1).index, size-1)
        self.bili.fetch_bili_popular.assert_not_called()
        self.bili.fetch_bili_search.assert_not_called()
        self.dy.discover.assert_not_called()

    def test_expired_cached_link_is_resolved_again(self):
        with patch.object(feed.time, "monotonic", return_value=100) as clock:
            playlist = feed.Playlist(info("A", "B"))
            b = playlist.neighbour(playlist.first, 1)
            self.bili.fetch_bili_play_url.reset_mock()
            clock.return_value = 281
            self.bili.fetch_bili_play_url.side_effect = lambda vid, cid: url(vid + "-new")
            self.assertEqual(playlist.neighbour(b, -1).url, url("A-new"))
            self.bili.fetch_bili_play_url.assert_called_once_with("A", "cid-A")

    def test_pipe_protocol_handles_split_events_partial_writes_and_clean_exit(self):
        proc, touch = Mock(), Mock()
        proc.stdout.fileno.return_value = 8
        proc.communicate.return_value = (b"", None)
        touch.fileno.return_value = 7
        written = bytearray()

        def write(data):
            written.extend(data[:5])
            return min(len(data), 5)

        proc.stdin.write.side_effect = write
        with patch.object(feed.subprocess, "Popen") as popen, patch.object(feed, "SwipeInput") as swipe, \
             patch.object(feed.select, "select", side_effect=[([i], [], []) for i in (8, 8, 7, 7)]), \
             patch.object(feed.os, "read", side_effect=[b"read", b"y 1\nplaying 1\n", b"tap", b"swipe"]):
            popen.return_value.__enter__.return_value = proc
            swipe.return_value.feed.side_effect = [["pause"], ["exit"]]
            resume, ok = feed.play(info("A", "B"), ["fake"], {}, touch)
        self.assertEqual(written.decode().splitlines(),
                         ["play 1 0 0 " + url("A"), "warm 2 1 0 " + url("B"), "toggle", "quit"])
        self.assertTrue(ok)
        self.assertFalse(resume["error"])
        proc.kill.assert_not_called()
