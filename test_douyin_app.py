"""Offline tests. No Slint installation, external traffic, ffmpeg or hardware needed."""
import json
from pathlib import Path
import queue
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import douyin_app as dy


def item(n):
    vid = str(7000000000000000000 + n)
    return dict(id=vid, title=f"标题 {n}", author="作者", meta="01:02",
                pic=f"https://p.douyinpic.com/{vid}?signed=picture",
                url=f"https://v.douyinvod.com/{vid}?signed=video")


class Model(list):
    def set_row_data(self, i, row):
        self[i] = row


class ControllerTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(dy, "FAVS", home / "favorites.json"))
        self.discover = self.enterContext(patch.object(dy.source, "discover"))
        self.resolve = self.enterContext(patch.object(dy.source, "resolve"))
        self.shared = self.enterContext(patch.object(dy.source, "resolve_item"))
        self.enterContext(patch.object(dy.source, "_request", side_effect=AssertionError("network")))
        self.ui_thread = threading.get_ident()
        self.output = queue.Queue()
        self.app = SimpleNamespace(active_tab=8, dy_input=False, dy_link="", _start_feed=Mock())
        self.discover.side_effect = self._discover
        self.write = Mock(side_effect=lambda path, data: Path(path).write_bytes(data))
        self.image = Mock()
        self.controller = dy.Douyin(self.output, SimpleNamespace(Image=self.image, ListModel=Model),
                                    SimpleNamespace(DouyinItem=SimpleNamespace), self.write)
        # Capture the work scheduled for thumbnails, never start a real downloader.
        self.controller.jobs = queue.Queue()

    def _discover(self, page, exclude):
        self.assertNotEqual(threading.get_ident(), self.ui_thread)
        return [item((page - 1) * 4 + n) for n in range(4)]

    def drain(self):
        while self.controller.task:
            ev = self.output.get(timeout=2)
            self.assertEqual(ev[0], "dy")
            self.controller.event(self.app, ev)
        self.assertFalse(self.app.dy_loading)

    def start(self):
        self.controller.poll(self.app, True)
        self.drain()

    def act(self, action, value=""):
        self.controller.action(self.app, action, value)
        self.drain()

    def test_first_show_loads_once_and_back_swipe_restores_exact_batch(self):
        self.controller.poll(self.app, False)
        self.discover.assert_not_called()
        self.start()
        self.start()
        self.discover.assert_called_once_with(1, set())
        self.act("next")
        self.assertEqual(self.discover.call_args.args[1], {item(i)["id"] for i in range(4)})
        self.assertEqual(self.app.dy_list[0].id_text, item(4)["id"])
        self.act("prev")
        self.act("prev")
        self.assertEqual(self.app.dy_page, 1)
        self.assertEqual(self.app.dy_list[0].id_text, item(0)["id"])
        self.assertEqual(self.discover.call_count, 2)

    def test_failed_next_keeps_current_cards_and_retry_works(self):
        self.start()
        self.discover.side_effect = dy.source.SourceError("网络异常")
        self.act("next")
        self.assertEqual(self.app.dy_status, "网络异常")
        self.assertEqual(self.app.dy_page, 1)
        self.assertEqual(len(self.app.dy_list), 4)
        self.discover.side_effect = self._discover
        self.act("next")
        self.assertEqual(self.app.dy_page, 2)

    def test_likes_persist_only_metadata_and_keep_ephemeral_urls_in_session(self):
        self.start()
        row = item(3)
        self.act("fav", row["id"])
        self.assertTrue(self.app.dy_list[3].fav)
        text = dy.FAVS.read_text(encoding="utf-8")
        self.assertNotIn("signed", text)
        self.assertEqual(set(json.loads(text)[0]), {"id", "author", "title", "meta"})
        self.act("favs")
        self.resolve.return_value = row["url"]
        self.act("play", row["id"])
        self.app._start_feed.assert_called_once_with("douyin", [row], 0, row["url"], 1, "favs")
        self.act("fav", row["id"])
        self.assertEqual(self.app.dy_list, [])
        self.assertEqual(json.loads(dy.FAVS.read_bytes()), [])

    def test_favorites_page_collapses_after_removing_last_card(self):
        dy.FAVS.write_text(json.dumps([item(i) for i in range(5)]), encoding="utf-8")
        self.start()
        self.act("favs")
        self.act("next")
        self.assertEqual(self.app.dy_page, 2)
        self.act("next")
        self.assertEqual(self.app.dy_page, 2)
        self.act("fav", item(4)["id"])
        self.assertEqual(self.app.dy_page, 1)
        self.assertEqual(len(self.app.dy_list), 4)
        self.assertNotIn("signed", dy.FAVS.read_text(encoding="utf-8"))

    def test_save_failure_or_corrupt_file_does_not_lose_likes(self):
        self.start()
        self.write.side_effect = OSError("full")
        self.act("fav", item(0)["id"])
        self.assertFalse(self.app.dy_list[0].fav)
        self.assertIn("失败", self.app.dy_status)
        dy.FAVS.write_bytes(b"broken")
        self.controller.restore(self.app, dict(items=[item(0)], page=2, mode="feed"))
        self.drain()
        self.act("fav", item(0)["id"])
        self.assertIn("保留", self.app.dy_status)
        self.assertEqual(dy.FAVS.read_bytes(), b"broken")

    def test_share_starts_at_first_card_and_keeps_swipe_queue_without_duplicates(self):
        self.start()
        self.app.dy_input = True
        self.app.dy_link = "试试 https://www.douyin.com/video/" + item(2)["id"]
        self.shared.return_value = item(2)
        self.act("share", self.app.dy_link)
        self.shared.assert_called_once_with(item(2)["id"])
        self.app._start_feed.assert_called_once_with(
            "douyin", [item(i) for i in (2, 0, 1, 3)], 0, item(2)["url"], 1, "feed")
        self.assertFalse(self.app.dy_input)
        self.assertEqual(self.app.dy_link, "")

    def test_bad_or_edited_share_does_not_launch_and_preserves_text(self):
        self.start()
        self.app.dy_input, self.app.dy_link = True, "无效链接"
        self.act("share", self.app.dy_link)
        self.assertTrue(self.app.dy_input)
        self.assertEqual(self.app.dy_link, "无效链接")
        self.shared.return_value = item(9)
        self.app.dy_link = item(9)["id"]
        self.controller.action(self.app, "share", self.app.dy_link)
        self.app.dy_link = "新文字"
        self.drain()
        self.app._start_feed.assert_not_called()
        self.assertEqual(self.app.dy_link, "新文字")

    def test_leaving_tab_drops_late_playback_and_double_tap(self):
        self.start()
        self.controller.items[1]["_expires"] = 0
        self.resolve.return_value = item(1)["url"]
        self.controller.action(self.app, "play", item(1)["id"])
        self.controller.action(self.app, "play", item(2)["id"])
        self.controller.poll(self.app, False)
        self.controller.poll(self.app, True)
        self.controller.event(self.app, self.output.get(timeout=2))
        self.resolve.assert_called_once_with(item(1)["id"])
        self.app._start_feed.assert_not_called()

    def test_restore_keeps_feedback_and_index_without_refresh(self):
        self.controller.restore(self.app, dict(items=[item(5), item(6)], mode="feed", page=7,
                                               error="视频暂时无法播放"))
        self.start()
        self.assertEqual(self.app.dy_page, 7)
        self.assertIn("无法播放", self.app.dy_status)
        self.resolve.return_value = item(6)["url"]
        self.act("play", item(6)["id"])
        self.app._start_feed.assert_called_once_with(
            "douyin", [item(5), item(6)], 1, item(6)["url"], 7, "feed")
        self.discover.assert_not_called()
        self.resolve.assert_not_called()

    def test_expired_link_is_resolved_and_other_stale_links_are_not_forwarded(self):
        self.start()
        for row in self.controller.items:
            row["_expires"] = 0
        new_url = "https://v.douyinvod.com/fresh"
        self.resolve.return_value = new_url
        self.act("play", item(0)["id"])
        self.resolve.assert_called_once_with(item(0)["id"])
        rows = self.app._start_feed.call_args.args[1]
        self.assertEqual(rows[0]["url"], new_url)
        self.assertNotIn("url", rows[1])
        self.assertFalse(any("_expires" in row for row in rows))

    def test_phone_share_takes_priority_over_loading_feed(self):
        self.start()
        self.controller.action(self.app, "load", "")
        self.app.dy_input = True
        self.app.dy_link = item(8)["id"]
        self.shared.return_value = item(8)
        self.act("share", self.app.dy_link)
        self.assertEqual(self.app._start_feed.call_args.args[1][0]["id"], item(8)["id"])
        self.assertEqual(len(self.app.dy_list), 4)

    def test_thumbnail_is_decoded_only_on_visible_poll_once_per_frame(self):
        self.start()
        token = self.controller.cover_token
        for i in (0, 1):
            self.controller.event(self.app, ("dy", token, "cover", item(i)["id"], f"{i}.jpg"))
        self.controller.poll(self.app, False)
        self.image.load_from_path.assert_not_called()
        self.controller.poll(self.app, True)
        self.assertEqual(sum(r.has_cover for r in self.app.dy_list), 1)
        self.act("next")
        self.controller.event(self.app, ("dy", token, "cover", item(4)["id"], "stale.jpg"))
        self.controller.poll(self.app, True)
        self.assertFalse(any(r.has_cover for r in self.app.dy_list))
        self.image.load_from_path.assert_called_once()


