"""Public CCTV fixtures only. No network, media bytes, credentials or device."""
import json
import unittest
from unittest.mock import patch

import cinema_source as c


ALBUM = "https://tv.cctv.com/2026/01/02/VIDA12345678.shtml"
EP = "https://tv.cctv.com/2026/01/02/VIDE12345678.shtml"
PIC = "https://p4.img.cctvpic.com/photoAlbum/example.jpg"
GUID = "01abcdef" * 4
HOST = "https://hls.cntv.cdn20.com"
MAIN = HOST + "/asp/hls/main.m3u8"
PUBLIC = dict(ack="yes", status="001", public="1", play="1", is_preview="0",
              is_invalid_copyright="0", is_protected="0", asp_error_code="0", hls_url=MAIN)
MEDIA = "#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:10,\n1.ts\n#EXT-X-ENDLIST\n"


def listing(items, total=None):
    return json.dumps(dict(data=dict(list=items, total=len(items) if total is None else total)))


class CinemaSource(unittest.TestCase):
    def setUp(self):
        self.read = self.enterContext(patch.object(c, "_read"))

    def test_public_categories_are_paged_independently(self):
        self.read.return_value = listing([dict(title="节目", id="ignored", url=ALBUM,
                                               image=PIC, year="2025", sc="古装")], 7)
        for kind, name in (("tv", "电视剧"), ("movie", "电影"), ("doc", "纪录片")):
            rows = c.search("", 2, kind)
            self.assertEqual(len(rows), 1)
            self.assertFalse(rows[0]["has_more"])
            self.assertEqual((rows[0]["id"], rows[0]["pic"]), ("VIDA12345678", PIC))
            self.assertIn(name, rows[0]["author"])
            self.assertEqual(self.read.call_args.kwargs["fc"], name)
            self.assertEqual(self.read.call_args.kwargs["p"], 2)
            self.assertEqual(self.read.call_args.kwargs["n"], 6)

    def test_search_featured_card_and_repeated_links(self):
        page = f'<img src="{PIC}"><a id="video_playlist_xq_1" title="专辑&amp;一" href="{ALBUM}">查看</a>'
        page += f'<a href="{ALBUM}" title="重复"></a><a href="{EP}" title="单集"></a>'
        page += f'<a href="https://bad.example/VIDA00000000.shtml" title="站外"></a>'
        for i in range(1, 7):
            url = ALBUM.replace("https:", "http:").replace("12345678", str(12345678+i))
            page += f'<a title="片名 {i}" href="{url}"><img src="{PIC[6:]}"></a>'
        self.read.return_value = page
        first, second = c.search("专辑"), c.search("专辑", 2)
        self.assertEqual([len(first), len(second)], [6, 1])
        self.assertEqual(first[0]["title"], "专辑&一")
        self.assertTrue(all(c.valid_page(r["url"]) and r["pic"] == PIC for r in first + second))
        self.assertTrue(first[-1]["has_more"])
        self.assertFalse(second[-1]["has_more"])
        self.assertEqual(self.read.call_args.kwargs["qtext"], "专辑")

    def test_episodes_preserve_official_order_and_rights(self):
        free = dict(url=EP, title="第一集", guid=GUID, length="00:37:19", vip_flag="0")
        vip = dict(free, url=EP.replace("12345678", "23456789"), vip_flag="1")
        self.read.return_value = listing([free, vip, dict(free, url="https://elsewhere.example/")], 25)
        rows = c.episodes({"id": "VIDA12345678", "title": "测试专辑"}, 2)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["meta"], "00:37:19")
        self.assertFalse(rows[0]["blocked"])
        self.assertTrue(rows[1]["has_more"])
        self.assertTrue(rows[1]["blocked"])
        self.assertEqual(self.read.call_args.kwargs["p"], 2)
        self.assertIsNone(c.play_url(rows[1]))
        self.read.assert_called_once()

    def test_movie_in_other_videos_uses_official_title(self):
        movie = dict(url=EP, title="电影制作特辑", guid=GUID, vip_flag="0")
        self.read.side_effect = [listing([]), listing([movie])]
        rows = c.episodes({"id": "VIDA12345678"})
        self.assertEqual(rows[0]["title"], "电影制作特辑")
        self.assertEqual([a.kwargs["mode"] for a in self.read.call_args_list], [0, 1])

    def test_reject_unknown_identifiers_and_categories_before_io(self):
        for value in ("", "https://example.org/", "VIDA12345678&pub=0", "VIDE12345678"):
            with self.assertRaises(ValueError):
                c.episodes({"id": value})
        for page, kind in ((0, "tv"), (1, "external"), (False, "doc")):
            with self.assertRaises(ValueError):
                c.search("", page, kind)
        self.assertIsNone(c.play_url({"guid": "not-an-id"}))
        self.read.assert_not_called()

    def test_only_the_observed_https_hosts_and_their_relative_paths(self):
        for host in ("hls.cntv.cdn20.com", "hls.cntv.lxdns.com", "newcntv.qcloudcdn.com"):
            main = f"https://{host}/asp/hls/main.m3u8"
            master = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=640x360\n360.m3u8\n"
                      "#EXT-X-STREAM-INF:BANDWIDTH=9000000,RESOLUTION=3840x2160\n4k.m3u8\n")
            self.read.side_effect = [json.dumps(dict(PUBLIC, hls_url=main)), master, MEDIA]
            self.assertTrue(c.valid_stream(main))
            self.assertEqual(c.play_url({"guid": GUID}), main.replace("main", "360"))
            self.assertFalse(c.valid_stream(main.replace("https:", "http:")))
            self.assertFalse(c.valid_stream(main.replace(".com/", ".com.evil.example/")))
        for url in (MAIN.replace("https:", "http:"), MAIN.replace(".com/", ".com.evil.example/"),
                    MAIN.replace(".com/", ".com@evil.example/"), MAIN.replace(".com/", ".com:9000/"),
                    MAIN.replace("cdn20", "other"), MAIN + "#x", MAIN + "\n", MAIN + "\t" + MAIN):
            self.assertFalse(c.valid_stream(url))
        self.assertFalse(c.valid_page(ALBUM + "?q=other"))
        self.assertFalse(c.valid_picture(PIC.replace("p4.", "p4.bad.")))
        self.assertFalse(c.valid_picture(PIC.replace("https:", "http:")))

    def test_no_stream_if_private_preview_or_missing_rights(self):
        for key in ("public", "play", "is_preview", "is_protected", "is_invalid_copyright",
                    "status", "asp_error_code", "ack"):
            for value in (None, "0" if PUBLIC[key] == "1" else "1"):
                response = dict(PUBLIC)
                if value is None:
                    del response[key]
                else:
                    response[key] = value
                self.read.reset_mock()
                self.read.return_value = json.dumps(response)
                self.assertIsNone(c.play_url({"guid": GUID}))
                self.read.assert_called_once()

    def test_never_fetch_key_or_media_and_never_accept_live_or_external_segments(self):
        for playlist in (MEDIA.replace("#EXTINF", "#EXT-X-KEY:METHOD=AES-128\n#EXTINF"),
                         MEDIA.replace("#EXTINF", "#EXT-X-SESSION-KEY:METHOD=AES-128\n#EXTINF"),
                         MEDIA.replace("1.ts", "http://hls.cntv.lxdns.com/part.ts"),
                         MEDIA.replace("1.ts", "//foreign.example/part.ts"),
                         MEDIA.replace("1.ts", "file:///tmp/file.ts"),
                         MEDIA.replace("1.ts", "1.m4s"),
                         MEDIA.replace("#EXT-X-ENDLIST", ""),
                         "#EXTM3U\n#EXT-X-STREAM-INF:RESOLUTION=720x576\nhttps://bad.example/m.m3u8\n"):
            self.read.reset_mock()
            self.read.side_effect = [json.dumps(PUBLIC), playlist]
            self.assertIsNone(c.play_url({"guid": GUID}))
            self.assertEqual(self.read.call_count, 2)
