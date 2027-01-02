"""No live network or account required."""
import json
import unittest
from unittest.mock import MagicMock, patch

import bili_source as b


class TestBiliSource(unittest.TestCase):
    @patch.object(b.urllib.request, "urlopen")
    def test_search_plays_the_first_page_without_requiring_video_details(self, request):
        pages = MagicMock()
        pages.__enter__.return_value.read.return_value = b'{"data":[{"cid":12},{"cid":34}]}'
        playable = MagicMock()
        playable.read.return_value = b'{"data":{"durl":[{"url":"mux"}]}}'
        request.side_effect = [pages, playable]
        self.assertEqual(b.fetch_bili_play_url("BV0123456789", "", progressive=True), "mux")
        first, second = [c.args[0].full_url for c in request.call_args_list]
        self.assertIn("/x/player/pagelist?", first)
        self.assertIn("&cid=12&", second)

    @patch.object(b.urllib.request, "urlopen")
    def test_missing_page_list_retains_detail_fallback_and_validates_cid(self, request):
        detail = MagicMock()
        detail.__enter__.return_value.read.side_effect = [b'{"data":{"cid":72}}', b'{"data":{"cid":"1&qn=2"}}']
        request.side_effect = [OSError(), detail, OSError(), detail]
        self.assertEqual(b._first_cid("BV0123456789"), "72")
        self.assertIn("/x/web-interface/view?", request.call_args.args[0].full_url)
        self.assertIsNone(b.fetch_bili_play_url("BV0123456789", "", progressive=True))
        self.assertEqual(request.call_count, 4)

    @patch.object(b.urllib.request, "urlopen")
    def test_public_picker_skips_paid_without_ending_early(self, request):
        raw = [dict(bvid=f"BV{i}", cid=i, rights={"pay": int(i == 1)},
                    is_upower_exclusive=i == 10) for i in range(1, 19)]
        request.return_value.read.return_value = json.dumps(
            {"data": {"list": raw, "no_more": False}}).encode()
        groups = [b.fetch_bili_popular(i) for i in range(1, 4)]
        self.assertEqual([len(batch) for batch in groups], [6, 5, 5])
        self.assertTrue(all(batch[-1]["has_more"] for batch in groups))
        self.assertEqual([v["bvid"] for batch in groups for v in batch],
                         [f"BV{i}" for i in range(2, 19) if i != 10])
        b.fetch_bili_popular(4)
        self.assertIn("pn=2", request.call_args.args[0].full_url)

    @patch.object(b.urllib.request, "urlopen")
    def test_missing_public_stream_can_be_skipped(self, request):
        request.return_value.read.return_value = b'{"code": -404, "data": null}'
        self.assertIsNone(b.fetch_bili_play_url("BV0123456789", "1", progressive=True))
