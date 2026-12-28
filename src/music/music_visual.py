"""Coalesced, bounded artwork jobs. Workers neither own nor touch Slint objects."""
import threading


class Sleeves:
    def __init__(self):
        self._lock = threading.Lock()
        self._running = False
        self._wanted = self._pending = self._ready = None

    def clear(self):
        with self._lock:
            self._wanted = self._pending = self._ready = None

    def request(self,title,artist,cover,genre):
        key = (title,artist,id(cover),genre)
        with self._lock:
            if key == self._wanted:
                return
            self._wanted = key
            self._ready = None
            self._pending = key,(title,artist,cover,genre)
            if self._running:
                return
            self._running = True
        try:
            threading.Thread(target=self._work,name="music-sleeve",daemon=True).start()
        except (OSError,RuntimeError):
            with self._lock:
                self._running = False
                self._wanted = self._pending = None

    def _work(self):
        while True:
            with self._lock:
                job,self._pending = self._pending,None
                if not job:
                    self._running = False
                    return
            key,args = job
            try:
                from music_theme import Theme, theme
                from dataclasses import replace
                result = theme(*args)
                if isinstance(result, Theme):
                    # Slint requires a writable RGB buffer. Prepare it off the
                    # event loop, then transfer ownership to the UI once.
                    from music_stage import material
                    pixels = bytearray(result.cover)
                    wash,texture = material(pixels,result.glow)
                    result = replace(result,cover=pixels,wash=wash,texture=texture)
            except Exception:
                continue
            with self._lock:
                if self._wanted == key:
                    self._ready = result

    def take(self):
        if self._ready is not None:
            with self._lock:
                result,self._ready = self._ready,None
                return result


MODES = {"order":"顺序播放","repeat":"列表循环","one":"单曲循环","shuffle":"随机播放"}


def queue_page(s,offset):
    order = s.order if s.order is not None else range(len(s.tracks))
    if offset is None:
        offset = order.index(s.index)//6*6 if s.index in order else 0
    offset = max(0,min(offset,(len(order)-1)//6*6))
    return offset,tuple(order[offset:offset+6]),len(order)
