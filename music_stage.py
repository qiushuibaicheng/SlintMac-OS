"""Transient native now-playing layer. Never put file names, text or URLs on the display socket."""
import array
import ctypes
import os
from pathlib import Path
from random import Random
import socket
import struct
import threading
from window_motion import PACKET

RECORD, PULSE, FINISH, WORDS, CLEAR = range(13,18)
_TINT = None
_W, _H = 192,144
_MV = 2  # WORDS flag. Bit 0 is still the adjacent-line scroll hint.


def _layouts(title, artist):
    """One deterministic shuffle per track. A seek reuses the same scene."""
    random = Random(title + "\0" + artist)
    variants = [random.sample(range(4), 4) for _ in range(9)]
    deck = []
    for turn in range(4):
        families = random.sample(range(9), 9)
        if deck and families[0] == deck[-1] % 9:
            families[0], families[1] = families[1], families[0]
        if turn == 3 and families[-1] == deck[0] % 9:
            families[-1], families[-2] = families[-2], families[-1]
        deck.extend(family + 9 * variants[family][turn] for family in families)
    return tuple(deck)


def _has_motion(raw):
    # A valid plain A8 mask can still have an empty trailer, e.g. after
    # ellipsizing. Only advertise MV when there is a usable landing point.
    from music_masks import WIDTH, HEIGHT, COUNT
    offset = WIDTH * HEIGHT * COUNT
    if len(raw) != offset + 64 * 16:
        return False
    start, end, left, right, top, bottom = struct.unpack_from("<IIHHHH", raw, offset)
    return start < end <= 86460000 and left < right <= WIDTH and top < bottom <= HEIGHT


def _seal(data):
    if not hasattr(os, "memfd_create"):
        return None
    import fcntl
    fd=os.memfd_create("display-texture", os.MFD_CLOEXEC|os.MFD_ALLOW_SEALING)
    try:
        if os.write(fd,data)!=len(data):
            raise OSError("short texture")
        fcntl.fcntl(fd,fcntl.F_ADD_SEALS,fcntl.F_SEAL_WRITE|fcntl.F_SEAL_GROW|
                   fcntl.F_SEAL_SHRINK|fcntl.F_SEAL_SEAL)
        return os.fdopen(fd,"rb")
    except Exception:
        os.close(fd)
        raise


def material(rgb,tone):
    """Called once on the existing sleeve worker. Optional on other displays."""
    global _TINT
    if len(rgb)!=768*768*3 or os.name!="posix":
        return None,None
    wash = None
    try:
        if _TINT is None:
            func = ctypes.CDLL(str(Path(__file__).resolve().with_name("music_tint.so"))).music_tint
            func.argtypes = [ctypes.c_void_p,ctypes.c_void_p,ctypes.c_uint32]
            func.restype = None
            _TINT = func
        pixels=bytearray(_W*_H*3)
        _TINT((ctypes.c_ubyte*len(rgb)).from_buffer(rgb),
              (ctypes.c_ubyte*len(pixels)).from_buffer(pixels),int(tone[1:],16))
        wash=pixels
    except (AttributeError,OSError,ValueError,TypeError):
        pass
    try:
        return wash,_seal(rgb)
    except OSError:
        return wash,None


class Masks:
    """One active job plus the latest request, even during scrubbing."""
    def __init__(self):
        self.lock=threading.Condition()
        self.running=False
        self.key=self.ready=self.pending=None

    def clear(self):
        with self.lock:
            self.key=self.ready=self.pending=None
            self.lock.notify()

    def request(self,key,rows,timing=None):
        with self.lock:
            if self.key==key:
                return
            self.key=key
            self.pending=(key,tuple(rows),timing)
            self.ready=None
            if self.running:
                self.lock.notify()
                return
            self.running=True
        try:
            threading.Thread(target=self._run,daemon=True,name="lyric-masks").start()
        except (OSError,RuntimeError):
            with self.lock:
                self.running=False
                self.pending=None
                self.ready=(key,None,False)

    def _run(self):
        while True:
            with self.lock:
                # Retain Pango's thread-local font cache between adjacent lines.
                if not self.pending and self.key is not None:
                    self.lock.wait(8.)
                if not self.pending:
                    self.running=False
                    return
                (key,rows,timing),self.pending=self.pending,None
            try:
                from music_masks import render,render_motion
                raw=render_motion(rows,*timing) if timing else render(rows)
                motion=bool(timing and _has_motion(raw))
                data=_seal(raw)
            except Exception:
                data,motion=None,False
            with self.lock:
                if self.key==key:
                    self.ready=key,data,motion
            raw=None
            del data,rows,key,timing

    def get(self):
        with self.lock:
            result,self.ready=self.ready,None
            return result


