"""Metadata-only fixtures. Neither a live service nor a media player is needed."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import call, patch


spec = importlib.util.spec_from_file_location("douyin_source", Path(__file__).with_name("douyin_source.py"))
source = importlib.util.module_from_spec(spec)
spec.loader.exec_module(source)

ID = "7100000000000000001"
PLAYER = "https://aweme.snssdk.com/aweme/v1/playwm/?video_id=example"
CDN = "https://v3-dy-o.zjcdn.com/example.mp4"
PIC = "https://p11-sign.douyinpic.com/example.webp"


def sample(n=1):
    return {"aweme_id": str(7100000000000000000 + n), "desc": "山间\n风景",
            "author": {"nickname": "测试"}, "statistics": {"digg_count": 12345},
            "video": {"duration": 16000, "origin_cover": {"url_list": [PIC]},
                      "play_addr_h264": {"url_list": [CDN]},
                      "play_addr": {"url_list": [PLAYER]}}}


def feed(*ids):
    return json.dumps({"status_code": 0, "aweme_list": [sample(n) for n in ids]})


def share_html(item):
    video = {"status_code": 0, "item_list": [item]}
    state = {"loaderData": {"root": None, "video_(id)/page": {"videoInfoRes": video}}}
    return "<script>window._ROUTER_DATA = " + json.dumps(state) + ";</script>"


class TestSource(unittest.TestCase):
    def setUp(self):
        source._cache.clear()
        source._shared.clear()
        source._recent.clear()
        source._topics = (0, ())
        self.query = self.enterContext(patch.object(source, "_request"))

    def test_direct_share_and_ids(self):
        for text in (ID, "https://www.douyin.com/video/" + ID, source.SHARE.format(ID),
                     "douyin.com/discover?modal_id=" + ID):
            self.assertEqual(source.parse_share(text), ID)
        self.query.assert_not_called()

    def test_mobile_share_uses_head_without_forwarding_tracking_parameters(self):
        self.query.return_value = ("", source.SHARE.format(ID) + "?extra=unused")
        self.assertEqual(source.parse_share("复制这个 https://v.douyin.com/aB_c-x1/?from=test 观看"), ID)
        self.query.assert_called_once_with("https://v.douyin.com/aB_c-x1/", head=True)

    def test_rejects_untrusted_hosts_and_nonvideo_links(self):
        for url in ("https://v.douyin.com.example.org/foo/", "https://v.douyin.com:8443/foo",
                    "https://user@v.douyin.com/foo", "http://v.douyin.com/code/",
                    "https://www.douyin.com/note/" + ID, "https://127.0.0.1/video/" + ID):
            with self.assertRaises(source.SourceError):
                source.parse_share(url)
        self.query.assert_not_called()
        self.query.return_value = ("", "https://example.org/video/" + ID)
        with self.assertRaises(source.SourceError):
            source.parse_share("https://v.douyin.com/example/")
        self.assertEqual(self.query.call_count, 1)

    def test_recommendations_choose_h264_and_deduplicate_rolling_feed(self):
        topics = json.dumps({"status_code": 0, "data": {"word_list": [
            {"word": "天气", "sentence_id": "12345"}]}})
        self.query.side_effect = [feed(1, 2, 2, 3, 4, 5), feed(1, 2, 5, 6), topics, feed(7, 8)]
        rows = source.discover(1) + source.discover(2)
        self.assertEqual(len({r["id"] for r in rows}), 8)
        self.assertEqual(set(rows[0]), {"id", "pic", "title", "author", "meta", "url"})
        self.assertEqual(rows[0]["title"], "山间 风景")
        self.assertEqual(rows[0]["pic"], PIC)
        rows[0]["url"] = "not a URL"
        self.assertEqual(source.resolve(ID), CDN)
        self.assertEqual(self.query.call_count, 4)

    def test_alternative_public_cdn_is_accepted_only_on_https_subdomains(self):
        item = sample()
        links = item["video"]["play_addr_h264"]
        url = "https://v11-default.365yg.com/example.mp4"
        links["url_list"] = [url.replace("https:", "http:"), url.replace(".com", ".com.evil.org"), url]
        self.assertEqual(source._row(item)["url"], url)

    def test_current_page_ids_are_avoided_even_on_cold_start(self):
        excluded = [sample(n)["aweme_id"] for n in range(1, 5)]
        self.query.return_value = feed(1, 2, 3, 4, 5, 6, 7, 8)
        rows = source.discover(3, exclude=excluded)
        self.assertEqual(len(rows), 4)
        self.assertFalse(set(excluded) & {row["id"] for row in rows})
        self.query.assert_called_once()

    def test_optional_hotlist_times_out_without_losing_feed(self):
        self.query.side_effect = [feed(1, 2), source.SourceError("网络超时")]
        self.assertEqual(len(source.discover(1)), 2)
        self.assertEqual(self.query.call_count, 2)

    def test_restricted_items_and_untrusted_media_are_filtered(self):
        for field in ({"status": {"is_private": True}}, {"status": {"allow_share": False}},
                      {"risk_infos": {"reflow_unplayable": True}}, {"images": ["img"]},
                      {"is_ads": True}):
            self.assertIsNone(source._row({**sample(), **field}))
        item = sample()
        item["video"]["play_addr_h264"]["url_list"] = ["https://zjcdn.com.evil.example/a"]
        self.assertIsNone(source._row(item))
        self.query.return_value = '{"status_code": 2154}'
        with self.assertRaises(source.SourceError):
            source.discover()
        self.query.assert_called_once()

    def test_cold_resolution_keeps_official_watermarked_url_and_checks_every_hop(self):
        item = sample()
        del item["video"]["play_addr_h264"]
        self.query.side_effect = [share_html(item), ("", CDN), ("video/mp4", "")]
        self.assertEqual(source.resolve_item(ID)["url"], CDN)
        self.assertEqual(source.resolve(ID), CDN)
        self.assertEqual(self.query.call_args_list, [
            call(source.SHARE.format(ID)), call(PLAYER, head=True), call(CDN, head=True)])
        self.assertFalse(source._cache)

    def test_no_http_downgrade_or_private_redirect(self):
        item = sample()
        del item["video"]["play_addr_h264"]
        for redirect in ("http://v3-dy-o.zjcdn.com/clip", "https://127.0.0.1/clip"):
            self.query.reset_mock()
            self.query.side_effect = [share_html(item), ("", redirect)]
            with self.assertRaises(source.SourceError):
                source.resolve(ID)
            self.assertEqual(self.query.call_count, 2)

    def test_restricted_page_or_mismatched_id_never_resolves_another_item(self):
        for html in ("<html>请登录</html>", share_html(sample(2))):
            self.query.return_value = html
            with self.assertRaises(source.SourceError):
                source.resolve(ID)
        self.assertEqual(self.query.call_count, 2)


if __name__ == "__main__":
    unittest.main()
