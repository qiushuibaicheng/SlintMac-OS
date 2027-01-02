"""Do not use real WebKit processes or alter system limits."""
import io
import unittest
from unittest.mock import Mock, patch

from browser_media import RK3528, SYSTEM
from browser_memory import available_mib, compact_tv, make_context


class MemoryPolicyTest(unittest.TestCase):
    def test_available_memory_includes_reclaimable_cache(self):
        source = Mock()
        source.open.return_value = io.StringIO("MemFree: 2 kB\nMemAvailable: 614400 kB\n")
        self.assertEqual(available_mib(source), 600)
        source.open.return_value = io.StringIO("MemAvailable: invalid\n")
        self.assertIsNone(available_mib(source))
        source.open.side_effect = OSError()
        self.assertIsNone(available_mib(source))

    def test_television_only_with_low_ram(self):
        for profile, mode, mib, compact in (
            (RK3528, "1360x768", 1960, True), (RK3528, "1920x1080", 2048, True),
            (RK3528, "1360x768", 4096, False), (RK3528, "2048x1536", 1960, False),
            (SYSTEM, "1360x768", 1960, False)
        ):
            with patch("browser_memory.os.sysconf", create=True, side_effect=[mib*256, 4096]):
                self.assertIs(compact_tv(profile, mode), compact)

    def test_defaults_when_pressure_api_missing_or_screen_ineligible(self):
        web = Mock()
        for compact, api in ((True,None), (False,Mock())):
            web.MemoryPressureSettings = api
            self.assertIs(make_context(web,compact),web.WebContext.get_default.return_value)
        web.WebContext.assert_not_called()
        web.WebsiteDataManager.set_memory_pressure_settings.assert_not_called()

    def test_separate_process_settings_do_not_kill_active_page(self):
        web = Mock()
        net, page = Mock(), Mock()
        for policy in (net, page):
            policy.get_memory_limit.return_value = 1960
        web.MemoryPressureSettings.new.side_effect = (net, page)
        make_context(web, True)
        web.WebsiteDataManager.set_memory_pressure_settings.assert_called_once_with(net)
        web.WebContext.assert_called_once_with(memory_pressure_settings=page)
        net.set_memory_limit.assert_called_once_with(512)
        page.set_memory_limit.assert_called_once_with(1960)
        page.set_conservative_threshold.assert_called_once_with(.40)
        net.set_conservative_threshold.assert_called_once_with(.33)
        for policy in (net, page):
            policy.set_poll_interval.assert_not_called()
            policy.set_strict_threshold.assert_called_once_with(.50)
            policy.set_kill_threshold.assert_called_once_with(0)