class Stage:
    def __init__(self):
        self.sock=self.cover=self.line=None
        self.motion_fd=None
        self.deck=()
        self.masks=Masks()
        self.serial=self.epoch=0
        self.active=self.visible=False
        self.playing=False
        self.beat=0.
        self.last_level=0
        self.accent=0
        self.position=self.last_ms=0
        self.sample=0.

    def _send(self,op,number=0,flags=0,texture=None):
        if not self.sock:
            return False
        try:
            raw=PACKET.pack(op,self.serial,self.accent,self.position,*([0]*6),number,flags)
            if texture is None:
                return self.sock.send(raw)==len(raw)
            fds=array.array("i",[texture.fileno()])
            return self.sock.sendmsg([raw],[(socket.SOL_SOCKET,socket.SCM_RIGHTS,fds)])==len(raw)
        except (OSError,ValueError):
            return False

    def stop(self,a):
        if self.sock:
            self._send(FINISH)
            self.sock=None
        if self.active:
            a.song_disc=False
        if self.visible:
            a.song_masks=False
            a.song_mv_active=False
        self.motion_fd=None
        self.deck=()
        self.line=self.cover=None
        self.active=self.visible=False
        self.masks.clear()

    def update(self,a,texture,clock,key,lines,now,accent):
        layer=getattr(getattr(a,"_desk",None),"overlay",None)
        ch=None
        if getattr(layer,"record_ready",False):
            ch=getattr(layer,"tv_music",None) or getattr(layer,"channel",None)
        if (not texture or not ch or not getattr(a,"record_allowed",False)
                or clock.state not in ("playing","paused")):
            if self.sock:
                self.stop(a)
            return
        playing=clock.state=="playing"
        # Piggyback a playhead sample on existing packets. The renderer runs
        # its own monotonic clock between samples, without per-frame UI work.
        self.position=max(0,min(86400000,round(getattr(clock,"position",0.)*1000)))
        jumped=abs(self.position-self.last_ms-(1000*(now-self.sample) if self.playing else 0))>300
        level=min(255,max(0,round(clock.level*255))) if playing else 0
        epoch=getattr(layer,"record_epoch",0)
        if not self.active or texture is not self.cover or self.sock is not ch or self.epoch!=epoch:
            self.epoch=epoch
            self.stop(a)
            self.serial=(self.serial+1)%1000000
            self.accent=accent
            self.sock=ch
            if not self._send(RECORD,level,int(playing),texture):
                self.sock=None
                return
            self.cover=texture
            self.active=a.song_disc=True
            self.playing,self.last_level,self.beat=playing,level,now+.55
            self.last_ms,self.sample=self.position,now
        elif now>=self.beat or playing!=self.playing or level!=self.last_level or (key and a.song_show_lines and jumped and self.position!=self.last_ms):
            if self._send(PULSE,level,int(playing)):
                self.playing,self.last_level,self.beat=playing,level,now+.55
                self.last_ms,self.sample=self.position,now
            elif now>self.beat+.4:
                self.stop(a)
                return
        if not key or not a.song_show_lines:
            if self.visible:
                if not self._send(CLEAR):
                    self.stop(a)
                    return
                self.visible=a.song_masks=False
                a.song_mv_active=False
            if self.masks.key is not None:
                self.masks.clear()
            self.line=None
            self.motion_fd=None
            return
        if key!=self.masks.key:
            rows=getattr(getattr(clock,"art",None),"lyrics",())
            i=key[1]
            if rows and key[0]==id(rows) and 0<=i<len(rows):
                start,text=rows[i]
                end=rows[i+1][0] if i+1<len(rows) else getattr(clock,"duration",0.)
                if not end or end<=start:
                    end=start+max(2.,min(10.,len(text)*.39))
                self.masks.request(key,lines,(round(start*1000),round(end*1000),getattr(text,"marks",())))
            else:
                self.masks.request(key,lines)
        result=self.masks.get()
        want_mv=a.song_mv
        if result and result[0]==key:
            _,data,motion=result
        elif self.line==key and self.motion_fd and want_mv!=a.song_mv_active:
            # Re-send this one sealed texture, even on a paused frame.
            # No new Pango job, no duplication of the lyric buffer.
            data,motion=self.motion_fd,True
        else:
            return
        mv=want_mv and motion and key[1]>=0
        if mv and not self.deck:
            self.deck=_layouts(getattr(a,"song_title",""),getattr(a,"song_artist",""))
        layout=self.deck[key[1]%len(self.deck)] if mv else 0
        scroll=bool(self.line and self.line[0]==key[0] and self.line[1]+1==key[1]
                    and mv==a.song_mv_active)
        if data and self._send(WORDS,layout,int(scroll) | (_MV if mv else 0),data):
            self.line=key
            self.motion_fd=data if motion else None
            if mv!=a.song_mv_active:
                a.song_mv_active=mv
            if not self.visible:
                self.visible=a.song_masks=True
        else:
            if self.visible:
                if not self._send(CLEAR):
                    self.stop(a)
                    return
                self.visible=a.song_masks=False
                a.song_mv_active=False
            self.line=None
            self.motion_fd=None
