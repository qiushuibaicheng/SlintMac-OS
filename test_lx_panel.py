"""Offline source manager tests. Real temporary store, no script engine or network."""
from collections import deque
from dataclasses import replace
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import lx_panel
from lx_store import Store


LINK = "https://source.invalid/private-path/test.js?token=secret"
LOCAL, ONLINE, NEW = "// private-local", "// private-online", "// private-update"
INFO = dict(name="示例甲", version="1.0", author="作者", description="测试说明",
            platforms=["local", "kw"])


class Sources(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(Path(folder) / "registry")
        self.a = SimpleNamespace(ip_text="192.0.2.1", wg_ip_text="")
        self.panel = SimpleNamespace(ui=self.a, slint=SimpleNamespace(Image=Mock(), ListModel=list),
                                     action=Mock())
        self.jobs = deque()

        # Control the gap between worker completion and the UI's next poll.
        def thread(target, args=(), **kwargs):
            return SimpleNamespace(start=lambda: self.jobs.append(lambda: target(*args)))

        self.enterContext(patch.object(lx_panel, "threading",
                                       SimpleNamespace(Thread=thread, Event=threading.Event)))
        self.enterContext(patch.object(lx_panel, "_qr", lambda url, out: out.put((url, b"qr"))))
        self.names = self.enterContext(patch.object(lx_panel.lx_import, "local_names",
                                                    return_value=("示例.js",)))
        self.read = self.enterContext(patch.object(lx_panel.lx_import, "read_local", return_value=LOCAL))
        self.fetch = self.enterContext(patch.object(lx_panel.lx_import, "fetch", return_value=ONLINE))
        self.run_script = self.enterContext(patch.object(lx_panel.lx_host, "run", return_value=INFO))
        self.m = lx_panel.Manager(self.panel, self.store)
        self.addCleanup(self.m.close)

    def drain(self):
        self.m.poll()
        while self.jobs:
            self.jobs.popleft()()
            self.m.poll()
        self.assertFalse(self.a.src_busy)
        for secret in ("private-path", "token=", "secret", "// private-"):
            self.assertNotIn(secret, str(vars(self.a)))

    def act(self, name, n=0):
        self.m.action("src-" + name, n)
        self.drain()

    def paste(self, text=LINK):
        self.m.phone({"action": "type", "text": text, "enter": True})
        self.m.phone({"key": "Return"})
        self.drain()

    def test_local_paging_preview_and_commit_start_disabled(self):
        self.names.return_value = tuple(f"示例{i}.js" for i in range(7))
        self.act("open")
        self.act("local")
        self.assertEqual((self.a.src_mode, self.a.src_total), (3, 7))
        self.assertEqual(self.a.src_labels, list(self.names.return_value[:5]))
        self.act("page", 1)
        self.act("page", 1)
        self.assertEqual(self.a.src_offset, 5)
        self.assertEqual(self.a.src_labels, ["示例5.js", "示例6.js"])
        for stale in (-1, 1, 7):
            self.act("row", stale)
        self.read.assert_not_called()
        self.act("row", 6)
        self.read.assert_called_once_with("示例6.js")
        self.assertEqual((self.a.src_mode, self.a.src_title), (4, "示例甲"))
        self.assertIn("kw", self.a.src_detail)
        self.assertEqual(self.store.list(), ())
        self.act("commit")
        self.assertEqual(self.a.src_mode, 5)
        self.assertFalse(self.a.src_selected or self.a.src_online)
        item, = self.store.list()
        self.assertEqual((item.code, item.platforms, item.url), (LOCAL, ("local", "kw"), ""))
        self.assertIsNone(self.store.active())
        self.fetch.assert_not_called()

    def test_phone_is_manual_host_only_and_clear_or_back_forgets_link(self):
        self.act("open")
        self.act("online")
        self.assertTrue(self.a.src_has_qr)
        for bad in ("file:///private-path", "https://user:secret@source.invalid/x",
                    "https://source.invalid/" + "x" * 4097):
            self.paste(bad)
            self.assertFalse(self.a.src_origin)
            self.act("check")
        self.paste()
        self.assertEqual(self.a.src_origin, "source.invalid")
        self.act("clear")
        self.assertFalse(self.a.src_origin or self.m.link)
        self.paste()
        self.act("back")
        self.assertEqual(self.a.src_mode, 1)
        self.assertFalse(self.m.link or self.a.src_origin or self.a.src_has_qr)
        self.fetch.assert_not_called()
        self.run_script.assert_not_called()
        self.assertEqual(self.store.list(), ())

    def test_repository_web_page_cannot_be_submitted_as_script(self):
        self.act("open")
        self.act("online")
        self.paste("https://github.com/example/project")
        self.assertFalse(self.a.src_origin)
        self.assertIn("Raw",self.a.src_tip)
        self.act("check")
        self.fetch.assert_not_called()
        self.paste("https://raw.githubusercontent.com/example/project/main/music.js")
        self.assertEqual(self.a.src_origin,"raw.githubusercontent.com")
        self.fetch.assert_not_called()

    def test_library_import_refresh_and_toggle_never_execute_scripts(self):
        with patch.object(lx_panel.music_online,"read",return_value=(object(),)) as read:
            self.act("open")
            self.act("online")
            for ext in ("m3u", "m3u8", "JSON"):
                self.paste(LINK.replace(".js?", "."+ext+"?"))
                self.assertEqual(self.a.src_origin,"source.invalid")
                self.assertIn("曲库",self.a.src_tip)
            read.assert_not_called()
            self.act("check")
            self.assertEqual(read.call_count,1)
            self.assertEqual((self.a.src_mode,self.a.src_origin),(4,"在线曲库"))
            self.assertEqual(self.store.list(),())
            self.assertIn("1 首", self.a.src_detail)
            self.act("commit")
            self.assertIsNone(self.store.active())
            self.act("toggle")
            old = self.store.active()
            self.assertTrue(lx_panel.music_online.direct(old))
            self.assertIn("在线曲库",self.a.src_notes[0])
            self.assertEqual(read.call_count,1)
            self.act("row")
            self.act("local")
            self.assertEqual(self.a.src_mode,5)
            read.return_value = (object(),object())
            self.act("update")
            self.assertEqual(self.a.src_mode,7)
            self.assertIn("2 首",self.a.src_detail)
            self.assertEqual(self.store.active(),old)
            self.act("confirm")
            updated = self.store.active()
            self.assertEqual((updated.id,updated.version),(old.id,"2 首"))
            self.act("toggle")
            self.assertIsNone(self.store.active())
            self.act("row")
            self.act("delete")
            self.assertEqual(self.store.list(),(replace(updated,enabled=False),))
            self.act("confirm")
            self.assertEqual(self.store.list(),())
        self.run_script.assert_not_called()
        self.fetch.assert_not_called()

    def test_phone_ack_and_live_address_do_not_expose_draft(self):
        self.store.put(ONLINE,INFO,LINK)
        self.act("open")
        self.act("row")
        self.act("bind")
        self.assertEqual(self.a.src_phone,"http://192.0.2.1:8891/bind")
        self.act("zoom",1)
        self.assertTrue(self.a.src_zoom)
        self.act("back")
        self.assertEqual(self.a.src_mode,8)
        self.assertFalse(self.a.src_zoom)
        self.act("zoom",1)
        failed = self.m.phone({"action":"type","text":"中文测试"})
        self.assertFalse(failed["ok"] or self.a.src_zoom or self.a.src_origin)
        self.assertTrue(failed["private"])
        self.assertEqual(self.a.src_received,4)
        self.assertNotIn("中文测试",str(failed)+str(vars(self.a)))
        self.act("clear")
        self.assertFalse(self.a.src_received)
        self.assertIn("脚本",self.m.phone({"action":"type","text":LINK})["error"])
        link = "http://192.168.2.20:9000/中文.m3u8?token=secret"
        ack = self.m.phone({"action":"type","text":link,"enter":True})
        self.assertTrue(ack["ok"] and ack["private"])
        self.assertIn("检查曲库",ack["detail"])
        self.assertNotIn("secret",str(ack))
        self.a.ip_text = "192.0.2.2"
        self.drain()
        self.assertEqual(self.a.src_phone,"http://192.0.2.2:8891/bind")
        self.assertEqual(self.m.link,link)
        self.assertEqual(self.a.src_origin,"192.168.2.20")
        self.assertTrue(self.a.src_has_qr)
        self.fetch.assert_not_called()
        self.run_script.assert_not_called()

    def test_binding_needs_check_and_confirm_does_not_run_js_or_change_selection(self):
        old = self.store.put(ONLINE,INFO,LINK)
        self.store.select(old.id)
        active = self.store.active()
        url = "https://library.invalid/private-path/list.json?token=secret"
        self.act("open")
        self.act("row")
        self.act("bind")
        self.assertEqual((self.a.src_mode,self.a.src_origin),(8,""))
        self.assertTrue(self.a.src_has_qr)
        with patch.object(lx_panel.music_online,"read",return_value=(object(),object())) as read:
            for bad in (LINK, "file:///private-path.json", "https://user:secret@host.invalid/l.m3u"):
                self.paste(bad)
                self.assertFalse(self.a.src_origin)
                self.act("check")
            self.paste(url)
            self.act("clear")
            self.assertFalse(self.m.link or self.a.src_origin)
            self.paste(url)
            self.assertEqual(self.a.src_origin,"library.invalid")
            read.assert_not_called()
            self.act("check")
            read.assert_called_once()
            self.assertEqual(read.call_args.args[::2],(url,active))
            self.assertFalse(self.m.link or self.a.src_has_qr)
            self.assertEqual(self.a.src_mode,9)
            self.assertIn("2 首",self.a.src_detail)
            self.assertIn("library.invalid",self.a.src_detail)
            self.assertEqual(self.store.active(),active)
            self.act("confirm")
        saved = self.store.active()
        self.assertEqual(saved,replace(active,binding=url))
        self.assertEqual(lx_panel.music_online.location(saved),url)
        self.assertEqual((self.a.src_mode,self.a.src_origin),(5,"已关联曲库"))
        self.act("back")
        self.assertIn("已关联曲库",self.a.src_notes[0])
        self.act("row")
        self.act("unbind")
        self.assertEqual(self.a.src_mode,10)
        self.act("back")
        self.assertEqual(self.store.active(),saved)
        self.act("unbind")
        self.act("confirm")
        self.assertEqual(self.store.active(),active)
        self.assertEqual((self.a.src_mode,self.a.src_origin),(5,"仅解析"))
        self.run_script.assert_not_called()
        self.fetch.assert_not_called()

    def test_binding_failure_and_cancellation_preserve_previous_connection(self):
        old = self.store.put(LOCAL,INFO)
        linked = self.store.bind(old,"https://old.invalid/list.m3u8")
        self.act("open")
        self.act("row")
        self.act("bind")
        self.paste(LINK.replace(".js?",".m3u?"))
        with patch.object(lx_panel.music_online,"read",side_effect=OSError(LINK)):
            self.act("check")
            self.assertEqual(self.a.src_mode,8)
            self.assertTrue(self.a.src_tip)
        with patch.object(lx_panel.music_online,"read",return_value=(object(),)):
            self.m.action("src-check",0)
            self.jobs.popleft()()
            self.act("back")
            self.assertEqual(self.a.src_mode,5)
            self.assertFalse(self.m.link or self.m.candidate or self.a.src_has_qr)
            self.act("bind")
            self.paste(LINK.replace(".js?",".m3u8?"))
            self.act("check")
            self.m.action("src-confirm",0)
            self.act("back")
        self.assertEqual(self.store.list(),(linked,))
        self.act("row")
        self.read.return_value = NEW
        self.act("local")
        self.act("row")
        self.assertIn("解除",self.a.src_tip)
        self.act("confirm")
        self.assertFalse(self.store.list()[0].binding)

    def test_direct_and_declared_sources_reject_manual_binding(self):
        url = "https://library.invalid/list.m3u"
        self.store.put(lx_panel.music_online.descriptor(url),dict(INFO,platforms=["library"]),url)
        self.store.put("/**\n * @library list.json\n */\n"+ONLINE,INFO,LINK)
        self.store.put("/*!\n * @library https://wrong.invalid/list.json\n */\n"+ONLINE,INFO,LINK)
        self.act("open")
        for i in range(3):
            self.act("row",i)
            self.act("bind")
            self.assertEqual(self.a.src_mode,5)
            self.assertNotIn(self.a.src_origin,("仅解析","已关联曲库"))
            self.act("back")

    def test_library_probe_failure_or_cancel_keeps_old_source(self):
        old = self.store.put(LOCAL,INFO)
        self.store.select(old.id)
        self.act("open")
        self.act("online")
        self.paste(LINK.replace(".js?", ".m3u?"))
        with patch.object(lx_panel.music_online,"read",side_effect=OSError(LINK)):
            self.act("check")
            self.assertEqual(self.a.src_mode,2)
            self.assertTrue(self.a.src_tip)
        with patch.object(lx_panel.music_online,"read",return_value=(object(),)):
            self.m.action("src-check",0)
            self.jobs.popleft()()
            self.act("back")
        self.assertEqual(self.a.src_mode,1)
        self.assertEqual(self.store.active().id,old.id)
        self.assertIsNone(self.m.candidate)
        self.fetch.assert_not_called()
        self.run_script.assert_not_called()

    def test_script_with_catalogue_needs_same_origin_and_no_early_requests(self):
        self.act("open")
        with patch.object(lx_panel.music_online,"read") as read:
            for binding,kind in (("https://other.invalid/catalog.json","仅解析"),
                                 ("lists/mine.json?token=secret","脚本和曲库")):
                self.fetch.return_value = "/**\n * @library "+binding+"\n */\n"+ONLINE
                self.act("online")
                self.paste()
                self.act("check")
                self.assertEqual(self.a.src_origin,kind)
                self.assertIn("曲库" if kind=="脚本和曲库" else "双击",self.a.src_tip)
                self.act("back")
            read.assert_not_called()

    def test_online_requires_preview_then_explicit_update_confirmation(self):
        self.act("open")
        self.act("online")
        self.paste()
        self.fetch.assert_not_called()
        self.act("check")
        self.assertEqual(self.fetch.call_args.args[0], LINK)
        self.assertFalse(self.m.link or self.a.src_has_qr)
        self.assertIn("source.invalid", self.a.src_detail)
        self.assertEqual(self.a.src_mode, 4)
        self.assertEqual(self.store.list(), ())
        self.act("commit")
        item, = self.store.list()
        self.assertEqual((item.code, item.enabled, item.url), (ONLINE, False, LINK))
        self.assertTrue(self.a.src_online)
        self.act("update")
        self.assertEqual(self.a.src_mode, 5)
        self.assertTrue(self.a.src_tip)
        self.fetch.return_value = NEW
        self.run_script.return_value = dict(INFO, version="2.0")
        self.act("update")
        self.assertEqual(self.a.src_mode, 7)
        self.assertIn("1.0", self.a.src_detail)
        self.assertIn("2.0", self.a.src_detail)
        self.assertEqual(self.store.list(), (item,))
        self.act("confirm")
        new, = self.store.list()
        self.assertEqual((new.id, new.url, new.code, new.enabled), (item.id, LINK, NEW, False))
        self.assertEqual(new.platforms, ("local", "kw"))
        self.read.assert_not_called()

    def test_enable_switch_failure_and_disable(self):
        first = self.store.put(LOCAL, INFO)
        second = self.store.put(ONLINE, dict(INFO, name="示例乙"), LINK)
        self.act("open")
        self.act("row", 0)
        self.act("toggle")
        self.assertEqual(self.store.active().id, first.id)
        self.assertIn("当前启用", self.a.src_notes[0])
        self.act("row", 1)
        self.run_script.side_effect = lx_panel.lx_host.ScriptError("脚本未通过验证")
        self.act("toggle")
        self.assertTrue(self.a.src_tip)
        self.assertEqual(self.store.active().id, first.id)
        self.run_script.side_effect = None
        self.act("toggle")
        self.assertEqual(self.store.active().id, second.id)
        self.assertEqual([t.enabled for t in self.store.list()], [False, True])
        self.act("row", 1)
        self.assertTrue(self.a.src_selected)
        self.run_script.reset_mock()
        self.act("toggle")
        self.assertIsNone(self.store.active())
        self.run_script.assert_not_called()
        self.fetch.assert_not_called()

    def test_manual_update_keeps_selection_and_delete_needs_confirmation(self):
        item = self.store.put(LOCAL, INFO)
        self.store.select(item.id)
        previous = self.store.active()
        self.read.return_value = NEW
        self.run_script.return_value = dict(INFO, version="2.0", platforms=["local"])
        self.act("open")
        self.act("row", 0)
        self.act("local")
        self.act("row", 0)
        self.assertEqual(self.a.src_mode, 7)
        self.act("back")
        self.assertEqual(self.a.src_mode, 5)
        self.assertEqual(self.store.active(), previous)
        self.act("local")
        self.act("row", 0)
        self.act("confirm")
        updated = self.store.active()
        self.assertEqual((updated.id, updated.code, updated.version), (item.id, NEW, "2.0"))
        self.assertEqual(updated.platforms, ("local",))
        self.act("delete")
        self.assertEqual(self.a.src_mode, 6)
        self.act("back")
        self.assertEqual(self.store.active(), updated)
        self.act("delete")
        self.act("confirm")
        self.assertEqual((self.a.src_mode, self.a.src_total), (1, 0))
        self.assertEqual(self.store.list(), ())
        self.fetch.assert_not_called()

    def test_cancel_discards_pending_preview_and_queued_write(self):
        self.act("open")
        self.act("online")
        self.paste()
        self.m.action("src-check", 0)
        self.m.action("src-check", 0)
        self.assertTrue(self.a.src_busy)
        self.jobs.popleft()()  # Completed preview still waiting for poll().
        self.act("back")
        self.assertEqual(self.fetch.call_count, 1)
        self.assertEqual(self.a.src_mode, 1)
        self.assertIsNone(self.m.candidate)
        self.act("local")
        self.act("row", 0)
        self.m.action("src-commit", 0)
        self.assertTrue(self.a.src_busy)
        self.act("back")
        self.assertEqual(self.store.list(), ())
        self.assertEqual(self.a.src_mode, 1)
        self.act("local")
        self.act("inbox")
        self.panel.action.assert_called_once_with("inbox", 0)
        self.assertEqual(self.a.src_mode, 0)

    def test_unexpected_fetch_error_does_not_echo_private_url(self):
        self.fetch.side_effect = OSError(LINK)
        self.act("open")
        self.act("online")
        self.paste()
        self.act("check")
        self.assertEqual(self.a.src_mode, 2)
        self.assertTrue(self.a.src_tip)
        self.assertEqual(self.store.list(), ())
        self.run_script.assert_not_called()

    def test_close_ignores_late_qr_and_failed_probe(self):
        self.act("open")
        self.m.action("src-online", 0)
        self.m.phone({"action": "type", "text": LINK})
        self.fetch.side_effect = lx_panel.lx_import.SourceError("旧请求已取消")
        self.m.action("src-check", 0)
        self.m.close()
        self.drain()
        self.assertFalse(self.a.src_mode or self.a.src_tip or self.a.src_has_qr)
        self.assertFalse(self.m.link or self.a.src_origin or self.a.src_phone)
        self.assertEqual(self.store.list(), ())
        self.run_script.assert_not_called()

    def test_cancel_queued_switch_keeps_active_source(self):
        current = self.store.put(LOCAL, INFO)
        self.store.put(ONLINE, dict(INFO, name="示例乙"), LINK)
        self.store.select(current.id)
        self.act("open")
        self.act("row", 1)
        self.m.action("src-toggle", 0)
        self.act("back")
        self.assertEqual(self.store.active().id, current.id)
        self.run_script.assert_not_called()
        self.fetch.assert_not_called()

    def test_back_after_commit_before_poll_reloads_updated_or_deleted_item(self):
        self.store.put(LOCAL, INFO)
        self.read.return_value = NEW
        self.run_script.return_value = dict(INFO, version="3.0")
        self.act("open")
        self.act("row", 0)
        self.act("local")
        self.act("row", 0)
        self.m.action("src-confirm", 0)
        self.jobs.popleft()()  # The atomic replace won the race with Back.
        self.assertEqual(self.store.list()[0].version, "3.0")
        self.assertTrue(self.a.src_busy)
        self.act("back")
        self.assertEqual(self.a.src_mode, 1)
        self.assertIn("3.0", self.a.src_notes[0])
        self.assertIsNone(self.m.current)

        self.act("row", 0)
        self.act("delete")
        self.m.action("src-confirm", 0)
        self.jobs.popleft()()  # Deletion finished too, before the UI polled.
        self.assertEqual(self.store.list(), ())
        self.assertTrue(self.a.src_busy)
        self.act("back")
        self.assertEqual((self.a.src_mode, self.a.src_total), (1, 0))
        self.assertEqual(self.a.src_labels, [])
        self.assertIsNone(self.m.current)


if __name__ == "__main__":
    unittest.main()
