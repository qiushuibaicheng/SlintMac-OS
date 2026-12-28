"""No live network or account required."""
import json
import unittest
from unittest.mock import patch

import bili_source as b


class TestBiliSource(unittest.TestCase):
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