class ThumbnailTests(unittest.TestCase):
    def setUp(self):
        self.cancel = threading.Event()
        self.opener = self.enterContext(patch.object(dy, "build_opener"))
        self.run = self.enterContext(patch.object(dy.subprocess, "run"))
        self.response = self.opener.return_value.open.return_value.__enter__.return_value
        self.response.headers.get_content_type.return_value = "image/webp"
        self.response.read.return_value = b"RIFF1234WEBPdata"
        self.run.return_value.stdout = b"\xff\xd8\xffoutput\xff\xd9"

    def test_only_approved_https_image_hosts_and_nonredirected_images(self):
        for url in ("http://p.douyinpic.com/x", "https://douyinpic.com.invalid/x",
                    "https://p.douyinpic.com@localhost/x", item(0)["url"]):
            self.assertIsNone(dy._thumbnail(url, self.cancel))
        self.opener.assert_not_called()
        self.response.headers.get_content_type.return_value = "video/mp4"
        self.assertIsNone(dy._thumbnail(item(0)["pic"], self.cancel))
        self.assertIsInstance(self.opener.call_args.args[0], dy.source._NoRedirect)
        self.run.assert_not_called()

    def test_mismatched_magic_oversize_and_cancel_never_decode(self):
        for data in (b"#EXTM3U", b"RIFF1234WEBP" + b"x" * dy.MAX_IMAGE):
            self.response.read.return_value = data
            self.assertIsNone(dy._thumbnail(item(0)["pic"], self.cancel))
        self.cancel.set()
        self.response.read.return_value = b"RIFF1234WEBPdata"
        self.assertIsNone(dy._thumbnail(item(0)["pic"], self.cancel))
        self.run.assert_not_called()

    def test_thumbnail_uses_unprivileged_pipe_and_reuses_cached_jpeg(self):
        with TemporaryDirectory() as temp, patch.object(dy, "COVERS", Path(temp)):
            write = lambda path, data: Path(path).write_bytes(data)
            first = dy._cover(item(0), self.cancel, write)
            self.assertEqual(first, dy._cover(item(0), self.cancel, write))
            self.assertEqual(Path(first).read_bytes(), self.run.return_value.stdout)
        self.run.assert_called_once()
        cmd = self.run.call_args.args[0]
        self.assertEqual(cmd[:5], ["/usr/bin/setpriv", "--reuid=mac", "--regid=mac",
                                   "--clear-groups", "--no-new-privs"])
        self.assertEqual(cmd[cmd.index("-protocol_whitelist") + 1], "pipe")
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "webp")
        self.assertEqual(cmd[cmd.index("-i") + 1], "pipe:0")
        self.assertEqual(cmd[-1], "pipe:1")
        self.assertIn("scale=360:540", cmd[cmd.index("-vf") + 1])
        self.assertNotIn("https:", " ".join(cmd))
        self.assertEqual(self.run.call_args.kwargs["input"], self.response.read.return_value)


if __name__ == "__main__":
    unittest.main()
