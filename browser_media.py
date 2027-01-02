"""Board capabilities and per-origin WebKit negotiation. No GTK or device writes."""
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit


TV_MODES = ("1360x768", "1280x720", "1920x1080")


class MediaProfile(NamedTuple):
    """Verified integration, not every format listed in a chip's data sheet."""
    decoder: str = "system"
    display: str = "system"
    hardware: frozenset = frozenset()
    slow_software: frozenset = frozenset()
    fallback: str = ""
    tv_modes: tuple = ()
    scale_to_720: tuple = ()
    software_compositor: bool = False

    def guard(self, mode, available):
        # Absence of a decoder is not evidence of a slow decoder. Require
        # both a measured limitation and an available alternative.
        if mode not in self.tv_modes or not (available & self.hardware):
            return frozenset()
        return self.slow_software - available


SYSTEM = MediaProfile()
RK3528 = MediaProfile(decoder="rkmpp", display="rk-vop",
                      hardware=frozenset({"h264", "hevc"}),
                      slow_software=frozenset({"av1"}), fallback="dav1d",
                      tv_modes=TV_MODES, scale_to_720=("1280x720", "1360x768"),
                      software_compositor=True)
PROFILES = {b"rockchip,rk3528": RK3528}


def platform_profile(path=Path("/proc/device-tree/compatible")):
    """Device tree strings are NUL-separated, most specific first."""
    try:
        values = path.read_bytes().split(b"\0")
    except OSError:
        return SYSTEM
    return next((PROFILES[key] for key in values if key in PROFILES), SYSTEM)


REQUIRE_HARDWARE = {
    "av1": ('video/mp4; codecs="av01*"', 'video/webm; codecs="av01*"'),
}


def _origin(uri):
    try:
        page = urlsplit(uri or "")
        if page.scheme not in ("http", "https") or page.username is not None or not page.hostname:
            return None
        port = page.port if page.port is not None else (443 if page.scheme == "https" else 80)
        return page.scheme, page.hostname, port
    except ValueError:
        return None


class TVCodecPolicy:
    """One WebView. Compatibility lasts for this top-level origin only."""

    def __init__(self, settings, guarded):
        self.origin = None
        self.compatible = False
        self.active = False
        self.set_types = getattr(settings, "set_media_content_types_requiring_hardware_support", None)
        patterns = [p for codec in sorted(guarded) for p in REQUIRE_HARDWARE.get(codec, ())]
        self.enabled = bool(patterns and self.set_types)
        if self.enabled:
            self.default = settings.get_media_content_types_requiring_hardware_support() or ""
            self.preferred = ":".join(filter(None, (self.default, *patterns)))
            self.update(None)  # Before the first page can query MediaSource.

    def update(self, uri):
        if not self.enabled:
            return
        origin = _origin(uri)
        if origin != self.origin:
            self.compatible = False
            self.origin = origin
        use_guard = not self.compatible
        if self.active != use_guard:
            self.set_types(self.preferred if use_guard else self.default)
            self.active = use_guard

    def toggle(self, uri):
        self.update(uri)
        if not self.enabled or self.origin is None:
            return False
        self.compatible = not self.compatible
        self.update(uri)
        return True
