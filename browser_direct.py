"""Short-lived permission to present one fullscreen WebKit video on a TV."""
import time


# Evaluated in the browser's isolated world. Only a boolean comes back. A
# second decoder could be feeding the plane even if its video is off screen.
PROBE = """(() => {
  if (document.hidden || document.pictureInPictureElement) return false;
  const videos = document.querySelectorAll('video');
  const w = innerWidth, h = innerHeight;
  if (!w || !h || videos.length > 16) return false;
  let player, rect;
  for (const v of videos) {
    const r = v.getBoundingClientRect();
    const style = getComputedStyle(v);
    const visible = r.width > 0 && r.height > 0 && r.right > 0 && r.bottom > 0 &&
      r.left < w && r.top < h && style.visibility === 'visible' && +style.opacity > 0 &&
      (v.checkVisibility?.({checkOpacity:true, checkVisibilityCSS:true}) ?? true);
    if (!visible && (v.paused || v.ended)) continue;
    if (!visible || player || v.paused || v.ended || v.seeking || v.error || v.readyState < 2 ||
        v.webkitPresentationMode === 'picture-in-picture' || v.mediaKeys ||
        !v.videoHeight || Math.abs(v.videoWidth / v.videoHeight - 16/9) > .05 ||
        Array.from(v.textTracks).some(t => t.mode === 'showing')) return false;
    player = v;
    rect = r;
  }
  if (!player || (document.fullscreenElement && !document.fullscreenElement.contains(player)))
    return false;
  // Test and MSE pages use a full-width, top-aligned 80/84vh video box.
  return rect.width >= .70*w && rect.height >= .65*h &&
    rect.left >= -.02*w && rect.top >= -.02*h && rect.right <= 1.02*w && rect.bottom <= 1.02*h &&
    Math.abs((rect.left + rect.right)/2 - w/2) <= .08*w &&
    Math.abs((rect.top + rect.bottom)/2 - h/2) <= .12*h;
})()"""


class DirectVideo:
    """One low-rate probe at a time. Never let a stale reply re-enable output."""

    def __init__(self, engine, loop, probe):
        self.engine, self.loop, self.probe = engine, loop, probe
        self.available = getattr(engine, "direct_available", False) is True
        self.enabled = self.available
        self.timer = None
        self.pending = None
        self.requested = False
        self.generation = 0

    def sync(self, eligible):
        watch = self.available and self.enabled and eligible
        if watch == (self.timer is not None):
            return
        self.interrupt()
        if watch:
            self.timer = self.loop.timeout_add(600, self._tick)
        else:
            # Navigation can cancel an evaluation without delivering its
            # callback. Never let it block the next document or clear its token.
            self.pending = None
            self.loop.source_remove(self.timer)
            self.timer = None

    def _drop(self):
        if self.requested:
            self.requested = False
            self.engine.set_direct(False)

    def interrupt(self):
        self.generation += 1
        self.quiet_until = time.monotonic() + 1.55
        self._drop()

    def _tick(self):
        if self.pending:
            # A stalled web process cannot keep the last frame over the UI.
            self.interrupt()
            return True
        now = time.monotonic()
        if now < self.quiet_until:
            return True
        generation = self.generation
        token = self.pending = object()

        def result(ok):
            if self.pending is not token:
                return
            self.pending = None
            if generation != self.generation:
                return
            if ok is True and time.monotonic() - now < .6 and self.engine.direct_available:
                self.engine.set_direct(True)  # Renew only on fresh evidence.
                self.requested = True
            else:
                self.interrupt()  # Probe idle/paused pages less often.

        self.probe(result)
        return True
