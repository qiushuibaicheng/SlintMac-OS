"""All requests and credentials are synthetic. Never read the device session."""
from unittest.mock import patch, Mock
import threading
import unittest
from urllib.parse import parse_qs, urlsplit

import bili_source as source
import bili_account
import bili_login
import feed_session as feed


def video(qn=116, codec="avc1.640032", fps="60000/1001", **kwargs):
    return dict(width=1920, height=1080, id=qn, codecs=codec, frameRate=fps,
                baseUrl=f"https://cache.bilivideo.com/{qn}", **kwargs)


URL = "https://cache.bilivideo.com/"
AUDIO = {"id": 30232, "codecs": "mp4a.40.2", "baseUrl": URL + "audio"}


class TestDash(unittest.TestCase):
    def select(self, *tracks):
        return source.select_dash({"dash": {"video": tracks, "audio": [AUDIO]}})

    def test_actual_resolution_breaks_ties_after_high_frame_rate(self):
        high = dict(video(120, "hev1.1.6.L153.90"), width=2560, height=1440)
        slow = dict(high, frameRate="30")
        for w, h in ((2560, 1440), (1440, 2560), (2048, 1536), (2048, 1080)):
            with self.subTest(size=(w, h)):
                self.assertEqual(self.select(video(), dict(high, width=w, height=h)),
                                 URL+"120\t"+AUDIO["baseUrl"])
        self.assertEqual(self.select(video(), slow), URL+"116\t"+AUDIO["baseUrl"])
        self.assertEqual(self.select(video(80, fps=30), slow), URL+"120\t"+AUDIO["baseUrl"])
        self.assertEqual(self.select(dict(high, width=2048, height=858)), URL+"120\t"+AUDIO["baseUrl"])
        self.assertEqual(self.select(dict(video(), height=1088)), URL+"116\t"+AUDIO["baseUrl"])
        self.assertEqual(self.select(video(80, fps=30), video(74)), URL+"80\t"+AUDIO["baseUrl"])

    def test_high_resolution_requires_supported_sdr_profile_and_actual_size(self):
        high = dict(video(120), width=2560, height=1440)
        self.assertEqual(self.select(high), URL+"120\t"+AUDIO["baseUrl"])
        for invalid in (dict(width=3840, height=2160), dict(width=2562, height=1200),
                        dict(height=1442), dict(width=2559), dict(width=0), dict(height=None),
                        dict(id=125), dict(id=126), dict(codecs="hvc1.2.4.L153.90"),
                        dict(codecs="avc1.6E0033"), dict(bitDepth=10), dict(bit_depth="10"),
                        dict(is_hdr=1), dict(hdr=True), dict(colorTransfer=16), dict(color_trc="hlg"),
                        dict(ContentProtection=True), dict(frameRate="120")):
            with self.subTest(fields=invalid):
                self.assertIsNone(self.select(dict(high, **invalid)))
                self.assertEqual(self.select(dict(high, **invalid), video()), URL+"116\t"+AUDIO["baseUrl"])

    def test_same_quality_backup_cdn_before_downgrade(self):
        edge = "https://edge.bilivideo.cn:8082/a"
        audio = dict(AUDIO, baseUrl=edge, backupUrl=["https://example.org/a", AUDIO["baseUrl"]])
        data = {"dash": {"video": [{**video(), "baseUrl": edge}], "audio": [audio]}}
        self.assertEqual(source.select_dash(data), edge+"\t"+AUDIO["baseUrl"])
        self.assertIsNone(source._dash_url({"baseUrl": "https://edge.bilivideo.cn:8081/a"}))

    def test_uses_actual_grants_and_respects_display_limits(self):
        invalid = [{**video(), "width": 1922}, video(120), video(116, "av01.0.08M.08"),
                   video(116, "hev1.2.4.L120"), video(116, fps=120), video(116, drm=True),
                   {**video(), "baseUrl": "https://bad.bilivideo.com.example/secret"}]
        data = {"dash": {"video": invalid + [video(80, fps=30)], "audio": [AUDIO]}}
        self.assertEqual(source.select_dash(data), URL+"80\t"+URL+"audio")
        data["dash"]["video"].append(video())
        self.assertEqual(source.select_dash(data), URL+"116\t"+URL+"audio")
        self.assertIsNone(source.select_dash(dict(data, is_drm=True)))
        data["dash"]["audio"] = [dict(AUDIO, codecs="ec-3")]
        self.assertIsNone(source.select_dash(data))

    def test_dash_is_account_only(self):
        data = {"dash": {"video": [video()], "audio": [AUDIO]}}
        with patch.object(bili_account, "get_json", return_value={"code": 0, "data": data}) as request, \
             patch.object(bili_account, "active", return_value=True) as active, \
             patch.object(source.urllib.request, "urlopen") as public:
            public.return_value.read.return_value = b'{"data":{"durl":[{"url":"mux"}]}}'
            self.assertIn("\t", source.fetch_bili_play_url("BV0123456789", "42"))
            query = parse_qs(urlsplit(request.call_args.args[0]).query)
            self.assertEqual((query["qn"], query["fnval"], query["fourk"]), (["120"], ["144"], ["1"]))
            public.assert_not_called()
            self.assertEqual(source.fetch_bili_play_url("BV0123456789", "42", progressive=True), "mux")
            active.return_value = False
            self.assertEqual(source.fetch_bili_play_url("BV0123456789", "42"), "mux")
            self.assertEqual(request.call_count, 1)

    def test_only_unsupported_4k_tracks_keep_public_fallback(self):
        data = {"dash": {"video": [dict(video(120), width=3840, height=2160)], "audio": [AUDIO]}}
        with patch.object(bili_account, "get_json", return_value={"code": 0, "data": data}), \
             patch.object(bili_account, "active", return_value=True), \
             patch.object(source.urllib.request, "urlopen") as public:
            public.return_value.read.return_value = b'{"data":{"durl":[{"url":"mux"}]}}'
            self.assertEqual(source.fetch_bili_play_url("BV0123456789", "42"), "mux")
            self.assertIn("qn=64", public.call_args.args[0].full_url)

    def test_protocol_and_resume(self):
        pair = URL+"116\t"+URL+"audio"
        self.assertFalse(feed.media_url(pair))
        for malformed in (pair+"\nquit", pair+"\t"+URL, URL+"\tfile:///tmp/other", pair+" "):
            self.assertFalse(feed.media_url(malformed, dash=True))
        info = dict(source="bili", url=pair, page=3, index=0, mode="recommend",
                    items=[dict(bvid="current")], history={"2": [dict(bvid="prior")]})
        p = feed.Playlist(info)
        out = []
        session = feed.Session(p, out.append)
        session.start()
        self.assertEqual(out[0], "play 1 0 0 " + pair)
        with patch("builtins.print"):
            session.event("stream 1 1920 1080 59.940 dash")
            session.event("stream 3 1280 720 30.000 mux")
        self.assertEqual(session.quality, "1920 × 1080 · 59.94 fps")
        with patch.object(bili_account, "recommend", return_value=[dict(bvid="next")]) as recommend, \
             patch.object(source, "fetch_bili_play_url", return_value=pair), \
             patch.object(feed.Playlist, "_ahead"):
            nxt = p.neighbour(p.first, 1)
            recommend.assert_called_once_with(4, exclude={"prior", "current"})
            self.assertEqual(nxt.page, 4)
            self.assertEqual(p.neighbour(p.first, -1).rows[0]["bvid"], "prior")
            self.assertNotIn("audio", str(p.resume(nxt, "")))
            self.assertEqual(p.resume(nxt, "")["mode"], "recommend")


