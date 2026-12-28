"""Standalone render throughput test. Run with the desktop stopped and a restart guard.

Use Slint's own frame counts, not timer callbacks or the display refresh rate.
No network calls or changes to device settings. Usage: python bench_render.py [source-directory].
"""
import os
import sys
import time
from datetime import timedelta
from pathlib import Path

def main():
    import slint

    os.environ["SLINT_DEBUG_PERFORMANCE"] = "refresh_lazy,console"
    source = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve() / "app.slint"
    ui = slint.load_file(str(source), style="cupertino-dark").SlintOS()
    ui.active_tab = 0
    ui.clock_text = "20:46"
    ui.mem_text = "684 MB"
    ui.temp_text = "43 °C"
    ui.net_text = "2 MB/s"
    if hasattr(ui, "date_text"):
        ui.date_text = "12 月 26 日  星期六"

    started = time.monotonic()
    last = -1
    frames_requested = 0
    timer = slint.Timer()

    def invalidate():
        nonlocal last, frames_requested
        stage = int((time.monotonic() - started) / 4)
        if stage != last:
            if stage >= 3:
                # KMS cannot re-enter the Python event loop on shutdown.
                os._exit(0)
            last = stage
            ui.active_tab = [0, -1, -1][stage]
            ui.finder_open = ui.finder_keys = stage == 2
            print("scene", ["monitor", "desktop", "keyboard"][stage], flush=True)
        frames_requested += 1
        if stage == 0:
            ui.cpu_text = f"{frames_requested % 100}%"
            ui.cpu_pct = (frames_requested % 100) / 100
        elif stage == 1:
            ui.clock_text = f"20:{frames_requested % 60:02d}"
        else:
            ui.finder_text = f"Test {frames_requested}"

    timer.start(slint.TimerMode.Repeated, timedelta(milliseconds=1), invalidate)
    ui.run()

if __name__ == "__main__":
    main()
