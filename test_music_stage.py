"""Offline checks of the now-playing display protocol. Never open a socket."""
import socket
import struct
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import music_stage as stage


ROWS = ("", "雾散了", "打开观察窗", "记下风速", "")
ACCENT = 0x9ADAF0


class Channel:
    def __init__(self):
        self.packets, self.rights = [], []
        self.blocked = set()
        self.short = False

    def send(self, raw):
        # Independent of window_motion.PACKET: layout is shared with native C.
        packet = struct.unpack("=12i", raw)
        self.packets.append(packet)
        if packet[0] in self.blocked:
            raise BlockingIOError
        return len(raw) - int(self.short)

    def sendmsg(self, buffers, ancillary):
        (raw,) = buffers
        ((level, kind, fds),) = ancillary
        self.rights.append((level, kind, fds.typecode, list(fds)))
        return self.send(raw)

    @property
    def ops(self):
        return [p[0] for p in self.packets]


def texture(fd):
    return SimpleNamespace(fileno=lambda: fd)


class Display(unittest.TestCase):
    def setUp(self):
        # Windows lacks SCM_RIGHTS. No descriptors are actually transferred.
        rights = patch.object(socket, "SCM_RIGHTS", getattr(socket, "SCM_RIGHTS", 1), create=True)
        rights.start()
        self.addCleanup(rights.stop)
        self.ch = Channel()
        self.layer = SimpleNamespace(record_ready=True, channel=self.ch)
        self.ui = SimpleNamespace(_desk=SimpleNamespace(overlay=self.layer), record_allowed=True,
                                  song_show_lines=True, song_disc=False, song_masks=False,
                                  song_mv=True, song_mv_active=False, song_title="山风", song_artist="控制组")
        self.clock = SimpleNamespace(state="playing", level=.5)
        self.cover = texture(51)
        self.stage = stage.Stage()
        self.masks = self.stage.masks = Mock(key=None)
        self.masks.request.side_effect = lambda key, rows: setattr(self.masks, "key", key)
        self.masks.clear.side_effect = lambda: setattr(self.masks, "key", None)
        self.addCleanup(self.stage.stop, self.ui)

    def update(self, now=0., key=None, result=None):
        self.masks.get.return_value = result
        self.stage.update(self.ui, self.cover, self.clock, key, ROWS, now, ACCENT)

    def line(self, track, index):
        key = (track, index)
        self.update(key=key, result=(key, texture(92), False))

    def test_tv_uses_music_only_socket_and_releases_it_on_capability_loss(self):
        self.layer.channel = None
        self.layer.tv_music = self.ch
        key = (21, 3)
        self.update(key=key, result=(key, texture(92), True))
        self.assertTrue(self.ui.song_disc and self.ui.song_mv_active)
        self.assertEqual([p[0] for p in self.ch.packets], [stage.RECORD, stage.WORDS])
        self.layer.record_ready = False
        self.update(key=key)
        self.assertFalse(self.ui.song_disc or self.ui.song_mv_active or self.ui.song_masks)
        self.assertEqual(self.ch.packets[-1][0], stage.FINISH)

    def test_record_level_pause_resume_and_heartbeat(self):
        self.update()
        self.assertEqual(self.ch.packets, [(13, 1, ACCENT, 0, 0, 0, 0, 0, 0, 0, 128, 1)])
        self.assertTrue(self.ui.song_disc)
        self.update(.05)
        self.clock.level = 1.2
        self.update(.1)
        self.clock.state = "paused"
        self.update(.2)
        self.clock.level = .8
        self.update(.3)
        self.update(.8)
        self.clock.state, self.clock.level = "playing", -.1
        self.update(.9)
        self.assertEqual(self.ch.ops, [13, 14, 14, 14, 14])
        self.assertEqual([p[-2:] for p in self.ch.packets[1:]],
                         [(255, 1), (0, 0), (0, 0), (0, 1)])
        self.assertEqual(self.ch.rights, [(socket.SOL_SOCKET, socket.SCM_RIGHTS, "i", [51])])


    def test_timed_mask_follows_actual_playhead_and_seeks(self):
        import music_art
        rows=music_art.parse_lrc("[00:01.00]<00:01.20>小<00:02.00>猫<00:03.00>\n[00:04.00]蓝天")
        self.clock.art=music_art.Art(lyrics=rows)
        self.clock.position=1.24
        key=id(rows),0
        self.masks.request.side_effect=None
        self.update(key=key,result=(key,texture(59),True))
        self.masks.request.assert_called_once_with(key,ROWS,(1000,4000,((0,1200),(1,2000),(2,3000))))
        self.assertEqual([p[3] for p in self.ch.packets],[1240,1240])
        self.masks.key=key
        self.clock.position=2.65
        self.update(.08,key)
        self.assertEqual(self.ch.packets[-1][3],2650)
        self.clock.state="paused"
        self.update(.11,key)
        self.assertEqual(self.ch.packets[-1][-1],0)
        self.assertEqual(self.masks.request.call_count,1)

    def test_mv_deck_covers_every_scene_and_no_adjacent_family_repeats(self):
        first = stage._layouts("松塔", "听雨")
        self.assertEqual(first, stage._layouts("松塔", "听雨"))
        self.assertNotEqual(first, stage._layouts("松塔", "白雪"))
        for n in range(100):
            deck = stage._layouts(str(n), "样本")
            self.assertEqual(sorted(deck), list(range(36)))
            self.assertTrue(all(deck[i] % 9 != deck[i-1] % 9 for i in range(36)))

    def test_mv_switch_while_paused_reuses_texture_and_seek_recalls_scene(self):
        self.clock.state = "paused"
        key = (45, 12)
        mask = texture(92)
        self.update(key=key, result=(key, mask, True))
        first = self.ch.packets[-1]
        self.assertTrue(self.ui.song_mv_active)
        self.assertEqual((first[0], first[-1]), (stage.WORDS, 2))
        self.assertEqual(first[-2], stage._layouts("山风", "控制组")[12])
        self.ui.song_mv = False
        self.update(key=key)
        self.assertFalse(self.ui.song_mv_active)
        self.assertEqual(self.ch.packets[-1][-2:], (0, 0))
        self.ui.song_mv = True
        self.update(key=key)
        self.update(key=key)
        self.assertEqual(self.ch.packets[-1], first)
        self.assertEqual(self.ch.ops, [stage.RECORD,stage.WORDS,stage.WORDS,stage.WORDS])
        self.assertEqual(self.masks.request.call_count, 1)
        self.assertEqual([item[-1] for item in self.ch.rights[1:]], [[92], [92], [92]])
        self.update(key=(45,13), result=((45,13), texture(93), True))
        self.assertEqual(self.ch.packets[-1][-1], 3)
        self.update(key=key, result=(key, mask, True))
        self.assertEqual(self.ch.packets[-1], first)
        self.ui.song_show_lines = False
        self.update(key=key)
        self.assertFalse(self.ui.song_mv_active or self.ui.song_masks)
        self.assertIsNone(self.stage.motion_fd)

    def test_mv_falls_back_for_ineligible_lines_and_releases_texture(self):
        self.update(key=(45,1), result=((45,1), texture(98), True))
        self.line(45,2)
        self.assertFalse(self.ui.song_mv_active)
        self.assertTrue(self.ui.song_masks)
        self.assertEqual(self.ch.packets[-1][-2:], (0,0))
        self.assertIsNone(self.stage.motion_fd)
        self.update(key=(45,3), result=((45,3), texture(99), True))
        self.assertTrue(self.ui.song_mv_active)
        self.ui.record_allowed = False
        self.update(key=(45,3))
        self.assertFalse(self.ui.song_mv_active or self.ui.song_masks)
        self.assertIsNone(self.stage.motion_fd)

    def test_timeout_epoch_restores_cover_and_words(self):
        self.line(123,1)
        self.layer.record_epoch=1
        self.line(123,1)
        self.assertEqual(self.ch.ops,[13,16,15,13,16])
        self.assertEqual(self.ch.packets[-1][1],2)
        self.assertTrue(self.ui.song_disc and self.ui.song_masks)

    def test_unavailable_or_failed_record_keeps_slint_visible(self):
        self.layer.record_ready = False
        self.update()
        self.layer.record_ready = True
        self.ui.record_allowed = False
        self.update()
        self.ui.record_allowed = True
        self.cover = None
        self.update()
        self.assertEqual(self.ch.ops, [])
        self.cover = texture(51)
        self.ch.blocked.add(stage.RECORD)
        self.line(1, 2)
        self.ch.blocked.clear()
        self.ch.short = True
        self.line(1, 2)
        self.assertFalse(self.ui.song_disc or self.ui.song_masks)
        self.masks.request.assert_not_called()
        self.ch.short = False
        self.update()
        self.assertTrue(self.ui.song_disc)

    def test_only_adjacent_forward_lines_scroll_and_queue_clears_once(self):
        self.line(1, 4)
        self.line(1, 5)
        self.line(1, 4)
        self.line(1, 8)
        self.line(2, 9)
        self.assertTrue(self.ui.song_masks)
        self.assertEqual([p[-1] for p in self.ch.packets if p[0] == 16], [0, 1, 0, 0, 0])
        self.assertEqual(self.ch.rights[1:], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, "i", [92])] * 5)
        self.ui.song_show_lines = False
        self.update(key=(2, 9))
        self.update(key=(2, 9))
        self.assertEqual(self.ch.ops, [13, 16, 16, 16, 16, 16, 17])
        self.assertFalse(self.ui.song_masks)
        self.assertTrue(self.ui.song_disc)
        self.ui.song_show_lines = True
        self.line(2, 10)
        self.assertEqual(self.ch.packets[-1][-1], 0)

    def test_obsolete_or_failed_masks_do_not_hide_text(self):
        self.update(key=(4, 2), result=((3, 2), texture(90), False))
        self.assertEqual(self.ch.ops, [13])
        self.assertFalse(self.ui.song_masks)
        self.line(4, 2)
        self.update(key=(4, 3), result=((4, 3), None, False))
        self.assertEqual(self.ch.ops, [13, 16, 17])
        self.assertFalse(self.ui.song_masks)
        self.line(4, 4)
        self.ch.blocked.add(stage.WORDS)
        self.line(4, 5)
        self.assertEqual(self.ch.ops[-2:], [16, 17])
        self.assertTrue(self.ui.song_disc)
        self.assertFalse(self.ui.song_masks)

    def test_cover_and_channel_changes_finish_old_session_then_stop_once(self):
        self.line(1, 0)
        self.cover = texture(52)
        self.line(2, 1)
        other = self.layer.channel = Channel()
        self.line(2, 1)
        self.assertEqual(self.ch.ops, [13, 16, 15, 13, 16, 15])
        self.assertEqual([p[1] for p in self.ch.packets], [1, 1, 1, 2, 2, 2])
        self.assertEqual(other.packets[0][1], 3)
        self.assertEqual(other.rights[0][-1], [52])
        self.clock.state = "loading"
        self.update()
        self.stage.stop(self.ui)
        self.assertEqual(other.ops, [13, 16, 15])
        self.assertFalse(self.ui.song_disc or self.ui.song_masks)
        self.assertIsNone(self.stage.cover)
        self.assertIsNone(self.stage.sock)
        self.assertIsNone(self.masks.key)

    def test_failed_mask_and_failed_clear_finish_the_stale_layer(self):
        self.line(7, 0)
        self.ch.blocked.add(stage.CLEAR)
        self.update(key=(7, 1), result=((7, 1), None, False))
        self.assertEqual(self.ch.ops, [13, 16, 17, 15])
        self.assertFalse(self.ui.song_disc or self.ui.song_masks)
        self.assertIsNone(self.stage.sock)

    def test_failed_clear_or_persistent_backpressure_stops_native_layer(self):
        self.line(1, 0)
        self.ch.blocked.add(stage.CLEAR)
        self.update()
        self.assertEqual(self.ch.ops[-2:], [17, 15])
        self.assertFalse(self.ui.song_disc or self.ui.song_masks)
        self.update()
        self.ch.blocked.add(stage.PULSE)
        self.update(.6)
        self.assertTrue(self.ui.song_disc)
        self.update(1.)
        self.assertFalse(self.ui.song_disc)
        self.assertEqual(self.ch.ops[-3:], [14, 14, 15])


