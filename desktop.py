"""Main-thread coordinator for the desktop, the ambient clock and read-only file previews."""
import queue
import threading
import math
from pathlib import Path
import time

import native_session
from receive import Receive
from video_wall import ANIME, VideoWall
from hardware_wall import Overlay

REQUEST = "/run/slint-os/native.json"
BROWSER_REQUEST = "/run/slint-os/browser.request"
DEFAULT_WALLPAPER = "coast"


def _load_wall_assets(w, module):
    """Load raster art once. Leave the built-in SVG binding as the last resort."""
    w.has_anime = Overlay.available() or Path(ANIME).is_file()
    assets = Path(__file__).resolve().parent / "assets"
    for field, names in (("coast_art", ("coast.png", "horizon.png")), ("anime_art", ("anna.jpg",))):
        for name in names:
            path = assets / name
            if not path.is_file() or path.is_symlink():
                continue
            try:
                setattr(w, field, module.Image.load_from_path(str(path)))
            except (OSError, ValueError, RuntimeError):
                continue
            break


def _preview_worker(events, serial, kind, path):
    try:
        from quicklook import preview
        text, image = preview(kind, path)
    except Exception:
        text, image = "暂时无法预览此文件", None
    events.put((serial, text, image))


class Desktop:
    def __init__(self, w, module, write):
        self.receive = Receive(module)
        self.module, self.write = module, write
        self.previews = queue.SimpleQueue()
        self.preview_id = 0
        self.previewing = False
        self.player = None
        self._next_dock_frame = 0.
        self.overlay = None
        st = w._state
        w.wall_clock = bool(st.get("wall_clock", True))
        self.custom = st.get("wall_file", "")
        if not isinstance(self.custom, str):
            self.custom = ""
        w.video_name = Path(self.custom).name if self.custom else ""
        _load_wall_assets(w, module)
        choice = st.get("wallpaper", DEFAULT_WALLPAPER)
        self.choose(w, choice if choice in ("anime", "coast", "custom") else DEFAULT_WALLPAPER)
        self.deadline = float(st.get("focus_until", 0))
        self.duration = max(1, int(st.get("focus_length", 1500)))

    def choose(self, w, choice):
        if choice == "custom":
            try:
                if not self.custom or not native_session.validate_path("video", self.custom):
                    raise ValueError()
            except (ValueError, OSError):
                w.wall_hint = "本地视频已移动，已切换到内置壁纸"
                choice = DEFAULT_WALLPAPER
        if choice == "anime" and not w.has_anime:
            choice = "coast"
        w.wall_style = {"anime":0, "coast":1, "custom":2}[choice]
        w.video_ready = False
        w.video_paused = False
        direct = choice == "anime" and Overlay.available()
        # One owner of DRM master. Switching between Slint backgrounds keeps
        # the compositor, its texture cache and the current brightness intact.
        if self.overlay is not None and (self.overlay.video != direct or self.overlay.failed):
            self._stop_overlay()
        if direct or choice == "coast":
            self._stop_software()
        else:
            self._start_software("anime" if choice == "anime" else self.custom)
        if self.overlay is None:
            w.plane_ready = w.stage_ready = False
            if direct:
                self.overlay = Overlay(w.brightness)
            else:
                self._start_effects(w)
        return choice

    def _start_effects(self, w):
        if Overlay.effects_available():
            self.overlay = Overlay(w.brightness, effects_only=True)

    def _stop_overlay(self):
        if self.overlay is not None:
            if self.player is not None:
                self.player.set_compositor(None)
            self.overlay.close()
            self.overlay = None

    def _start_software(self, source):
        # VideoWall starts a thread. Static and MPP desktops never need it.
        if self.player is None:
            self.player = VideoWall()
            if self.overlay is not None and self.overlay.ready:
                self.player.set_compositor(self.overlay.channel)
        self._next_dock_frame = 0.
        self.player.set_source(source)

    def _stop_software(self):
        if self.player is not None:
            self.player.close()
            self.player = None

    @staticmethod
    def save(w, **values):
        w._state.update(values)
        w._save_at = time.monotonic() + .3

    def action(self, w, action):
        if action == "browser":
            # The launcher owns the executable, profile and initial page.
            # Use the normal exit path to save the workspace and release DRM.
            try:
                self.write(BROWSER_REQUEST, b"browser\n")
            except OSError:
                w.launch_text = "无法启动浏览器，请重试"
                return
            w._exit()
            return
        op, _, arg = action.partition(":")
        if op == "wall" and arg in ("anime", "coast", "custom"):
            w.wall_hint = ""
            self.save(w, wallpaper=self.choose(w, arg))
        elif op == "setvideo":
            app, path = self.receive.select(int(arg))
            if app != "video" or not path:
                w.receive_hint = "找不到这个视频，请重新选择"
                return
            if Path(path).suffix.lower() not in (".mov", ".mp4", ".m4v"):
                w.receive_hint = "视频壁纸支持 MP4、MOV 或 M4V"
                return
            self.custom = path
            w.video_name = Path(path).name
            w.wall_hint = ""
            self.save(w, wallpaper=self.choose(w, "custom"), wall_file=path)
            if getattr(w,"_windows",None):
                w._windows.command("home",0)
            else:
                w.active_tab = -1
                w.parked_tab = 6
        elif op == "pause" and w.wall_style != 1:
            w.video_paused = not w.video_paused
        elif op == "clock":
            w.wall_clock = not w.wall_clock
            self.save(w, wall_clock=w.wall_clock)
        elif op == "receive":
            self.receive.action(w, arg)
        elif op == "look" and arg.isdigit() and w.active_tab == 6:
            self._look(w, int(arg))
        elif op == "look-close":
            self._dismiss(w)
        elif op == "focus" and arg in ("0", "5", "25", "45"):
            self.duration = int(arg) * 60
            self.deadline = time.time() + self.duration if self.duration else 0
            self.save(w, focus_until=self.deadline, focus_length=self.duration)
            self.focus(w)

    def _look(self, w, i):
        if w.look_open or not 0 <= i < w.receive_names.row_count():
            return
        self.preview_id += 1
        w.look_name = w.receive_names.row_data(i)
        w.look_detail = w.receive_sizes.row_data(i) + "   ·   收件箱"
        w.look_open, w.look_ready = True, False
        kind, path = self.receive.select(i)
        if w.look_name.lower().endswith(".js"):
            w.look_text = "脚本已保存。打开音乐 → 自定义源 → 本地导入，检查后可手动启用。"
            return
        if kind not in ("photos","editor") or not path:
            w.look_text = ("这个视频可在收件箱中设为动态壁纸。" if kind == "video" else
                           "文件已保存在收件箱。快速查看支持 JPG、PNG 图片和 UTF-8 文本。")
            return
        if self.previewing:
            w.look_text = "上一份预览正在结束，稍后可重新打开。"
            return
        w.look_text = "正在准备预览…"
        self.previewing = True
        threading.Thread(target=_preview_worker, args=(self.previews,self.preview_id,kind,path),
                         daemon=True, name="quick-look").start()

    def _dismiss(self, w):
        self.preview_id += 1
        w.look_open = w.look_ready = False
        w.look_text = w.look_name = w.look_detail = ""
        w.look_image = self.module.Image()

    def _preview_poll(self, w):
        if not self.previewing:
            return
        try:
            serial,text,image = self.previews.get_nowait()
        except queue.Empty:
            return
        self.previewing = False
        if serial == self.preview_id and w.look_open and w.active_tab == 6:
            w.look_text = text
            if image is not None:
                try:
                    w.look_image = self.module.Image.load_from_array(image)
                    w.look_ready = True
                except Exception:
                    w.look_text = "图片暂时无法显示"

    def focus(self, w):
        left = max(0, math.ceil(self.deadline - time.time()))
        label = f"{left // 60:02d}:{left % 60:02d}" if left else ("已完成" if self.deadline else "")
        if w.focus_text != label:
            w.focus_text = label
            w.focus_progress = max(0., 1. - left / max(self.duration, 1)) if self.deadline else 0.

    def tick(self, w):
        self.receive.tick(w)
        self.focus(w)

    def poll(self, w):
        self._preview_poll(w)
        self.receive.poll(w)
        layer = self.overlay
        if layer is None and self.player is None:
            return
        # Volume, brightness and Control Center use the same small sheet.
        # It leaves the wallpaper visible even while a slider is being dragged.
        covered = (getattr(w,"popover",0) or getattr(w,"mission_open",False)
                   or getattr(w,"finder_open",False) or getattr(w,"film_open",False))
        music = getattr(w,"music_open",False)
        active = w.wall_style != 1 and w.active_tab == -1 and not music and not covered and not w.video_paused
        if layer is not None:
            # The enlarged music QR covers the whole screen with its own dark
            # surround. Match the software path without editing saved brightness.
            scan = (music and not covered and w.src_zoom and w.src_has_qr and w.src_mode in (2,8))
            exposed = (layer.video and w.active_tab >= 0 and not getattr(w,"zoomed",False)
                       and not (music and getattr(w,"song_scene",False))
                       and not covered and not scan and not w.video_paused)
            # Dock gestures draw on the UI plane. The independent NV12 plane
            # can keep its original cadence without any Slint frame uploads.
            layer.poll(not layer.video or active or exposed, 100 if scan and not w.quick_open else w.brightness)
            if layer.failed:
                self._stop_overlay()
                w.plane_ready = w.stage_ready = False
                if layer.video:
                    print("Direct display unavailable, switching to software video", flush=True)
                    self._start_software("anime")
                    self._start_effects(w)
            else:
                if layer.ready and not w.stage_ready:
                    w.stage_ready = True
                    w.plane_ready = layer.video
                    if not layer.video and self.player is not None:
                        self.player.set_compositor(layer.channel)
                if layer.video:
                    return
        if self.player is None:
            return
        # The unprivileged fallback shares the UI renderer. Bound uploads
        # during a gesture. Its worker holds at most one unconsumed frame.
        motion = getattr(w, "_motion", None)
        if active and motion and (motion.link or motion.lens_channel):
            active = False
        # Keep the last software frame on the TV while moving the pointer.
        # The worker sleeps until the Slint idle timer expires. This never
        # changes the user's pause preference or the independent MPP plane.
        if active and getattr(w, "pointer_busy", False):
            active = False
        if active and w.wall_busy and time.monotonic() < self._next_dock_frame:
            return
        pixels = self.player.poll(active, True)
        if self.player.error:
            # Never loop on a missing file, damaged clip or absent decoder.
            w.wall_hint = "视频无法播放，已切换到海岸。请尝试 H.264 MP4"
            self.choose(w, "coast")
        elif pixels is not None and active:
            self._next_dock_frame = time.monotonic() + .125 if w.wall_busy else 0.
            try:
                w.video_image = self.module.Image.load_from_array(pixels)
                if not w.video_ready:
                    w.video_ready = True
            except Exception:
                w.wall_hint = "无法显示视频，已切换到海岸"
                self.choose(w, "coast")

    def close(self):
        self._stop_overlay()
        self.receive.close()
        self._stop_software()