class TestLogin(unittest.TestCase):
    def setUp(self):
        self.app = Mock(bili_account="", bili_login_open=False, bili_login_ready=False)
        self.login = bili_login.Login(Mock(), Mock())
        self.enterContext(patch.object(bili_account, "cancel"))
        self.enterContext(patch.object(threading, "Thread"))

    def test_refresh_drops_old_login_and_cancel_hides_image(self):
        self.login.action(self.app, "login")
        old = self.login.token
        self.login.event(self.app, ("account", old, "qr", "test"))
        self.assertTrue(self.app.bili_login_ready)
        self.login.action(self.app, "refresh")
        self.assertTrue(old.is_set())
        self.assertFalse(self.app.bili_login_ready)
        self.login.event(self.app, ("account", old, "ok", ""))
        self.app._load_feed.assert_not_called()
        self.login.action(self.app, "close")
        self.assertFalse(self.app.bili_login_open)
        self.assertIsNone(self.login.token)

    def test_new_login_loads_personal_and_signout_clears_recommendations(self):
        self.login.action(self.app, "recommend")
        self.login.event(self.app, ("account", self.login.token, "ok", ""))
        self.app._load_feed.assert_called_once_with("", 1, True)
        self.login.event(self.app, ("account", self.login.token, "status", "test-user"))
        self.assertEqual(self.app.bili_account, "test-user")
        self.login.action(self.app, "logout")
        self.login.event(self.app, ("account", self.login.token, "logout", ""))
        self.assertEqual(self.app.bili_account, "")
        self.app._forget_account.assert_called_once()

