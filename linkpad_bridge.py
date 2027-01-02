"""Slint-side display lease. No sockets, credentials or shared control server."""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time

TAB = 9
ROOT = Path("/opt/slint_os")
DISCOVERY = ("/usr/bin/setpriv", "--reuid=mac", "--regid=mac", "--clear-groups",
             "--no-new-privs", "--bounding-set=-all", "/usr/bin/python3",
             "-B", "-E", "-s", str(ROOT/"linkpad_discovery.py"))


class Bridge:
    def __init__(self):
        self.child = self.probe = None
        self.visible = self.leased = False
        self.next_check = self.force = 0.
        self.rest = b""
        self.message = ""
        self.had_screen = False

    def action(self, w, action):
        if action == "link-stop":
            self.stop(w)
            return
        if self.child or w.active_tab != TAB:
            return
        if action == "link-refresh":
            self.next_check = 0.
            w.link_status = ""
            w.link_state = "looking"
            return
        if action != "link-start" or w.link_state not in ("ready","paired"):
            return
        self.message = ""
        self.had_screen = False
        self.deadline = time.monotonic()+90
        w.link_busy = True
        self.start(w)

    def discovery(self, w, now, active):
        # Never run a network request on the Slint thread. A probe has no
        # screen, input, MPP or session handles, and emits at most one row.
        if self.visible != active:
            self.visible = active
            self.next_check = 0.
            if active:
                w.link_state, w.link_status = "looking", ""
        if self.probe:
            p = self.probe
            if p.poll() is None:
                if not active or now >= self.expiry:
                    p.kill()
                return
            self.probe = None
            with p.stdout:
                line = p.stdout.read(2048)
            if not active:
                return
            try:
                state, name, hint = json.loads(line)
                if (state not in ("ready","paired","offline","error","busy","full")
                        or not isinstance(name,str) or not isinstance(hint,str)):
                    raise ValueError
            except (TypeError, ValueError):
                state, name, hint = "offline", "", "电脑暂时无响应"
            if name:
                w.link_name = name[:40]
            w.link_paired = state == "paired"
            w.link_status, w.link_state = hint[:60], state
            self.next_check = now + (15 if state in ("ready","paired","full") else 4)
        if active and now >= self.next_check:
            try:
                self.probe = subprocess.Popen(DISCOVERY, stdin=subprocess.DEVNULL,
                                              stdout=-1, stderr=subprocess.DEVNULL,
                                              env={"LANG":"C.UTF-8","PATH":"/usr/bin:/bin","HOME":"/nonexistent"})
                self.expiry = now+5
            except OSError:
                w.link_state = "error"
                w.link_status = "电脑发现服务暂不可用"
                self.next_check = now+12

    def start(self, w):
        from launcher import find_touch_device
        self.rest = b""
        self.last = time.monotonic()
        w.link_status = "正在验证电脑身份…"
        try:
            fd = os.open(find_touch_device(), os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            try:
                self.child = subprocess.Popen(
                    ["/usr/bin/unshare", "--mount", "--propagation", "private",
                     "/bin/bash", str(ROOT/"rklink_session.sh"), str(fd), str(w.brightness)],
                    stdin=-1, stdout=-1, bufsize=0, pass_fds=(fd,), start_new_session=True)
            finally:
                os.close(fd)
            os.set_blocking(self.child.stdout.fileno(), False)
        except OSError:
            self.stop(w, "无法打开触控屏或接收器")

    def stop(self, w, error=""):
        w.link_code = ""
        if error:
            self.message = error
        if self.child:
            if not self.force:
                self.force = time.monotonic()+2.8
                w.link_status = "正在断开…"
                try:
                    self.child.stdin.close()
                except OSError:
                    pass
        else:
            w.link_status = self.message
            w.link_busy = False

    def poll(self, w):
        now = time.monotonic()
        active = w.active_tab == TAB and not (w.mission_open or w.finder_open or w.popover or w.partner)
        if not active and self.child:
            self.stop(w)
        if not self.child or self.probe:
            self.discovery(w, now, active and not self.child)
        p = self.child
        if not p:
            return
        try:
            block = p.stdout.read(65536)
            if block:
                self.last = now
                lines = (self.rest + block).split(b"\n")
                self.rest = lines.pop()
                if len(self.rest) > 4096:
                    raise ValueError()
                for line in lines:
                    k, v = json.loads(line)
                    if self.force:
                        continue
                    if k == "frame" and not self.leased:
                        self.leased = True
                        w._desk._stop_software()
                        w._desk._stop_overlay()
                        w.plane_ready = w.stage_ready = False
                        p.stdin.write(b"show\n")
                        self.last = time.monotonic()
                    elif k == "shown":
                        self.had_screen = True
                    elif k == "code" and isinstance(v,str) and re.fullmatch("[0-9]{6}",v):
                        w.link_code = v
                        w.link_status = "核对两端号码，在电脑上点「允许并记住」"
                    elif k in ("status","error") and isinstance(v,str):
                        w.link_code = ""
                        w.link_status = v[:60]
                        if k == "error":
                            self.message = v[:60]
        except (OSError, ValueError, TypeError):
            self.stop(w, "远控已断开")
        if p.poll() is not None:
            # An abandoned decoder must never keep the display lease.
            self.kill()
            p.stdout.close()
            p.stdin.close()
            self.child = None
            self.force = 0.
            if self.leased:
                self.leased = False
                w._desk.choose(w, ("anime", "coast", "custom")[w.wall_style])
            self.next_check = now + (8 if self.message else 0)
            self.visible = active
            if self.message:
                w.link_state = "error"
            # A normal exit isn't an error. Passing a success hint as an
            # error would suppress the return-to-desktop animation below.
            self.stop(w)
            if self.had_screen and not self.message and w.active_tab == TAB:
                w.wm("min", TAB)
            return
        if self.force:
            if now >= self.force:
                self.kill()
        elif (not self.leased and now > self.deadline) or (self.leased and now-self.last > 10):
            self.stop(w, "连接超时，请重试")

    def kill(self):
        if self.probe and self.probe.poll() is None:
            self.probe.kill()
        if self.child:
            try:
                os.killpg(self.child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
