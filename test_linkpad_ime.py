"""Synthetic taps through the real LinkPad keyboard. No PC, touch grab or recording."""
import os
import select
import time
import unittest
from unittest.mock import Mock, patch

try:
    from linkpad_bar import candidate_strip, composition_height, render_bar
    from test_linkpad_bar import tap
    from test_linkpad_session import remote
except ModuleNotFoundError as exc:
    if exc.name != "PIL":
        raise
    raise unittest.SkipTest("requires the LinkPad toolbar") from exc

from linkpad_ime import Composition
from linkpad_touch import LinkTouch


class Dictionary:
    available = True
    def lookup(self, raw):
        return {"nihao": ["你好", "拟好"], "dazi": ["打字", "大字"],
                "shi": list("是时实事市式使十世师石试室诗视识史失始食士势适示")}.get(raw, [])

    def close(self):
        pass


class ImeTests(unittest.TestCase):
    def setUp(self):
        s = self.s = remote.Session(Mock(), 9, 65)
        self.addCleanup(s.close)
        self.out = []
        s.command = Mock()
        s.send = self.out.append
        s.touch = LinkTouch(None)
        s.rect = remote.video_rect(1280, 720)
        s.shown = s.chinese = True
        s.data(dict(t="ready", control=True, mode="fast", nativeTouch=True))
        s.ime = Composition(Dictionary)
        if hasattr(os, "memfd_create"):
            s.barfd = os.memfd_create("test")
            os.ftruncate(s.barfd, 8192 * 768)
        else:
            p = patch.object(os, "pwrite", create=True, side_effect=lambda fd, buf, offset: len(buf))
            p.start()
            self.addCleanup(p.stop)
        s.input(dict(t="keyboard"))
        self.paint()
        self.assertTrue(s.local_input)

    def direct(self):
        self.hit("draft")
        self.paint()
        self.assertFalse(self.s.local_input)

    def paint(self):
        for _ in range(3):
            if self.s.bar_pending:
                self.s.event(dict(event="bar", ok=True))
        self.assertFalse(self.s.bar_pending)

    def hit(self, name):
        buttons = self.s.touch.buttons
        b = next(b for b in buttons if b[4] == name)
        messages = self.s.touch.feed(tap(b))
        self.assertEqual(len(messages), 1, name)
        self.s.input(messages[0])

    def type(self, raw):
        for c in raw:
            self.hit("text:" + c)

    def wait(self, ready):
        end = time.monotonic() + 2
        while not ready():
            if not select.select([self.s.ime.reader], [], [], max(0, end - time.monotonic()))[0]:
                self.fail("no composition result")
            self.s.compose()

    def wait_strip(self):
        self.wait(lambda: self.s.ime.strip)
        self.paint()

    def test_taps_and_backspace_are_local_until_commit(self):
        self.direct()
        self.type("dazii")
        self.hit("backspace")
        self.wait_strip()
        self.assertEqual(self.out, [])
        self.hit(f"ime:{self.s.ime.generation}:1")
        self.hit("text:，")
        self.assertEqual(self.out, [dict(t="text", text="大字"), dict(t="text", text="，")])
        self.paint()
        self.hit("backspace")
        self.assertEqual(self.out[-1], dict(t="key", key="backspace"))
        self.assertFalse(any(b[4].startswith("ime:") for b in self.s.touch.buttons))

    def test_space_before_lookup_preserves_order(self):
        self.direct()
        self.type("nihao")
        self.hit("space")
        self.type("dazi")
        self.hit("space")
        self.hit("enter")
        self.wait(lambda: len(self.out) >= 3)
        self.assertEqual(self.out, [dict(t="text", text="你好"), dict(t="text", text="打字"),
                                    dict(t="key", key="enter")])

    def test_stale_taps_pagination_and_overlapping_paints(self):
        self.direct()
        self.type("shi")
        self.wait_strip()
        first = self.s.ime.generation
        self.hit(f"ime:{first}:right")
        self.hit(f"ime:{first}:0")
        self.wait_strip()
        self.assertEqual(self.out, [])
        self.hit("space")
        self.assertEqual(self.out, [dict(t="text", text="使")])
        self.type("nihao")
        self.wait(lambda: self.s.ime.strip)
        self.paint()
        self.hit("space")
        self.assertEqual(self.out[-1], dict(t="text", text="你好"))

    def test_incomplete_esc_enter_and_english(self):
        self.direct()
        self.type("zh")
        self.hit("space")
        self.wait_strip()
        self.assertFalse(self.out)
        self.hit("esc")
        self.type("hello")
        self.hit("enter")
        self.paint()
        self.hit("language")
        self.paint()
        self.type("x")
        self.hit("space")
        self.assertEqual(self.out, [dict(t="text", text="hello"), dict(t="text", text="x"),
                                    dict(t="key", key="space")])

    def test_no_delayed_text_after_focus_change_suspension_or_close(self):
        self.direct()
        for event in ("focus", "closed", "timeout", "readonly"):
            with self.subTest(event=event):
                self.type("nihao")
                self.hit("space")
                if event == "focus":
                    self.s.input(dict(t="finger", phase="start", x=.1, y=.2))
                    self.s.input(dict(t="finger", phase="end", x=.1, y=.2))
                elif event == "closed":
                    self.hit("keyboard")
                    self.paint()
                    self.s.input(dict(t="keyboard"))
                else:
                    if event == "timeout":
                        self.s.last_pong -= 4
                    else:
                        self.s.control = False
                    self.wait(lambda: not self.s.ime.raw)
                    self.s.data(dict(t="ready", control=True))
                self.paint()
                self.assertFalse(self.s.ime.raw)
                self.assertFalse(any(m["t"] == "text" for m in self.out))

    def test_unavailable_dictionary_never_sends_failed_syllables(self):
        self.direct()
        self.s.ime.close()
        self.s.ime = Composition(lambda: Mock(available=False))
        self.s.ime.height = remote.KEYBOARD_HEIGHT
        self.type("nihao")
        self.hit("space")
        self.wait(lambda: not self.s.chinese)
        self.assertEqual(self.s.warning, "dictionary")
        self.assertFalse(self.out)
        self.paint()
        self.type("a")
        self.assertEqual(self.out, [dict(t="text", text="a")])

    def test_mobile_style_draft_mixed_text_and_one_send(self):
        self.type("nihao")
        self.wait_strip()
        self.assertNotIn("sendDraft", {b[4] for b in self.s.touch.buttons})
        self.hit("space")
        self.hit("text:，")
        self.paint()
        self.hit("language")
        self.paint()
        self.type("pc")
        self.hit("left")
        self.hit("text:x")
        self.hit("backspace")
        self.hit("right")
        self.hit("space")
        self.hit("shift")
        self.paint()
        self.type("A")
        self.paint()
        self.assertEqual(self.s.draft.text, "你好，pc A")
        self.hit("keyboard")
        self.paint()
        self.hit("keyboard")
        self.paint()
        self.assertEqual(self.out, [])
        self.hit("sendDraft")
        self.hit("sendDraft")
        self.assertEqual(self.out, [dict(t="text", text="你好，pc A")])
        self.assertFalse(self.s.draft.text)

    def test_queued_ime_never_automatically_sends(self):
        self.type("nihao")
        self.hit("space")
        self.type("dazi")
        self.hit("space")
        self.hit("sendDraft")
        self.wait(lambda: self.s.draft.text == "你好打字")
        self.assertEqual(self.out, [])
        self.paint()
        self.s.last_pong -= 4
        self.hit("sendDraft")
        self.s.data(dict(t="pong"))
        self.assertEqual(self.out, [])
        self.assertEqual(self.s.draft.text, "你好打字")
        self.s.data(dict(t="ready", control=False))
        self.paint()
        self.assertFalse(self.s.draft.text)
        self.assertFalse(self.out)

    def test_no_remote_edits_and_clear(self):
        for key in ("backspace","delete","left","right","up","down","enter","tab"):
            self.hit(key)
        self.assertEqual(self.s.draft.text, "\n\t")
        self.hit("clearDraft")
        self.paint()
        self.assertFalse(self.s.draft.text)
        self.assertFalse(self.out)

    def test_local_limit_is_utf16_and_whole_insertions(self):
        d = self.s.draft
        d.edit(dict(t="text",text="中"*509+"🐳"))
        d.edit(dict(t="text",text="你好"))
        self.assertTrue(d.full)
        self.assertEqual(len(d.text),510)
        d.edit(dict(t="text",text="\x00"))
        d.edit(dict(t="text",text="!"))
        self.s.draw(feedback=True)
        self.paint()
        self.hit("sendDraft")
        self.assertEqual(self.out,[dict(t="text",text="中"*509+"🐳!")])

    def test_header_and_candidate_hits_stay_above_keys(self):
        for w,h in ((1280,800),(1280,720)):
            self.s.event(dict(event="frame", width=w,height=h))
            self.paint()
            self.type("nihao")
            self.wait_strip()
            keys = self.s.touch.buttons
            for i,(x,y,bw,bh,_) in enumerate(keys):
                self.assertGreaterEqual(y,self.s.touch.rect[1]+self.s.touch.rect[3])
                for a,b,c,d,_ in keys[:i]:
                    self.assertTrue(x+bw<=a or a+c<=x or y+bh<=b or b+d<=y)
            self.hit("ime:%d:0"%self.s.ime.generation)
            self.paint()
            self.hit("clearDraft")
            self.paint()
        self.assertFalse(self.out)

    def test_hit_rectangles_fit_the_live_strip(self):
        for height in (180, 212, 340, remote.KEYBOARD_HEIGHT):
            for length in (1, 8, 32):
                data, buttons, _ = candidate_strip(height, 2, "a"*32, ["字"*length]*24, 0)
                h = composition_height(height)
                self.assertEqual(len(data), h*8192)
                _, keys = render_bar(height, "direct", "fast", True, True, False, True)
                self.assertTrue(all(k[1] >= 1536-height+h for k in keys))
                for i, (x, y, w, bh, key) in enumerate(buttons):
                    self.assertTrue(0 <= x < x+w <= 2048)
                    self.assertEqual((y, bh), (1536-height, h))
                    self.assertTrue(all(x+w <= ax or ax+aw <= x for ax, _, aw, _, _ in buttons[:i]))

    def test_resize_and_patch_do_not_move_the_keys_or_send_a_draft(self):
        s = self.s
        self.assertEqual(s.touch.rect,(384,0,1280,720))
        self.assertEqual(s.touch.cursor(dict(x=1,y=1)),(1663,719))
        self.assertEqual(s.touch._point((384,0)),dict(t="point",x=0,y=0))
        self.type("nihao")
        self.wait_strip()
        self.assertEqual(s.command.call_args.kwargs["patch"],176)
        self.hit("ime:%d:0"%s.ime.generation)
        self.paint()
        for _ in range(3):
            self.hit("keyboard")
            self.paint()
            self.assertEqual(s.touch.rect,(0,192,2048,1152))
            self.hit("keyboard")
            self.paint()
            self.assertEqual(s.touch.rect,(384,0,1280,720))
            self.assertEqual(s.draft.text,"你好")
        self.assertEqual(self.out,[])

    def test_switch_skin_while_typing_preserves_draft_and_candidate_hit_map(self):
        s = self.s
        self.hit("text:！")
        self.paint()
        self.type("shi")
        self.wait_strip()
        self.hit(f"ime:{s.ime.generation}:right")
        self.wait_strip()
        page = s.ime.page
        self.hit("skin")
        self.wait_strip()
        self.assertTrue(s.night)
        self.assertEqual((s.ime.raw, s.ime.page, s.draft.text), ("shi", page, "！"))
        self.assertTrue(all(k[4].startswith("ime:") for k in s.touch.buttons if k[1] == 816))
        self.hit("space")
        self.paint()
        self.hit("text:…")
        self.paint()
        self.hit("keyboard")
        self.paint()
        if s.barfd >= 0:
            self.assertEqual(os.fstat(s.barfd).st_size, 8192 * 768)
        self.hit("keyboard")
        self.paint()
        self.assertTrue(s.night)
        self.assertEqual(s.draft.text, "！使…")
        self.assertEqual(self.out, [])
        if s.barfd >= 0:
            self.assertEqual(os.fstat(s.barfd).st_size, 8192 * remote.MAX_BAR_ROWS)

    def test_scaling_rejected_retries_without_disconnect(self):
        self.s.draw()
        self.s.event(dict(event="bar",ok=False))
        self.paint()
        self.assertTrue(self.s.compact)
        self.assertEqual(self.s.touch.rect,(0,44,2048,1152))


if __name__ == "__main__":
    unittest.main()
