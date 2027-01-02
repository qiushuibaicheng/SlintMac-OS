"""Limit retained pages on small TV boxes without periodically reloading sites."""
import os
from pathlib import Path


def compact_tv(profile, mode):
    if mode not in profile.tv_modes:
        return False
    try:
        size = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, OSError, ValueError):
        return False
    return 0 < size <= 2 * 1024**3


def available_mib(source=Path("/proc/meminfo")):
    """Called only with F8 open. Do not scan process maps during playback."""
    try:
        with source.open("r", encoding="ascii") as stats:
            for line in stats:
                if line.startswith("MemAvailable:"):
                    value = int(line.split()[1])
                    return value // 1024 if value >= 0 else None
    except (OSError, IndexError, ValueError):
        pass
    return None


def make_context(web, compact):
    """Configure both processes before constructing the sole WebContext."""
    if not compact:
        return web.WebContext.get_default()
    pressure = getattr(web, "MemoryPressureSettings", None)
    if pressure is None or not web.WebContext.find_property("memory-pressure-settings"):
        return web.WebContext.get_default()

    def limits(mib, conservative):
        policy = pressure.new()
        # A long-lived video page on this box can retain 700-750 MiB.
        # A 640 MiB strict threshold triggered repeated work during playback.
        # Keep WebKit's normal polling cadence, including for the network.
        policy.set_memory_limit(min(mib, policy.get_memory_limit()))
        policy.set_conservative_threshold(conservative)
        policy.set_strict_threshold(.50)
        policy.set_kill_threshold(0)
        return policy

    network = getattr(web.WebsiteDataManager, "set_memory_pressure_settings", None)
    if network:
        network(limits(512, .33))
    return web.WebContext(memory_pressure_settings=limits(2048, .40))
