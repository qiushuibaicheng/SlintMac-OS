"""In-memory protocol replay. No Slint, subprocess, network, or evdev access."""
from concurrent.futures import Future, ThreadPoolExecutor
from http.client import HTTPException
import json
import sys
import threading
import unittest
from unittest.mock import Mock, call, patch

import feed_session as feed
import cinema_source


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


def episode(number, more=False):
    key = f"VIDE{number:08d}"
    return dict(id=key, title=f"第 {number} 集", has_more=more, blocked="",
                url=f"https://tv.cctv.com/2020/01/01/{key}.shtml", guid=f"{number:032x}")


def stream(row):
    return f"https://hls.cntv.cdn20.com/test/{row['id']}.m3u8?ticket=temporary"


def cinema(*items):
    return dict(source="cinema", mode="cinema", page=1, index=0, items=list(items),
                shelf=["tv", "测试片名", 3], album=dict(id="VIDA00000001", title="测试片名"),
                url=stream(items[0]))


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
            patch.object(cinema_source, "_read", side_effect=AssertionError("unexpected network lookup")),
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

    def test_seek_protocol_accepts_only_bounded_commands_without_line_injection(self):
        s = self.start(info("A", "B"))
        s.event("playing 1")
        s.resolve()
        self.lines.clear()
        for command in ("seek -1", "seek 1001", "seek +1", "seek 1.5", "scrub 1001",
                        "drag -1001", "drag +20", "skip 1", "skip 20", "skip 10\nquit",
                        "seek 1\n", "seek １２", "scrub\t100", "seek 2\x00", "progress ",
                        "drop 2", "cancel", "peek 1 1 0 x", "quit"):
            s.input(command)
        self.assertEqual(self.lines, [])
        allowed = ["progress", "drag -1000", "drag 0", "drag 1000", "drop", "skip -10",
                   "skip 10", "scrub 0", "scrub 550", "seek 1000", "seek 0", "scrub 1000",
                   "cancel_seek"]
        for command in allowed:
            s.input(command)
        self.assertEqual(self.lines, allowed)
        self.assertEqual((s.front.vid, s.warm.vid, s.direction), ("A", "B", 0))

    def test_seek_commands_require_a_presented_clip_without_a_pending_switch(self):
        s = self.start(info("A", "B"))

        def ignored():
            before = list(self.lines)
            for command in ("drag 30", "drop", "cancel_seek", "progress", "skip -10", "seek 900"):
                s.input(command)
            self.assertEqual(self.lines, before)

        s.event("ready 1")
        ignored()
        s.event("playing 1")
        s.input("pause")
        s.input("seek 75")
        self.assertEqual(self.lines[-2:], ["toggle", "seek 75"])
        s.input("next")
        ignored()  # Waiting for the lookup.
        s.resolve()
        s.event("ready 2")
        ignored()  # The standby decoder has not taken ownership yet.
        s.event("playing 2")
        s.input("skip 10")
        self.assertEqual(self.lines[-1], "skip 10")
        s.event("ended 2")
        ignored()

    def test_cinema_first_handoff_rejects_blocked_or_untrusted_media(self):
        data = cinema(episode(1))
        for bad in (dict(data, mode="feed"), dict(data, url=url("A")), dict(data, url=dash("A")),
                    dict(data, items=[dict(episode(1), blocked="仅官网")]),
                    dict(data, items=[dict(episode(1), url="https://example.invalid/page")])):
            with self.assertRaises(ValueError):
                feed.Playlist(bad)

    def test_cinema_only_resolves_requested_episodes_and_returns_last_committed_page(self):
        first, second = episode(6, more=True), episode(7)
        data = cinema(first)
        with patch.object(cinema_source, "episodes", return_value=[second]) as lookup, \
                patch.object(cinema_source, "play_url", side_effect=stream) as resolve:
            s = self.start(data)
            s._plan(s.target)
            s.event("playing 1")
            s.resolve()
            self.assertEqual(self.lines, ["play 1 0 2 " + stream(first)])
            lookup.assert_not_called()
            resolve.assert_not_called()
            s.input("next")
            s.resolve()
            lookup.assert_called_once_with(data["album"], 2)
            resolve.assert_called_once_with(second)
            self.assertEqual(self.lines[-2:], ["wait", "play 2 1 2 " + stream(second)])
            self.assertEqual(s.list.resume(s.front, "")["items"], [first])
            s.event("playing 2")
            state = s.list.resume(s.front, "")
            self.assertEqual((state["source"], state["mode"], state["page"], state["items"]),
                             ("cinema", "cinema", 2, [second]))
            self.assertEqual((state["shelf"], state["album"]), (data["shelf"], data["album"]))
            self.assertNotIn("ticket=", json.dumps(state))
            s.input("prev")
            self.assertEqual(self.lines[-1], "play 3 -1 2 " + stream(first))
            s.event("playing 3")
            self.assertEqual(s.front.page, 1)
            self.assertEqual((lookup.call_count, resolve.call_count), (1, 1))
        self.bili.fetch_bili_play_url.assert_not_called()
        self.dy.resolve.assert_not_called()

    def test_cinema_no_skipping_a_blocked_unavailable_or_untrusted_episode(self):
        for blocked, result in (("仅官网", None), ("", None), ("", url("wrong-source")), ("", OSError())):
            with self.subTest(blocked=blocked, result=result), \
                    patch.object(cinema_source, "play_url", side_effect=[result]) as lookup:
                second = dict(episode(2), blocked=blocked)
                s = self.start(cinema(episode(1), second, episode(3)))
                s.event("playing 1")
                s.input("next")
                s.resolve()
                self.assertEqual(self.lines[-1], "edge")
                self.assertEqual(s.front.vid, episode(1)["id"])
                self.assertIsNone(s.target)
                self.assertFalse(s.exit)
                self.assertEqual(lookup.call_args_list, [] if blocked else [call(second)])

    def test_cinema_end_of_episode_advances_once_and_stops_at_end_of_album(self):
        with patch.object(cinema_source, "episodes") as pages, \
                patch.object(cinema_source, "play_url", side_effect=stream) as lookup:
            s = self.start(cinema(episode(1), episode(2)))
            s.event("playing 1")
            s.event("ended 1")
            s.resolve()
            self.assertEqual(self.lines[-1], "play 2 1 2 " + stream(episode(2)))
            s.event("playing 2")
            s.event("ended 2")
            s.resolve()
            self.assertTrue(s.exit)
            self.assertEqual(s.front.index, 1)
            self.assertEqual(s.list.resume(s.front, "")["index"], 1)
            self.assertFalse(s.error)
            pages.assert_not_called()
            lookup.assert_called_once_with(episode(2))

    def test_cinema_failure_does_not_attempt_bili_retry_or_advance_to_third_episode(self):
        with patch.object(cinema_source, "play_url", side_effect=stream) as lookup:
            s = self.start(cinema(episode(1), episode(2), episode(3)))
            s.event("playing 1")
            s.event("ended 1")
            s.resolve()
            s.event("fail 2 -2")
            s.resolve()
            self.assertTrue(s.exit and s.error)
            self.assertEqual(s.front.index, 0)
            lookup.assert_called_once_with(episode(2))
            self.bili.fetch_bili_play_url.assert_not_called()

    def test_pump_disarms_held_pointer_only_after_committed_episode_switch(self):
        proc, inputs = Mock(), Mock()
        proc.stdout.fileno.return_value = 8
        inputs.fds.return_value = [7]
        inputs.actions.side_effect = [["drag 40", "next"], ["exit"]]
        s = self.start(cinema(episode(1), episode(2)))
        with patch.object(cinema_source, "play_url", side_effect=stream), \
                patch.object(feed.select, "select", side_effect=[([i], [], []) for i in (8, 7, 8, 7)]), \
                patch.object(feed.os, "read", side_effect=[b"playing 1\n", b"ready 2\nplaying 2\nplaying 2\n"]):
            s.run(proc, inputs)
        inputs.cancel_gestures.assert_called_once_with()
        self.assertEqual(self.lines[1:3], ["drag 40", "wait"])
        self.assertEqual(s.front.index, 1)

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
            self.bili.fetch_bili_play_url.side_effect = [dash("B"), dash("C"), dash("B-fresh"), dash("C-fresh")]
            s = self.start(info("A", "B", "C"))
            s.event("playing 1")
            s.resolve()
            self.assertEqual(self.lines[-1], "peek 3 1 0 " + dash("C"))
            clock.return_value += feed.URL_TTL
            s.input("next")
            self.assertEqual(self.lines[-1], "wait")
            s.resolve()
            self.assertEqual(self.lines[-1], "play 3 1 0 " + dash("B-fresh"))
            s.event("playing 3")
            s.resolve()
            s.resolve()
            self.assertEqual(self.lines[-1], "warm 4 1 0 " + dash("C-fresh"))
            self.assertEqual([a.args[0] for a in self.bili.fetch_bili_play_url.call_args_list], list("BCBC"))

    def test_eof_renews_expired_ready_slot_even_if_the_url_is_identical(self):
        with patch.object(feed.time, "monotonic", return_value=10) as clock:
            s = self.start(info("A", "B"))
            s.event("playing 1")
            s.resolve()
            s.event("ready 2")
            clock.return_value += feed.URL_TTL
            s.event("ended 1")
            self.assertIsNone(s.warm)
            self.assertIsNone(s.target)
            self.assertEqual(self.lines[-1], "wait")
            s.resolve()
            self.assertEqual(self.lines[-1], "play 3 1 0 " + url("B"))
            self.assertEqual(self.bili.fetch_bili_play_url.call_args_list, [call("B", "cid-B")]*2)
            s.event("ready 2")
            s.event("fail 2 -19")
            s.event("playing 2")
            self.assertEqual((s.front.vid, s.target.ready, s.stage), ("A", 0, "cold"))
            s.event("playing 3")
            self.assertEqual(s.front.vid, "B")
            self.assertFalse(s.exit or s.error or s.ended)

    def test_expired_pending_renews_skipped_destination_and_reverse_can_cancel(self):
        with patch.object(feed.time, "monotonic", return_value=0) as clock:
            self.bili.fetch_bili_play_url.side_effect = [
                None, url("D"), url("D-new"), url("A-new"), url("B-new"), url("C-new")]
            s = self.start(info("A", "B", "C", "D", index=1))
            s.event("playing 1")
            clock.return_value += feed.URL_TTL
            s.input("next")
            s.resolve()
            renewal = s.pending
            self.assertEqual(renewal.anchor.vid, "D")
            self.assertEqual(self.lines[-1], "wait")
            s.input("prev")
            s.resolve()
            self.assertTrue(renewal.stop.is_set())
            self.assertEqual(self.lines[-1], "play 2 -1 0 " + url("A-new"))
            s.event("playing 2")
            s.resolve()
            self.assertEqual(self.lines[-1], "warm 3 1 0 " + url("B-new"))
            self.assertEqual([a.args[0] for a in self.bili.fetch_bili_play_url.call_args_list], list("CDDABC"))

    def test_failed_eof_renewal_tries_mux_then_proceeds_to_available_clip(self):
        with patch.object(feed.time, "monotonic", return_value=10) as clock:
            self.bili.fetch_bili_play_url.side_effect = [dash("B"), url("C"), OSError(), None, url("C-fresh")]
            s = self.start(info("A", "B", "C"))
            s.event("playing 1")
            s.resolve()
            clock.return_value += feed.URL_TTL
            s.event("ended 1")
            for _ in range(4):
                s.resolve()
            self.assertEqual(self.lines[-1], "play 3 1 0 " + url("C-fresh"))
            self.assertIn(call("B", "cid-B", progressive=True), self.bili.fetch_bili_play_url.call_args_list)
            self.assertFalse(s.exit or s.error)
            self.assertEqual(s.front.vid, "A")
            s.event("playing 3")
            self.assertEqual(s.front.vid, "C")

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
            s.resolve()
            self.assertEqual(self.lines[-1], "play 3 1 0 " + url("B-new"))
            s.event("playing 3")
            s.resolve()
            s.resolve()
            self.assertEqual(self.lines[-1], "warm 4 1 0 " + url("C-new"))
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

    def test_player_failure_diagnostics_accept_only_complete_numeric_records(self):
        s = self.start(info("A"))
        valid = ["audio_fail 2 -1094995529 2 183", "audio_fail 1 0 0 0",
                 "stream_fault 2 -15"]
        invalid = ["audio_fail -1 -2 3 4", "audio_fail 2 -3 -4 5", "audio_fail 3 -4 5 -6",
                   "stream_fault -1 2",
                   "stream_fault 1 ４", "stream_fault 1 --5", "stream_fault 1 -7\nquit"]
        with patch("builtins.print") as log:
            for line in valid + invalid + [record + " " + url("secret") for record in valid]:
                s.event(line)
            self.assertEqual(log.call_args_list, [call(line, flush=True) for line in valid])
        self.assertFalse(s.exit or s.error)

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
        touch.fds.return_value = [7, 9]
        touch.actions.side_effect = [["pause"], ["exit"]]
        written = bytearray()

        def write(data):
            written.extend(data[:5])
            return min(len(data), 5)

        proc.stdin.write.side_effect = write
        with patch.object(feed.subprocess, "Popen") as popen, \
             patch.object(feed.select, "select", side_effect=[([i], [], []) for i in (8, 8, 7, 9)]), \
             patch.object(feed.os, "read", side_effect=[b"read", b"y 1\nplaying 1\n"]):
            popen.return_value.__enter__.return_value = proc
            resume, ok = feed.play(info("A", "B"), ["fake"], {}, touch)
        self.assertEqual(touch.actions.call_args_list, [call(7), call(9)])
        self.assertEqual(written.decode().splitlines(),
                         ["play 1 0 0 " + url("A"), "warm 2 1 0 " + url("B"), "toggle", "quit"])
        self.assertTrue(ok)
        self.assertFalse(resume["error"])
        proc.kill.assert_not_called()
