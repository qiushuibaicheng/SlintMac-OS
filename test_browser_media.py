"""Offline board detection and WebKit media negotiation. No GI or device I/O."""
import unittest
from unittest.mock import Mock, call, patch

import browser_media as media


class ProfileTest(unittest.TestCase):
    def test_matching_uses_whole_device_tree_entries_in_order(self):
        tree = Mock()
        for data in (b"vendor,box\0rockchip,rk3528\0", b"rockchip,rk3528"):
            tree.read_bytes.return_value = data
            self.assertIs(media.platform_profile(tree), media.RK3528)
        for data in (b"", b"rockchip,rk3528a\0", b"other,rk3528\0",
                     b"vendor,box\0rockchip,rk3588\0", b"\xffrockchip,rk3528\0"):
            with self.subTest(data=data):
                tree.read_bytes.return_value = data
                self.assertIs(media.platform_profile(tree), media.SYSTEM)
        tree.read_bytes.side_effect = PermissionError
        self.assertIs(media.platform_profile(tree), media.SYSTEM)

    def test_new_board_can_override_a_family_compatible_entry(self):
        tree = Mock()
        tree.read_bytes.return_value = b"vendor,next\0rockchip,rk3528\0"
        newer = media.MediaProfile(decoder="new", hardware=frozenset({"av1"}))
        with patch.dict(media.PROFILES, {b"vendor,next": newer}):
            self.assertIs(media.platform_profile(tree), newer)
        self.assertIs(media.platform_profile(tree), media.RK3528)

    def test_only_measured_slow_codec_on_verified_tv_with_an_alternative(self):
        for mode in ("1360x768", "1280x720", "1920x1080"):
            with self.subTest(mode=mode):
                for actual in ({"h264"}, {"hevc"}, {"h264", "hevc"}):
                    self.assertEqual(media.RK3528.guard(mode, actual), {"av1"})
                for actual in (set(), {"vp9"}, {"av1"}, {"h264", "av1"}):
                    self.assertFalse(media.RK3528.guard(mode, actual))
                self.assertFalse(media.SYSTEM.guard(mode, {"h264", "hevc"}))
        for mode in ("2048x1536", "1366x768", "3840x2160", "", None):
            self.assertFalse(media.RK3528.guard(mode, {"h264", "hevc"}))

    def test_a_new_hardware_capability_needs_an_active_decoder(self):
        newer = media.RK3528._replace(hardware=media.RK3528.hardware | {"av1"})
        self.assertEqual(newer.guard("1360x768", {"h264", "hevc"}), {"av1"})
        self.assertFalse(newer.guard("1360x768", {"h264", "hevc", "av1"}))
        unmeasured = media.MediaProfile(hardware=newer.hardware, tv_modes=media.TV_MODES)
        self.assertFalse(unmeasured.guard("1360x768", {"h264"}))


class CodecPolicyTest(unittest.TestCase):
    AV1 = 'video/mp4; codecs="av01*":video/webm; codecs="av01*"'

    def policy(self, initial=None, guarded=("av1",)):
        settings = Mock()
        settings.get_media_content_types_requiring_hardware_support.return_value = initial
        self.change = settings.set_media_content_types_requiring_hardware_support
        return media.TVCodecPolicy(settings, guarded)

    def test_av1_guard_precedes_the_first_page_and_does_not_filter_vp9(self):
        policy = self.policy()
        self.assertTrue(policy.enabled)
        self.assertTrue(policy.active)
        self.change.assert_called_once_with(self.AV1)
        for url in ("https://www.example.org/", "http://nas:8096/", "https://www.bilibili.com/",
                    "https://other.test/watch", "about:blank"):
            policy.update(url)
            self.assertTrue(policy.active)
            self.assertFalse(policy.compatible)
        self.change.assert_called_once_with(self.AV1)

    def test_compatibility_restores_previous_setting_and_survives_reload(self):
        prior = 'video/foo; codecs="x*"'
        policy = self.policy(prior)
        self.assertTrue(policy.toggle("https://TV.Example.org/watch?v=1"))
        for url in ("https://tv.example.org:443/watch?v=1", "https://tv.example.org/next#part2"):
            policy.update(url)
            self.assertTrue(policy.compatible)
            self.assertFalse(policy.active)
        self.assertTrue(policy.toggle("https://tv.example.org/"))
        self.assertTrue(policy.active)
        self.assertFalse(policy.compatible)
        self.assertEqual(self.change.call_args_list,
                         [call(prior + ":" + self.AV1), call(prior), call(prior + ":" + self.AV1)])

    def test_cross_origin_navigation_revokes_compatibility_even_on_return(self):
        original = "https://tv.example.org/watch"
        for other in ("https://tv.example.org:444/", "https://tv.example.org:0/",
                      "http://tv.example.org:443/",
                      "https://sub.tv.example.org/", "https://other.test/", "about:blank", None):
            with self.subTest(other=other):
                policy = self.policy()
                self.assertTrue(policy.toggle(original))
                policy.update(other)
                policy.update(original)
                self.assertFalse(policy.compatible)
                self.assertTrue(policy.active)
                self.assertEqual(self.change.call_args_list, [call(self.AV1), call(""), call(self.AV1)])

    def test_lan_ipv6_default_port_and_non_network_pages(self):
        policy = self.policy()
        self.assertTrue(policy.toggle("http://[::1]:80/"))
        policy.update("http://[::1]/next")
        self.assertTrue(policy.compatible)
        for url in (None, "about:blank", "file:///tmp/video", "https:///bad",
                    "https://user@host/", "https://host:99999/", "https://[::1"):
            with self.subTest(url=url):
                self.assertFalse(policy.toggle(url))
                self.assertFalse(policy.compatible)
                self.assertTrue(policy.active)

    def test_missing_webkit_api_or_no_applicable_rule_is_a_noop(self):
        for settings, guarded in ((object(), {"av1"}), (Mock(), ()), (Mock(), {"unsupported"})):
            policy = media.TVCodecPolicy(settings, guarded)
            policy.update("https://example.org/")
            self.assertFalse(policy.enabled)
            self.assertFalse(policy.active)
            self.assertFalse(policy.toggle("https://example.org/"))
            if isinstance(settings, Mock):
                settings.set_media_content_types_requiring_hardware_support.assert_not_called()


if __name__ == "__main__":
    unittest.main()
