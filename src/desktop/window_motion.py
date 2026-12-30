"""Transient Slint to RK3528 display link. No frame bytes cross Python."""
import socket
import struct
import time
from workspace import TABS

HIDE, RESTORE, SWITCH, DRAG, MOVE, DROP, CANCEL, PAINT, PRIME, LAUNCH = range(1, 11)
LENS, RELEASE = 11, 12
PACKET = struct.Struct("=12i")
ANSWER = struct.Struct("=2i")
DOCK = (-1, 5, 1, 8, 3, 2, 6, 0, 4)


class Motion:
    """The display process gives us a vblank to lay out the new window.
    Input is never blocked on it. Missed acknowledgements use the ordinary UI.
    """
    def __init__(self, controller):
        self.c = controller
        self.ui = controller.ui
        self.serial = 0
        self.pending = self.link = None
        self.timeout = self.after = 0
        self.drag = None
        self.drag_box = self.unsent_box = None
        self.last_drag = 0.
        self.disabled_channel = None
        self.until = 0
        self.primed = None
        self.no_cache = False
        self.capturing = 0
        self.lens_channel = None
        self.launch_ticks = 0

    def lens(self, x, light=False):
        """Coalesce moves on the KMS side. No ACK in the gesture path."""
        if x < 0:
            if self.lens_channel:
                try:
                    self.lens_channel.send(PACKET.pack(RELEASE,self.serial,*([0]*10)))
                except OSError:
                    pass  # KMS timeout also releases an abandoned gesture.
                self.lens_channel = None
            return False
        if not 327<=x<=1721 or self.link:
            return False
        if self.lens_channel is None:
            wall = getattr(getattr(self.ui,"_desk",None),"overlay",None)
            if not getattr(wall,"dock_ready",False) or not self.channel():
                return False
            self.primed = None
            self.serial = (self.serial+1)%1000000
            self.lens_channel = wall.channel
        try:
            self.lens_channel.send(PACKET.pack(LENS,self.serial,*([0]*8),x,int(light)))
        except BlockingIOError:
            return True
        except OSError:
            self.lens_channel = None
            return False
        return True

    def channel(self):
        a = self.ui
        wall = getattr(getattr(a, "_desk", None), "overlay", None)
        if not wall or not wall.ready or wall.failed:
            return None
        ch = getattr(wall, "channel", None)
        if not ch or ch is self.disabled_channel:
            return None
        allowed = getattr(a, "fx_allowed", None)
        if allowed is not None:
            return ch if allowed else None
        if (not a.motion or a.look_open or a.bili_login_open or a.selected_ssid
                or getattr(a, "receive_live", False) or getattr(a, "src_mode", 0)
                or getattr(a, "song_adding", False) or getattr(a, "song_typing", False)
                or (getattr(a, "music_open", False) and getattr(a, "song_scene", False))
                or getattr(a, "dy_input", False) or getattr(a, "bili_search_open", False)
                or a.confirm_reboot or a.ambient or a.cinema):
            return None
        return ch

    def box(self, frame):
        ws = self.c.ws
        x, y, w, h = frame
        a = max(0, min(1022, round(x*1024/ws.width)))
        b = max(0, min(766, round(y*768/ws.height)))
        return (a, b, max(2,min(1024-a,round(w*1024/ws.width))),
                max(2,min(768-b,round(h*768/ws.height))))

    def send(self, op, src=(0,0,2,2), dst=(0,0,2,2), dock=0, flags=0):
        if self.link is None:
            return False
        try:
            return self.link.send(PACKET.pack(op,self.serial,*src,*dst,dock,flags)) == PACKET.size
        except (OSError, ValueError):
            return False

    def abort(self):
        if self.link:
            self.send(CANCEL)
        self.after = self.until = self.capturing = 0
        self.link = self.drag = None
        self.drag_box = self.unsent_box = None
        self.launch_ticks = 0
        self.flush()

    def flush(self):
        pending, self.pending = self.pending, None
        if pending:
            self.c.command(*pending)

    def prime(self):
        # Begin the short read on finger-down. Never wait for the copy,
        # and never reuse it for another tab, another press or a password UI.
        if self.lens_channel:
            return
        self.primed=None
        a=self.ui
        ch=self.channel()
        if not ch or self.link or a.finder_open or a.mission_open or a.quick_open or a.popover:
            return
        self.serial=(self.serial+1)%1000000
        self.link=ch
        # Prepare a cutout for a window, or a content-free shell for a new
        # Dock launch. A desktop press never grants public-window cache rights.
        top=self.c.ws.active
        flags=1 if top>=0 else 2 | (4 if getattr(a,"light_mode",False) else 0)
        if self.send(PRIME,self.box(self.c.ws.frame(top)) if top>=0 else (0,0,2,2),flags=flags):
            self.primed=ch,self.c.ws.active,time.monotonic()
        self.link=None

    def launch(self, tab):
        # Commit immediately. A later best-effort PAINT can replace the launch
        # surface without delaying the application or waiting on the compositor.
        ch=self.channel()
        prime=self.primed
        now=time.monotonic()
        if not ch or not prime or prime[0] is not ch or prime[1]!=-1 or now-prime[2]>.8:
            return
        ws=self.c.ws
        dock=512+round((DOCK.index(tab)-4)*86*1024/ws.width)
        box=self.box((34,63,ws.width-68,ws.height-179))
        self.link=ch
        # Same host CLOCK_MONOTONIC as rkstage. Discard a hint queued behind
        # the PRIME copy rather than covering an already drawn window.
        if self.send(LAUNCH,dst=box,dock=dock,flags=int(now*1000)&0x7fffffff):
            self.until=now+.44
            self.launch_ticks=2  # cross a render pass, even on a same-tick release
            self.capturing=now+.18  # defer thumbnail uploads until the live plane is ready
        else:
            self.link=None

    def start(self, kind, source, dest, tab):
        self.link=self.channel()
        if not self.link:
            return False
        prime,self.primed=self.primed,None
        if not prime or prime[0] is not self.link or prime[1]!=self.c.ws.active or time.monotonic()-prime[2]>.8:
            self.serial=(self.serial+1)%1000000
        slot=DOCK.index(tab) if tab in DOCK else 1
        dock=512+round((slot-4)*86*1024/self.c.ws.width)
        ws=self.c.ws
        flags=int(kind==HIDE and len(ws.visible)==1 and ws.order[tab].mode!=3)
        # Reuse only the immediately outgoing public tool, never an account,
        # input surface, inbox or settings pane. Match both the tab and bounds.
        public=() if self.no_cache else (0,2,5,7)
        if kind in (HIDE,SWITCH) and ws.active in public and not self.ui.partner:
            flags |= (ws.active+1)<<8
            dest=ws.frame(ws.active)
        if kind in (SWITCH,RESTORE) and tab in public:
            flags |= (tab+1)<<16
        return self.send(kind, self.box(source), self.box(dest), dock, flags)

    def command(self, op, arg):
        self.lens(-1)
        # An interrupted launch may still show the desktop under its card.
        # Never cache such a frame as the outgoing app on a rapid second tap.
        self.no_cache=bool(self.launch_ticks or self.pending or self.after)
        if self.link:
            self.primed=None
            self.abort()
        # abort commits the previous pending selection. Resolve a quick second
        # tap against that selection, even before its first frame was acknowledged.
        top = self.c.ws.active
        if op == "dock":
            op = "min" if arg >= 0 and arg == top else "go"
        self._dispatch(op, arg, top)
        return op

    def _dispatch(self, op, arg, top):
        a, ws = self.ui, self.c.ws
        kind=None
        if (self.channel() and not (a.finder_open or a.mission_open or a.quick_open or
                a.popover or a.partner or a.bili_search_open or a.dy_input)):
            if op=="min" and top==arg and top>=0:
                kind=HIDE
            elif op=="go" and arg in ws.order and arg!=top:
                kind=RESTORE if ws.order[arg].hidden else SWITCH
            elif op=="go" and top<0 and arg>=0 and arg in DOCK and arg not in ws.order:
                self.launch(arg)
            elif op=="go" and top>=0 and arg in TABS and arg not in ws.order:
                default=(34,63,ws.width-68,ws.height-179)
                if self.start(SWITCH,default,default,arg):
                    self.defer(op,arg)
                    return
            elif op=="cycle":
                keys=[k for k in ws.order if k!=top and ws.order[k].space==ws.space]
                if keys:
                    target=keys[0 if arg else -1]
                    box=ws.frame(target)
                    if self.start(SWITCH,box,box,target):
                        self.defer(op,arg)
                        return
            elif op=="space" and ws.space!=arg%3:
                kind=SWITCH
        if kind:
            box=ws.frame(arg) if op!="space" else (0,44,ws.width,ws.height-154)
            if self.start(kind,box,box,arg if op!="space" else -1):
                self.defer(op,arg)
                return
        self.primed=None
        self.c.command(op,arg)

    def defer(self, op, arg):
        self.pending=(op,arg)
        self.timeout=time.monotonic()+.14

    def move_box(self, dest, now):
        # Bound back-pressure to one position. The UI must never wait for
        # a vblank. Repeated, clamped positions only renew the stage lease.
        if dest == self.drag_box and now-self.last_drag < .65:
            self.unsent_box = None
        elif self.send(MOVE, dst=dest):
            self.drag_box, self.last_drag = dest, now
            self.unsent_box = None
        else:
            self.unsent_box = dest

    def track(self, tab, x, y, w, h):
        if tab<0:
            self.abort()
            return False
        ws=self.c.ws
        ch = self.channel()
        if ws.active != tab or self.pending or not ch or (self.drag is not None and self.link is not ch):
            if self.drag is not None:
                self.abort()
            return False
        rect=(x,y,w,h)
        now=time.monotonic()
        if self.drag!=tab:
            if self.link:
                self.abort()
            if not self.start(DRAG,ws.frame(tab),rect,tab):
                return False
            self.drag=tab
            self.drag_box, self.last_drag = self.box(rect), now
            self.unsent_box = None
        else:
            self.move_box(self.box(rect), now)
        self.until=now+2
        return True

    def commit(self,*args):
        if self.drag is not None:
            if self.unsent_box is not None:
                self.move_box(self.unsent_box, time.monotonic())
            self.send(DROP)
            self.drag_box = self.unsent_box = None
            self.drag=None
            self.after=time.monotonic()+.012
            self.until=self.after+.12
        self.c.geometry(*args)

    def tick(self):
        if self.lens_channel:
            stage = getattr(self.ui._desk, "overlay", None)
            if not getattr(stage, "dock_ready", False) or self.lens_channel is not stage.channel:
                self.lens(-1)
        now=time.monotonic()
        if self.link is None:
            return
        if self.channel() is not self.link:
            self.abort()
            return
        if self.drag is not None and self.unsent_box is not None and now < self.until:
            self.move_box(self.unsent_box, now)
        if self.link is not None:
            try:
                for _ in range(8):
                    data=self.link.recv(ANSWER.size)
                    if len(data)!=ANSWER.size:
                        raise ConnectionError
                    serial, ok=ANSWER.unpack(data)
                    if serial!=self.serial:
                        continue
                    if not ok:
                        # Fail closed for this process. A new stage after a
                        # wallpaper switch must get its own capability probe.
                        self.disabled_channel=self.link
                        self.abort()
                        return
                    if ok==3:
                        if not self.pending and self.drag is None and not self.after:
                            self.link=None
                            self.until=0
                            self.launch_ticks=0
                            self.capturing=0
                        return
                    if ok==2:
                        self.launch_ticks=0
                        self.capturing=0
                        continue
                    if self.pending:
                        op, tab = self.pending
                        target = self.c.ws.order.get(tab) if op == "go" else None
                        # A restore includes the first layout pass before its
                        # 18 presented frames. Leave room for cold content.
                        grace=.55 if op=="min" or (target and target.hidden) else .36
                        self.flush()
                        self.after=time.monotonic()+.012
                        self.until=self.after+grace
                    break
            except BlockingIOError:
                pass
            except OSError:
                self.abort()
                return
        if self.launch_ticks > 0 and now < self.until:
            self.launch_ticks -= 1
            if not self.launch_ticks:
                if not self.send(PAINT):
                    self.abort()
                    return
                self.launch_ticks=-1  # pending the compositor's capture confirmation
        if self.pending and now>=self.timeout:
            self.abort()
        elif self.after and now>=self.after:
            if not self.send(PAINT):
                self.abort()
                return
            self.after=0
            self.capturing=now+.05
        elif not self.pending and now>=self.until:
            self.abort()