class Worker(unittest.TestCase):
    def test_motion_needs_a_valid_first_glyph_not_just_a_timed_request(self):
        raw = bytearray(5*736*128)
        self.assertFalse(stage._has_motion(raw))
        raw.extend(bytes(64*16))
        self.assertFalse(stage._has_motion(raw))
        for begin,end,x0,x1,y0,y1,expected in (
                (0,800,0,42,8,80,True), (700,700,0,42,8,80,False),
                (0,800,0,737,8,80,False), (0,800,42,42,8,80,False),
                (0,800,0,42,8,129,False), (0,800,0,42,8,8,False)):
            struct.pack_into("<IIHHHH",raw,5*736*128,begin,end,x0,x1,y0,y1)
            self.assertEqual(stage._has_motion(raw), expected)

    @staticmethod
    def result(masks):
        deadline = time.monotonic() + 2
        result = masks.get()
        while result is None and time.monotonic() < deadline:
            time.sleep(.002)
            result = masks.get()
        return result

    def test_failed_render_recovers_on_same_worker_for_next_line(self):
        masks = stage.Masks()
        self.addCleanup(masks.clear)
        workers = []

        def render(rows):
            workers.append(threading.current_thread())
            if len(workers) == 1:
                raise RuntimeError("font unavailable")
            return b"rendered"

        with patch("music_masks.render", render), patch.object(stage, "_seal", lambda data: data):
            masks.request((5, 1), ROWS)
            self.assertEqual(self.result(masks), ((5, 1), None, False))
            masks.request((5, 2), ROWS)
            self.assertEqual(self.result(masks), ((5, 2), b"rendered", False))
            self.assertIs(workers[0], workers[1])

    def test_scrubbing_keeps_only_latest_pending_request(self):
        masks = stage.Masks()
        started, release = threading.Event(), threading.Event()
        jobs = []

        def render(rows):
            jobs.append(rows[2])
            started.set()
            release.wait(2)
            return rows[2].encode()

        with patch("music_masks.render", render), patch.object(stage, "_seal", lambda data: data):
            masks.request(1, ROWS)
            try:
                self.assertTrue(started.wait(2))
                masks.request(2, ("", "", "过渡", "", ""))
                masks.request(3, ("", "", "落点", "", ""))
                masks.request(3, ("", "", "重复", "", ""))
            finally:
                release.set()
            self.assertEqual(self.result(masks), (3, "落点".encode(), False))
            self.assertEqual(jobs, [ROWS[2], "落点"])
            self.assertIsNone(masks.get())
            masks.clear()
            self.assertIsNone(masks.key)


if __name__ == "__main__":
    unittest.main()
