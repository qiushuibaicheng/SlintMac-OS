"""No live DRM, player, credentials or network required."""
import socket
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from test_window_controller import Model, app
from window_controller import Controller
from window_motion import PRIME, LAUNCH, Motion, PACKET, ANSWER, HIDE, RESTORE, SWITCH, DRAG, MOVE, DROP, PAINT, CANCEL
from pathlib import Path
import tempfile


class Animation(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.a=a=app()
        self.c=c=Controller(a,SimpleNamespace(ListModel=Model),SimpleNamespace(Pane=SimpleNamespace),
                            -1,Path(folder.name)/'sample')
        self.m=Motion(c)
        a.motion=True
        a.confirm_reboot=a.cinema=a.ambient=a.popover=a.dy_input=False
        a.partner=0
        tx,self.rx=socket.socketpair()
        self.addCleanup(tx.close)
        self.addCleanup(self.rx.close)
        self.rx.settimeout(.2)
        tx.setblocking(False)
        a._desk=SimpleNamespace(overlay=SimpleNamespace(ready=True,failed=False,channel=tx))
        c.command("go",5)

    def packet(self, expected):
        data=PACKET.unpack(self.rx.recv(PACKET.size))
        self.assertEqual(data[0],expected)
        return data

    def test_dock_requires_capability_and_releases_before_switch(self):
        from window_motion import LENS, RELEASE
        overlay = self.a._desk.overlay
        self.assertFalse(self.m.lens(990))
        overlay.dock_ready = True
        self.assertFalse(self.m.lens(1722))
        self.assertTrue(self.m.lens(512))
        self.m.prime()
        self.assertTrue(self.m.lens(1100))
        first = self.packet(LENS)
        self.assertEqual(first[-2:],(512,0))
        self.assertEqual(self.packet(LENS)[1],first[1])
        self.m.command("go",2)
        self.assertEqual(self.packet(RELEASE)[1],first[1])
        self.assertNotEqual(self.packet(SWITCH)[1],first[1])
        self.assertFalse(self.m.lens(512))
        self.quiet()

    def test_dock_lost_plane_and_sensitive_view_revert(self):
        from window_motion import LENS, RELEASE
        self.a._desk.overlay.dock_ready = True
        self.a.look_open = True
        self.assertFalse(self.m.lens(604))
        self.a.look_open = False
        self.assertTrue(self.m.lens(604,True))
        self.assertEqual(self.packet(LENS)[-1],1)
        self.a._desk.overlay.dock_ready = False
        self.m.tick()
        self.packet(RELEASE)
        self.assertFalse(self.m.lens(720))
        self.quiet()

    def quiet(self):
        self.rx.setblocking(False)
        try:
            with self.assertRaises(BlockingIOError):
                self.rx.recv(PACKET.size)
        finally:
            self.rx.settimeout(.2)

    def test_desktop_new_window_launch_never_waits_for_or_requires_ack(self):
        self.c.command("close",5)
        self.a.light_mode=True
        with patch("window_motion.time.monotonic",return_value=20.125):
            self.m.prime()
            prime=self.packet(PRIME)
            self.assertEqual(prime[-1],6)
            self.m.command("go",5)
            self.assertEqual(self.a.active_tab,5)
            launch=self.packet(LAUNCH)
        self.assertEqual(launch[1],prime[1])
        self.assertEqual(launch[6:10],self.m.box(self.c.ws.frame(5)))
        self.assertEqual(launch[10:],(280,20125))
        self.assertIsNone(self.m.pending)
        self.assertEqual(self.m.after,0)
        self.rx.send(ANSWER.pack(launch[1],3))
        self.m.tick()
        self.assertIsNone(self.m.link)
        self.quiet()

    def test_launch_content_follows_a_render_pass_without_deferring_open(self):
        self.c.command("close", 5)
        self.m.prime()
        self.packet(PRIME)
        self.m.command("dock", 5)
        token = self.packet(LAUNCH)[1]
        self.assertEqual(self.a.active_tab, 5)
        self.m.tick()
        self.quiet()
        self.m.tick()
        self.assertEqual(self.packet(PAINT)[1], token)
        self.assertGreater(self.m.capturing, 0)
        self.rx.send(ANSWER.pack(token, 2))
        self.m.tick()
        self.assertEqual(self.m.capturing, 0)
        self.quiet()
        self.rx.send(ANSWER.pack(token, 3))
        self.m.tick()
        self.assertIsNone(self.m.link)

    def test_interrupted_launch_does_not_paint_over_a_dock_minimize(self):
        self.c.command("close", 5)
        self.m.prime()
        self.packet(PRIME)
        self.m.command("dock", 5)
        token = self.packet(LAUNCH)[1]
        self.m.tick()
        self.m.command("dock", 5)
        self.assertEqual(self.packet(CANCEL)[1], token)
        self.assertEqual(self.packet(HIDE)[-1] >> 8, 0)
        self.m.tick()
        self.m.tick()
        self.quiet()
        self.assertEqual(self.m.pending, ("min", 5))

    def test_desktop_launch_miss_or_unavailable_channel_opens_directly(self):
        self.c.command("close",5)
        self.m.command("go",1)
        self.assertEqual(self.a.active_tab,1)
        self.c.command("close",1)
        self.m.prime()
        prime=self.packet(PRIME)
        self.assertEqual(prime[-1],2)
        with patch("window_motion.time.monotonic",return_value=self.m.primed[2]+1):
            self.m.command("go",8)
        self.assertEqual(self.a.active_tab,8)
        self.quiet()
        self.c.command("close",8)
        self.m.prime()
        self.packet(PRIME)
        self.a._desk.overlay.channel.close()
        self.m.command("go",3)
        self.assertEqual(self.a.active_tab,3)
        self.assertIsNone(self.m.link)

    def test_no_desktop_prime_when_sensitive_or_motion_disabled(self):
        self.c.command("close",5)
        for field,value in (("motion",False),("bili_login_open",True),("selected_ssid","x"),
                            ("look_open",True),("src_mode",2),("song_adding",True),("song_typing",True),("receive_live",True),
                            ("bili_search_open",True),("dy_input",True),("mission_open",True)):
            with self.subTest(field=field), patch.object(self.a,field,value,create=True):
                self.m.prime()
                self.assertIsNone(self.m.primed)
                self.quiet()

    def test_launch_interrupt_has_no_late_tab_commit_or_cache_permissions(self):
        self.c.command("close",5)
        self.m.prime()
        self.packet(PRIME)
        self.m.command("go",1)
        old=self.packet(LAUNCH)
        self.assertEqual(self.a.active_tab,1)
        self.m.command("go",2)
        self.assertEqual(self.packet(CANCEL)[1],old[1])
        switch=self.packet(SWITCH)
        self.assertEqual(switch[-1]>>8&255,0)
        self.rx.send(ANSWER.pack(old[1],3))
        self.m.tick()
        self.assertEqual(self.a.active_tab,1)
        self.rx.send(ANSWER.pack(switch[1],1))
        self.m.tick()
        self.assertEqual(self.a.active_tab,2)
        self.assertAlmostEqual(self.m.until-self.m.after,.36)

    def test_desktop_existing_window_keeps_restore_path(self):
        self.c.command("min",5)
        self.m.prime()
        old=self.packet(PRIME)
        self.m.command("go",5)
        self.assertEqual(self.packet(RESTORE)[1],old[1])
        self.assertEqual(self.a.active_tab,-1)

    def test_minimize_restore_sequence_and_ack(self):
        self.m.command("min",5)
        data=self.packet(HIDE)
        self.assertEqual(self.a.active_tab,5)
        self.assertEqual(data[10],280)
        self.assertEqual(data[-1]>>8,6)
        self.rx.send(ANSWER.pack(data[1],1))
        self.m.tick()
        self.assertAlmostEqual(self.m.until-self.m.after,.55)
        self.assertEqual(self.a.active_tab,-1)
        self.m.after=.001
        self.m.tick()
        self.packet(PAINT)
        self.m.command("go",5)
        self.packet(CANCEL)
        r=self.packet(RESTORE)
        self.assertEqual(data[2:11],r[2:11])
        self.assertEqual(r[-1]>>16,6)
        self.rx.send(ANSWER.pack(r[1],1))
        self.m.tick()
        self.assertEqual(self.a.active_tab,5)
        self.assertAlmostEqual(self.m.until-self.m.after,.55)

    def test_repeat_dock_tap_before_ack_restores_same_window(self):
        before = self.c.ws.order[5]
        self.assertEqual(self.m.command("dock", 5), "min")
        old = self.packet(HIDE)
        self.assertEqual(self.m.command("dock", 5), "go")
        self.packet(CANCEL)
        new = self.packet(RESTORE)
        self.assertEqual(self.a.running[5], 2)
        self.rx.send(ANSWER.pack(old[1], 1))
        self.rx.send(ANSWER.pack(new[1], 1))
        self.m.tick()
        self.assertEqual(self.a.active_tab, 5)
        self.assertIs(self.c.ws.order[5], before)

    def test_dock_tap_resolves_after_pending_switch(self):
        self.m.command("dock", 2)
        self.packet(SWITCH)
        self.assertEqual(self.m.command("dock", 5), "go")
        self.packet(CANCEL)
        self.packet(SWITCH)
        self.m.abort()
        self.packet(CANCEL)
        self.assertEqual(self.a.active_tab, 5)
        self.assertFalse(self.c.ws.order[2].hidden)
        self.m.command("dock", 2)
        self.packet(SWITCH)
        self.assertEqual(self.m.command("dock", 2), "min")
        self.packet(CANCEL)
        self.packet(HIDE)
        self.m.abort()
        self.assertEqual(self.a.active_tab, 5)
        self.assertTrue(self.c.ws.order[2].hidden)

    def test_dock_fallback_keeps_music_and_desktop_semantics(self):
        self.a.motion = False
        focus = []
        self.a._music_window = lambda active, exists: focus.append((active, exists))
        self.m.command("dock", 3)
        self.m.command("go", 3)  # menu, spotlight or swipe selection
        self.assertEqual(self.a.active_tab, 3)
        self.m.command("dock", 3)
        self.assertEqual(self.a.active_tab, 5)
        self.assertEqual(focus[-1], (False, True))
        self.m.command("dock", 3)
        self.assertEqual(focus[-1], (True, True))
        self.m.command("go", -1)
        self.assertTrue(self.a.peeking)
        self.m.command("dock", 3)
        self.assertEqual(self.a.active_tab, 3)
        self.c.ws.switch(1)
        self.m.command("dock", 3)
        self.assertEqual((self.a.active_tab, self.a.space), (3, 0))
        self.quiet()

    def test_rapid_switch_does_not_lose_user_intent(self):
        self.c.command("go",2)
        self.m.command("cycle",0)
        old=self.packet(SWITCH)
        self.m.command("go",2)
        self.packet(CANCEL)
        new=self.packet(SWITCH)
        self.rx.send(ANSWER.pack(old[1],1))
        self.m.tick()
        self.assertEqual(self.a.active_tab,5)
        self.rx.send(ANSWER.pack(new[1],1))
        self.m.tick()
        self.assertEqual(self.a.active_tab,2)

    def test_prewarm_single_window_and_switch_expiry(self):
        self.m.prime()
        p=self.packet(PRIME)
        self.m.command("min",5)
        sent=self.packet(HIDE)
        self.assertEqual((sent[1],sent[-1]&1),(p[1],1))
        self.m.abort()
        self.packet(CANCEL)
        self.m.prime()
        p=self.packet(PRIME)
        self.m.primed=(self.m.primed[0],-1,0)
        self.m.command("go",5)
        self.assertNotEqual(self.packet(RESTORE)[1],p[1])

    def test_private_window_is_never_eligible_for_reuse(self):
        self.c.command("go",1)
        self.m.command("min",1)
        self.assertEqual(self.packet(HIDE)[-1]>>8,0)
        self.m.abort()
        self.packet(CANCEL)
        self.m.command("go",1)
        self.assertEqual(self.packet(RESTORE)[-1]>>16,0)

    def test_failed_channel_and_timeout_keep_controls(self):
        self.m.command("min",5)
        self.m.timeout=0
        self.m.tick()
        self.assertEqual(self.a.active_tab,-1)
        self.rx.close()
        self.m.command("go",5)
        self.assertEqual(self.a.active_tab,5)

    def test_failed_stage_does_not_disable_next_wallpapers_channel(self):
        old = self.a._desk.overlay.channel
        self.m.command("min", 5)
        packet = self.packet(HIDE)
        self.rx.send(ANSWER.pack(packet[1], 0))
        self.m.tick()
        self.assertIsNone(self.m.channel())
        self.assertEqual(self.a.active_tab, -1)
        old.close()
        tx, rx = socket.socketpair()
        self.addCleanup(tx.close)
        self.addCleanup(rx.close)
        self.a._desk.overlay = SimpleNamespace(channel=tx, ready=True, failed=False, video=False)
        self.a.plane_ready = False
        self.assertIs(self.m.channel(), tx)
        self.m.command("go", 5)
        rx.settimeout(.2)
        self.assertEqual(PACKET.unpack(rx.recv(PACKET.size))[0], RESTORE)

    def test_drag_ignores_other_tab_and_uses_last_geometry(self):
        self.assertFalse(self.m.track(0,130,82,630,441))
        self.assertTrue(self.m.track(5,120,90,640,460))
        self.packet(DRAG)
        self.assertTrue(self.m.track(5,140,90,640,460))
        self.packet(MOVE)
        self.m.commit(5,140,90,640,460,0)
        self.packet(DROP)
        self.assertEqual(self.c.ws.frame(5),(140,90,640,460))

    def test_stationary_drag_and_clamped_edge_do_not_flood_stage(self):
        with patch("window_motion.time.monotonic", return_value=1.) as clock:
            self.assertTrue(self.m.track(5,120,90,640,460))
            self.packet(DRAG)
            for _ in range(1000):
                self.assertTrue(self.m.track(5,120,90,640,460))
            self.quiet()
            clock.return_value=1.7
            self.assertTrue(self.m.track(5,120,90,640,460))
            self.packet(MOVE)
            self.quiet()

    def test_full_channel_retries_latest_and_cancels_stale_move(self):
        self.m.track(5,120,90,640,460)
        self.packet(DRAG)
        with patch.object(self.m,"send",return_value=False):
            self.m.track(5,135,90,640,460)
            self.m.track(5,156,95,640,460)
        self.m.tick()
        self.assertEqual(self.packet(MOVE)[6:10], self.m.box((156,95,640,460)))
        self.m.tick()
        self.quiet()
        with patch.object(self.m,"send",return_value=False):
            self.m.track(5,175,95,640,460)
        self.assertFalse(self.m.track(-1,0,0,0,0))
        self.packet(CANCEL)
        self.m.tick()
        self.quiet()

    def test_no_snapshots_for_credentials_and_reduced_motion(self):
        for field,value in (("motion",False),("bili_login_open",True),("selected_ssid","test"),("look_open",True)):
            with patch.object(self.a,field,value):
                self.assertFalse(self.m.track(5,10,80,560,430))
                self.assertIsNone(self.m.channel())
