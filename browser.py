"""One on-demand, sandboxed GTK browser for a TV or the original touchscreen."""
import json
import os
from pathlib import Path
import signal
import sys
import time
from urllib.parse import urlsplit

import browser_home
from browser_direct import DirectVideo, PROBE
from browser_media import TVCodecPolicy
from browser_memory import available_mib, compact_tv, make_context
from browser_model import Library, allowed, normalize
from browser_engine import VideoEngine

if __name__ == "__main__" and not os.geteuid():
    raise SystemExit("The browser must run under the desktop client account")

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gdk, GLib, Gtk, Pango, WebKit2 as Web


STYLE = b"""
window, #bar { background: #122137; color: #edf7ff; }
#bar { padding: 9px 14px; border-bottom: 1px solid #30425b; }
button, entry { font-size: 17px; color: #edf7ff; box-shadow: none;
  background-image: none; border: 1px solid transparent; border-radius: 11px;
  padding: 0 9px; min-width: 22px; min-height: 40px; }
button { background-color: transparent; }
button:disabled { color: #60728b; }
button:hover, button:focus { background-color: #294462; }
button:active { background-color: #305d77; }
entry { background: #21354e; color: #f1f8ff; border-color: #32475f; padding: 0 14px; }
entry:focus { border-color: #5ddbcc; background: #1c324c; }
entry selection { background: #147d83; color: white; }
entry progress { background: #66d9ca; border: none; }
#favorite, #active { color: #79ebd5; background: #1e4050; }
#exit { background: #263d55; padding: 0 14px; }
#exit:hover { background: #355974; }
#direct { color: #adffee; background: #18515b; padding: 0 14px; }
#direct:hover, #direct:focus { background: #167379; }
popover, popover > box, scrolledwindow, viewport { background: #162a40; color: #eaf5ff; }
popover { border: 1px solid #3b536c; border-radius: 14px; }
popover label { font-size: 16px; }
popover scale value { color: #d7f9fa; font-size: 16px; }
popover scale trough { background: #526a84; min-height: 5px; }
popover scale highlight { background: #69ead8; }
#message { background: rgba(13, 32, 51, 0.96); color: #c5fff6; padding: 11px 17px;
 border-radius: 12px; font-size: 17px; font-weight: 600; }
"""

# The isolated script world has no back channel to the launcher. Changing the
# playback rate or location does not replace a site's controls or subtitles.
VIDEO = """(function(){
 let v, best=-1;
 for(const item of document.querySelectorAll('video')){
   const r=item.getBoundingClientRect(), style=getComputedStyle(item);
   const width=Math.max(0,Math.min(innerWidth,r.right)-Math.max(0,r.left));
   const height=Math.max(0,Math.min(innerHeight,r.bottom)-Math.max(0,r.top));
   const visible=width*height>0 && style.visibility==='visible' && +style.opacity>0 &&
     (item.checkVisibility?.({checkOpacity:true,checkVisibilityCSS:true}) ?? true);
   if(!visible)continue;
   const score=(!item.paused&&!item.ended?2:0)+width*height/Math.max(1,innerWidth*innerHeight);
   if(score>best){v=item;best=score;}
 }
 if(!v)return '';
 // Keep the target inside the isolated world. Never send source URLs to GTK.
 function remember(id) {
   const targets=globalThis.slintTargets ??= new WeakMap();
   if(!targets.has(v))v.addEventListener('emptied',()=>targets.delete(v),{once:true});
   targets.set(v,{id,src:v.currentSrc,stream:v.srcObject});
 }
 function matches(id) {
   const target=globalThis.slintTargets?.get(v);
   return target?.id===id && target.src===v.currentSrc && target.stream===v.srcObject;
 }
 %s
 const q=v.getVideoPlaybackQuality?.();
 const ranges=v.buffered, t=v.currentTime;
 let ahead=0;
 for(let i=0;i<ranges.length;i++){
   if(ranges.start(i)<=t && ranges.end(i)>=t){ahead=ranges.end(i)-t;break;}
 }
 return JSON.stringify([v.videoWidth,v.videoHeight,v.paused,q?.totalVideoFrames||0,
   q?.droppedVideoFrames||0, v.playbackRate, t, v.duration, !!v.seekable.length,
   v.readyState,v.networkState,v.error?.code||0,v.ended,v.seeking,ahead,!!q]);
})()"""
WORLD = "SlintMacPlayback"
MODIFIERS = frozenset(("Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
                       "Super_L", "Super_R", "Meta_L", "Meta_R", "ISO_Level3_Shift",
                       "Caps_Lock", "Num_Lock", "Scroll_Lock"))


class Browser:
    def __init__(self, engine, library):
        self.engine, self.library = engine, library
        self.full = self.site_full = self.diagnostics = self.closing = False
        self.direct = DirectVideo(engine, GLib, self.probe_direct)
        self.native_full = False
        self.committed = False
        self.tools_timer = None
        self.edge_timer = self.edge = None
        self.popup = self.sample = self.banner_timer = None
        self.reading = False
        self.document = object()
        self.media_menu = 0
        self.entry_select_idle = None
        self.win = Gtk.Window(title="SlintMac 浏览器")
        self.win.set_role("slint-browser")
        self.win.set_default_size(960, 640)
        self.win.set_decorated(False)
        self.win.maximize()
        self.win.connect("delete-event", self.quit)
        self.win.connect("key-press-event", self.key)
        screen = self.win.get_screen()
        css = Gtk.CssProvider()
        css.load_from_data(STYLE)
        Gtk.StyleContext.add_provider_for_screen(screen, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
        self.base = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.win.add(self.base)
        self.bar = Gtk.Box(spacing=5)
        self.bar.set_name("bar")
        self.base.pack_start(self.bar, False, False, 0)
        self.back = self.icon("go-previous-symbolic", "后退  Alt+←", lambda: self.view.go_back())
        self.forward = self.icon("go-next-symbolic", "前进  Alt+→", lambda: self.view.go_forward())
        self.icon("view-refresh-symbolic", "刷新  F5", self.reload)
        self.icon("go-home-symbolic", "起始页  Alt+Home", self.home)
        self.entry = Gtk.Entry()
        self.entry.set_placeholder_text("输入网址或搜索内容    Ctrl+L")
        self.entry.set_max_length(8192)
        self.entry.set_width_chars(12)
        self.entry.connect("activate", self.submit)
        self.entry.connect("focus-in-event", self.focus_entry)
        self.bar.pack_start(self.entry, True, True, 5)
        self.star = self.icon("non-starred-symbolic", "收藏此页  Ctrl+D", self.bookmark)
        self.saved = self.icon("user-bookmarks-symbolic", "我的收藏  Ctrl+B", lambda: self.listing(True))
        self.recent = self.icon("document-open-recent-symbolic", "浏览历史  Ctrl+H", lambda: self.listing(False))
        self.speed = self.textbutton("1×", self.rates)
        self.speed.set_tooltip_text("网页视频 · 播放、进度与倍速" +
                                    (" · 全屏硬件直出 F9" if self.direct.available else ""))
        self.monitor = self.textbutton("帧率", self.stats)
        self.monitor.set_tooltip_text("视频统计  F8")
        self.icon("view-fullscreen-symbolic", "全屏  F11 · Esc 返回", self.toggle_full)
        self.textbutton("退出", self.quit).set_name("exit")
        self.overlay = Gtk.Overlay()
        self.base.pack_start(self.overlay, True, True, 0)
        self.compact = compact = compact_tv(engine.profile, os.getenv("SLINT_BROWSER_DISPLAY"))
        context = make_context(Web, compact)
        engine.configure(context)
        context.set_cache_model(Web.CacheModel.DOCUMENT_BROWSER if compact else Web.CacheModel.WEB_BROWSER)
        data = Path(os.environ["XDG_DATA_HOME"]) / "slint-browser"
        data.mkdir(mode=0o700, parents=True, exist_ok=True)
        context.get_cookie_manager().set_persistent_storage(
            str(data / "cookies.sqlite"), Web.CookiePersistentStorage.SQLITE)
        context.connect("download-started", lambda _, item: item.cancel())
        self.view = v = Web.WebView.new_with_context(context)
        settings = v.get_settings()
        if compact:
            settings.set_enable_page_cache(False)
        self.codec_policy = TVCodecPolicy(settings, engine.guarded)
        if self.codec_policy.enabled:
            # Only the top-level URI drives this policy. A cross-site frame
            # must not undo it while the main player is selecting a stream.
            v.connect("notify::uri", self.select_codec)
            self.speed.set_tooltip_text(self.speed.get_tooltip_text() + " · 兼容播放 F7")
        settings.set_enable_fullscreen(True)
        settings.set_enable_mediasource(True)
        settings.set_enable_media_stream(False)
        settings.set_enable_developer_extras(False)
        settings.set_allow_file_access_from_file_urls(False)
        settings.set_allow_universal_access_from_file_urls(False)
        if engine.profile.software_compositor:
            settings.set_hardware_acceleration_policy(Web.HardwareAccelerationPolicy.NEVER)
        settings.set_media_playback_allows_inline(True)
        settings.set_media_playback_requires_user_gesture(True)
        settings.set_enable_write_console_messages_to_stdout(False)
        level = max(0, min(100, int(os.environ.get("SLINT_BROWSER_VOLUME", "80"))))
        if not level:
            v.set_is_muted(True)
        cap = "document.addEventListener('loadstart',e=>{if(e.target instanceof HTMLMediaElement)" \
              "e.target.volume=Math.min(e.target.volume,%s);},true);" % (level/100)
        v.get_user_content_manager().add_script(Web.UserScript.new_for_world(
            cap, Web.UserContentInjectedFrames.ALL_FRAMES, Web.UserScriptInjectionTime.START,
            WORLD, None, None))
        v.set_background_color(Gdk.RGBA(.07,.13,.21,1))
        display = screen.get_display()
        monitor = display.get_primary_monitor() or display.get_monitor(0)
        self.zoom = 1.18 if monitor and monitor.get_geometry().width >= 1800 else 1.0
        v.set_zoom_level(self.zoom)
        self.overlay.add(v)
        self.hud = self.message(Gtk.Align.START)
        self.banner = self.message(Gtk.Align.END)
        self.tools = Gtk.Box(spacing=8)
        self.tools.set_valign(Gtk.Align.START)
        self.tools.set_halign(Gtk.Align.START)
        self.tools.set_margin_top(10)
        self.tools.set_margin_start(12)
        back = self.textbutton("退出全屏", self.leave_full, False)
        back.set_name("exit")
        self.tools.add(back)
        if self.direct.available:
            self.direct_button = self.textbutton("关闭直出", self.toggle_direct, False)
            self.direct_button.set_name("direct")
            self.tools.add(self.direct_button)
            for button in (back, self.direct_button):
                button.add_events(Gdk.EventMask.POINTER_MOTION_MASK)
                button.connect("motion-notify-event", self.activity)
            self.win.connect("notify::is-active", self.sync_direct)
            self.win.connect("window-state-event", self.window_state)
            v.connect("notify::has-focus", self.sync_direct)
            v.connect("notify::uri", self.location_changed)
            v.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK |
                         Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.SCROLL_MASK |
                         Gdk.EventMask.SMOOTH_SCROLL_MASK | Gdk.EventMask.TOUCH_MASK)
            v.connect("event", self.activity)
        self.overlay.add_overlay(self.tools)
        self.tools.show_all()
        self.tools.set_no_show_all(True)
        self.tools.hide()
        v.connect("decide-policy", self.navigate)
        v.connect("load-changed", self.loaded)
        v.connect("notify::uri", self.update)
        v.connect("notify::estimated-load-progress", self.progress)
        v.connect("enter-fullscreen", self.site_enter)
        v.connect("leave-fullscreen", self.site_leave)
        v.connect("web-process-terminated", self.crashed)
        v.connect("permission-request", self.deny)
        v.connect("run-file-chooser", self.deny_file)
        v.connect("close", lambda *_: self.home())
        v.connect("button-press-event", self.mouse)
        self.win.show_all()
        if self.direct.available:
            # Let the real toolbar paint first. WebKit's first load_html()
            # synchronously launches subprocesses on this board.
            self.view.grab_focus()
            GLib.idle_add(self.start_page)
        else:
            self.home()
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self.quit)

    def button(self, child, action, bar=True):
        b = Gtk.Button()
        b.add(child)
        b.connect("clicked", lambda *_: action())
        if bar:
            b.set_focus_on_click(False)
            self.bar.pack_start(b, False, False, 0)
        return b

    def icon(self, name, tip, action):
        b = self.button(Gtk.Image.new_from_icon_name(name, Gtk.IconSize.LARGE_TOOLBAR), action)
        b.set_tooltip_text(tip)
        return b

    def textbutton(self, text, action, bar=True):
        return self.button(Gtk.Label(label=text), action, bar)

    def message(self, position):
        label = Gtk.Label()
        label.set_name("message")
        label.set_halign(Gtk.Align.CENTER if position == Gtk.Align.END else Gtk.Align.END)
        label.set_valign(position)
        label.set_margin_top(16)
        label.set_margin_end(16)
        label.set_margin_bottom(24)
        label.set_no_show_all(True)
        self.overlay.add_overlay(label)
        self.overlay.set_overlay_pass_through(label, True)
        return label

    def notify(self, text):
        if self.banner_timer:
            GLib.source_remove(self.banner_timer)
        self.banner.set_text(text)
        self.banner.show()
        def hide():
            self.banner.hide()
            self.banner_timer = None
            return False
        self.banner_timer = GLib.timeout_add(2200, hide)

    def start_page(self):
        # Do not navigate away from an early submission or steal entry focus.
        if not self.closing and not self.view.get_uri() and not self.view.is_loading():
            self.load_home()
        return False

    def load_home(self):
        self.view.load_html(browser_home.render(self.library.bookmarks()), "about:blank")

    def home(self):
        self.load_home()
        self.view.grab_focus()

    def open(self, url):
        if allowed(url):
            self.view.load_uri(url)
            self.view.grab_focus()
        else:
            self.notify("请输入网址或搜索关键词")

    def submit(self, entry):
        self.open(normalize(entry.get_text()))

    def reload(self):
        if allowed(self.view.get_uri()):
            self.view.reload()
        else:
            self.home()

    def focus_entry(self, *event):
        if self.entry_select_idle is not None:
            GLib.source_remove(self.entry_select_idle)
            self.entry_select_idle = None
        if not event:  # Ctrl+L, including when the entry already has focus.
            self.entry.select_region(0, -1)
            return False
        text = self.entry.get_text()
        def select():
            self.entry_select_idle = None
            if (self.entry.is_focus() and self.entry.get_text() == text
                    and not self.entry.get_selection_bounds()):
                self.entry.select_region(0, -1)
            return False
        self.entry_select_idle = GLib.idle_add(select)
        return False

    def navigate(self, view, decision, kind):
        if kind not in (Web.PolicyDecisionType.NAVIGATION_ACTION, Web.PolicyDecisionType.NEW_WINDOW_ACTION):
            return False
        action = decision.get_navigation_action()
        uri = action.get_request().get_uri()
        if kind == Web.PolicyDecisionType.NEW_WINDOW_ACTION:
            decision.ignore()
            if action.is_user_gesture() and allowed(uri):
                GLib.idle_add(self.open, uri)
            return True
        if uri != "about:blank" and not allowed(uri):
            decision.ignore()
            return True
        return False

    @staticmethod
    def deny(_, request):
        request.deny()
        return True

    @staticmethod
    def deny_file(_, request):
        request.cancel()
        return True

    def update(self, view, *_):
        if getattr(self, "full", False):
            return  # Keep hidden toolbar and bookmark queries off the playback path.
        url = view.get_uri() or ""
        if not self.entry.is_focus():
            self.entry.set_text(url if allowed(url) else "")
            self.entry.set_position(0)
        self.back.set_sensitive(view.can_go_back())
        self.forward.set_sensitive(view.can_go_forward())
        saved = self.library.starred(url)
        self.star.set_sensitive(allowed(url))
        self.star.set_name("favorite" if saved else "regular")
        self.star.get_child().set_from_icon_name(
            "starred-symbolic" if saved else "non-starred-symbolic", Gtk.IconSize.LARGE_TOOLBAR)

    def progress(self, view, *_):
        done = view.get_estimated_load_progress()
        self.entry.set_progress_fraction(done if done < 1 else 0)

    def loaded(self, view, event):
        if event == Web.LoadEvent.STARTED:
            # A cancelled evaluation from the old document must not leave
            # the new one waiting for a reply that will never arrive.
            self.reading = False
            self.document = object()
            self.committed = False
            self.direct.sync(False)
            if self.popup:
                self.popup.destroy()
                self.popup = None
            self.speed.get_child().set_text("1×")
            self.sample = None
        if event == Web.LoadEvent.COMMITTED:
            # A long video may keep the page loading well into playback.
            # Require the new document and let its video readiness decide.
            self.committed = True
            self.sync_direct()
        if event == Web.LoadEvent.FINISHED:
            self.library.visit(view.get_title(), view.get_uri())
            self.entry.set_progress_fraction(0)
            self.sync_direct()
        self.update(view)

    def crashed(self, *_):
        self.loaded(self.view, Web.LoadEvent.STARTED)
        self.site_full = False
        self.set_full(False)
        self.notify("网页进程已停止，可以刷新或返回起始页")

    def bookmark(self):
        uri = self.view.get_uri()
        if not allowed(uri):
            return
        before = self.library.starred(uri)
        after = self.library.toggle(self.view.get_title(), uri)
        self.update(self.view)
        self.notify("已加入收藏" if after else "已取消收藏" if before else "临时授权页面不会保存")

    def popover(self, anchor):
        if self.popup:
            self.popup.destroy()
        self.popup = Gtk.Popover.new(anchor)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        box.set_border_width(12)
        self.popup.add(box)
        return box

    def listing(self, saved):
        anchor = self.saved if saved else self.recent
        if self.popup and self.popup.get_visible() and self.popup.get_relative_to() is anchor:
            return
        items = self.library.bookmarks() if saved else self.library.history()
        box = self.popover(anchor)
        popup = self.popup
        top = Gtk.Box()
        top.pack_start(Gtk.Label(label="我的收藏" if saved else "浏览历史"), False, False, 10)
        if not saved and items:
            def clear():
                self.library.clear_history()
                popup.popdown()
                self.view.grab_focus()
                self.notify("已清除浏览历史")
            top.pack_end(self.textbutton("清空历史", clear, False), False, False, 0)
        box.pack_start(top, False, False, 0)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_size_request(420, min(400, max(80, len(items)*50)))
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        scroll.add(content)
        box.add(scroll)
        def select(url):
            popup.popdown()
            self.open(url)
        # Build only a page of GTK widgets, even with a full history.
        size, page = 16, 0
        pages = (len(items) + size - 1) // size
        def show(index):
            nonlocal page
            page = index
            for child in content.get_children():
                child.destroy()
            for title, url in items[page*size:(page+1)*size]:
                host = urlsplit(url).hostname
                name = Gtk.Label(label=title or host, xalign=0)
                name.set_ellipsize(Pango.EllipsizeMode.END)
                name.set_max_width_chars(25)
                b = self.button(name, lambda url=url: select(url), False)
                b.set_tooltip_text(host)
                content.pack_start(b, False, False, 0)
            content.show_all()
            scroll.get_vadjustment().set_value(0)
            if pages > 1:
                previous.set_sensitive(page > 0)
                following.set_sensitive(page + 1 < pages)
                number.set_text(f"{page + 1} / {pages}")
        if pages > 1:
            nav = Gtk.Box(spacing=8)
            previous = self.textbutton("上一页", lambda: show(max(0, page - 1)), False)
            following = self.textbutton("下一页", lambda: show(min(pages - 1, page + 1)), False)
            number = Gtk.Label()
            nav.pack_start(previous, False, False, 0)
            nav.pack_start(number, True, True, 0)
            nav.pack_end(following, False, False, 0)
            box.add(nav)
        if not items:
            content.add(Gtk.Label(label="这里还没有内容"))
        else:
            show(0)
        popup.show_all()

    def rates(self):
        box = self.popover(self.speed)
        popup = self.popup
        self.media_menu += 1
        menu = self.media_menu
        def control(code):
            if popup is not self.popup or not popup.get_visible():
                return
            popup.popdown()
            self.view.grab_focus()
            self.video(f"if(!matches({menu}))return '';{code}", True)
        slider = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, .001)
        slider.set_draw_value(False)
        slider.set_size_request(320, 36)
        slider.set_no_show_all(True)
        box.add(slider)
        def position(data):
            if popup is not self.popup or not popup.get_visible() or not data[8]:
                return
            current, duration = data[6:8]
            if current is None or not duration or not 0 < duration < 864000:
                return  # Leave live timelines to the site's own player.
            def fmt(seconds):
                minutes, seconds = divmod(int(seconds), 60)
                return f"{minutes}:{seconds:02d}"
            slider.set_value(current / duration)
            slider.set_draw_value(True)
            slider.set_value_pos(Gtk.PositionType.TOP)
            slider.connect("format-value", lambda _, value: fmt(value*duration)+" / "+fmt(duration))
            def seek(_, event):
                if event.type == Gdk.EventType.BUTTON_RELEASE and event.button != 1:
                    return False
                # Only seek on release so dragging never decodes every preview.
                if event.type == Gdk.EventType.KEY_RELEASE and Gdk.keyval_name(event.keyval) not in (
                        "Left", "Right", "Up", "Down", "Home", "End", "Page_Up", "Page_Down"):
                    return False
                value = slider.get_value()*duration
                control(f"if(v.seekable.length && Math.abs(v.duration-{duration})<1)"
                        f"v.currentTime={value:.3f};")
                return False
            slider.connect("button-release-event", seek)
            slider.connect("key-release-event", seek)
            slider.show()
        self.video(f"remember({menu});", callback=position)
        controls = Gtk.Box(spacing=4)
        for label, code in (("−10 秒", "v.currentTime=Math.max(0,v.currentTime-10);"),
                            ("播 / 停", "v.paused?v.play():v.pause();"),
                            ("+10 秒", "v.currentTime+=10;")):
            controls.add(self.textbutton(label, lambda js=code: control(js), False))
        box.add(controls)
        box.add(Gtk.Separator())
        def choose(value):
            control("v.playbackRate=%s;" % value)
        rates = Gtk.Grid(column_homogeneous=True, column_spacing=5, row_spacing=4)
        for i, rate in enumerate((.5, .75, 1, 1.25, 1.5, 1.75, 2, 2.5)):
            rates.attach(self.textbutton(f"{rate}×", lambda value=rate: choose(value), False),
                         i % 4, i // 4, 1, 1)
        box.add(rates)
        if self.codec_policy.enabled and self.codec_policy.origin:
            box.add(Gtk.Separator())
            mode = "恢复硬解优先" if self.codec_policy.compatible else "启用兼容播放"
            box.add(self.textbutton(mode + "并刷新本页", lambda: self.toggle_codec(refresh=True), False))
            box.add(Gtk.Label(label="仅当前网站生效，F7 切换后可手动刷新"))
        if self.direct.available:
            box.add(Gtk.Separator())
            label = "全屏硬件直出    " + ("已开启" if self.direct.enabled else "已关闭") + "    F9"
            switch = self.textbutton(label, self.toggle_direct, False)
            switch.set_name("direct" if self.direct.enabled else "exit")
            box.add(switch)
            box.add(Gtk.Label(label="鼠标停在上沿或下沿可显示控件，F9 恢复完整网页"))
        self.popup.show_all()

    def probe_direct(self, done):
        def result(view, task):
            try:
                value = view.evaluate_javascript_finish(task)
                ok = value is not None and value.is_boolean() and value.to_boolean()
            except (GLib.Error, TypeError):
                ok = False
            done(ok)
        self.view.evaluate_javascript(PROBE, -1, WORLD, None, None, result)

    def sync_direct(self, *_):
        self.direct.sync(self.full and self.native_full and not self.closing and not self.diagnostics
                         and self.win.is_active() and self.view.has_focus() and self.committed
                         and allowed(self.view.get_uri()))

    def window_state(self, _, event):
        self.native_full = bool(event.new_window_state & Gdk.WindowState.FULLSCREEN)
        self.sync_direct()
        return False

    def select_codec(self, view, *_):
        self.codec_policy.update(view.get_uri())

    def toggle_codec(self, refresh=False):
        if not self.codec_policy.toggle(self.view.get_uri()):
            return
        if self.popup and self.popup.get_visible():
            self.popup.popdown()
        mode = "兼容播放" if self.codec_policy.compatible else "硬解优先"
        if refresh:
            self.reload()
        else:
            self.notify(mode + "已开启，按 F5 刷新本页后生效")

    def location_changed(self, *_):
        # replaceState/hash updates often track progress. A real navigation
        # revokes the grant at STARTED, before the next document can render.
        self.sync_direct()

    def toggle_direct(self):
        if self.popup and self.popup.get_visible():
            self.popup.popdown()
        self.direct.enabled = not self.direct.enabled
        if self.direct.enabled and self.diagnostics:
            self.stats()
        self.direct_button.get_child().set_text("关闭直出" if self.direct.enabled else "开启直出")
        self.view.grab_focus()
        self.sync_direct()
        self.notify("已开启全屏硬件直出，可能遮挡网页弹幕和字幕" if self.direct.enabled
                    else "已关闭全屏硬件直出，显示完整网页")

    def reveal_tools(self):
        # One expiry timer even during continuous mouse motion.
        self.tools.show()
        self.tools_until = time.monotonic() + 1.5
        if self.tools_timer:
            return
        def hide():
            left = self.tools_until - time.monotonic()
            if left > 0:
                self.tools_timer = GLib.timeout_add(max(1, int(left*1000)), hide)
            else:
                self.tools_timer = None
                self.tools.hide()
            return False
        self.tools_timer = GLib.timeout_add(1500, hide)

    def clear_edge(self):
        if self.edge_timer:
            GLib.source_remove(self.edge_timer)
            self.edge_timer = None
        self.edge = None

    def pointer_motion(self, event):
        # The TV driver uses physical pixels and a software X cursor. Forward
        # only passive motion over video to the independent hardware cursor.
        buttons = (Gdk.ModifierType.BUTTON1_MASK | Gdk.ModifierType.BUTTON2_MASK |
                   Gdk.ModifierType.BUTTON3_MASK)
        if (not self.direct.enabled or not self.engine.pointer_available or
                event.state & buttons or event.get_pointer_emulated()):
            self.clear_edge()
            self.direct.interrupt()
            self.reveal_tools()
            return False
        x, y = int(event.x_root), int(event.y_root)
        height = self.win.get_allocated_height()
        edge = "top" if y < 76 else "bottom" if y >= height * .84 else None
        if self.edge != edge:
            self.clear_edge()
        native = self.direct.requested and self.engine.move_pointer(x, y)
        if not edge:
            if self.direct.requested and not self.engine.pointer_available:
                self.direct.interrupt()
            return native
        if not native:
            self.direct.interrupt()
            if edge == "top":
                self.reveal_tools()
            return False
        # Crossing a control strip should not revoke scanout. Let the page
        # receive edge hover so its controls are ready at handoff.
        self.edge_last = time.monotonic()
        if not self.edge_timer:
            self.edge = edge
            def reveal():
                remaining = .18 - (time.monotonic() - self.edge_last)
                if remaining > 0:
                    self.edge_timer = GLib.timeout_add(max(1, int(remaining*1000)), reveal)
                    return False
                self.edge_timer = self.edge = None
                if self.full and self.direct.requested:
                    self.direct.interrupt()
                    if edge == "top":
                        self.reveal_tools()
                return False
            self.edge_timer = GLib.timeout_add(180, reveal)
        return False

    def activity(self, widget, event):
        if self.full and event.type == Gdk.EventType.MOTION_NOTIFY and widget is self.view:
            return self.pointer_motion(event)
        if self.full and event.type in (
                Gdk.EventType.MOTION_NOTIFY, Gdk.EventType.SCROLL, Gdk.EventType.BUTTON_PRESS,
                Gdk.EventType.BUTTON_RELEASE, Gdk.EventType.TOUCH_BEGIN,
                Gdk.EventType.TOUCH_UPDATE, Gdk.EventType.TOUCH_END):
            self.direct.interrupt()
            if event.type == Gdk.EventType.MOTION_NOTIFY:
                self.reveal_tools()
        return False

    def video(self, command="", explicit=False, callback=None):
        # Playback actions never consume the outstanding diagnostic request.
        poll = self.diagnostics and not command and not explicit and callback is None
        if poll:
            token = self.reading = object()
            self.reading_since = time.monotonic()
        else:
            token = (self.document, self.media_menu)
        def result(view, task):
            try:
                value = view.evaluate_javascript_finish(task)
                text = value.to_string() if value is not None else ""
                data = json.loads(text) if text and len(text) < 256 else None
            except (GLib.Error, ValueError, TypeError):
                data = None
            if poll:
                if self.reading is not token or not self.diagnostics:
                    return
                self.reading = False
            elif token != (self.document, self.media_menu) or self.closing:
                return
            if data:
                self.speed.get_child().set_text(f"{data[5]:g}×")
                if callback:
                    callback(data)
            elif explicit:
                self.notify("此页未找到可控制的视频")
            if poll:
                self.refresh_stats(data)
        self.view.evaluate_javascript(VIDEO % command, -1, WORLD, None, None, result)

    def refresh_stats(self, data, pending=False):
        frame, fps = self.engine.sample()
        text = []
        if frame:
            text.append(self.engine.hardware_label if frame.hw and not frame.sw else "软件解码")
            codec = "AV1" if frame.codec == 1 else f"H.{frame.codec}"
            text.append(f"{codec}   {frame.width} × {frame.height}")
            if fps is not None:
                text.append(f"解码 {fps:.1f} fps")
        elif not data:
            mode, rate = os.getenv("SLINT_BROWSER_DISPLAY"), os.getenv("SLINT_BROWSER_HZ")
            if mode:
                text.append(mode + ("   " + rate + " Hz" if rate else ""))
        else:
            text.append(f"网页视频   {data[0]} × {data[1]}")
        detail = ""
        if pending:
            delay = time.monotonic() - self.reading_since
            text.append(f"网页脚本未响应 {delay:.0f} 秒" if delay >= 2 else "正在检测网页")
        elif not data:
            self.sample = None
            text.append("等待网页视频")
        else:
            now = time.monotonic()
            pos = data[6] or 0
            ready, network, error, ended, seeking, ahead, quality = data[9:]
            state = (f"视频错误 {error}" if error else "已结束" if ended else
                     "正在定位" if seeking else "暂停" if data[2] else
                     "无可用视频源" if network == 3 else "缓冲中" if ready < 3 else "播放中")
            active = not (error or ended or seeking or data[2])
            since = now
            if active and self.sample:
                last, total, dropped, previous, since = self.sample
                if quality and now-last > .4 and data[3] >= total:
                    # getVideoPlaybackQuality includes dropped frames in its total.
                    if data[4] >= dropped:
                        presented = max(0, data[3]-total - (data[4]-dropped))
                        text.append(f"网页 {presented/(now-last):.1f} fps")
                if pos != previous or data[3] != total:
                    since = now
                if quality and pos > previous and data[3] == total:
                    state = "时间前进，视频帧未更新"
                elif now-since >= 3:
                    state = ("缓冲中 · " if ready < 3 else "") + f"{int(now-since)} 秒无进展"
            self.sample = (now, data[3], data[4], pos, since) if active else None
            if quality:
                text.append(f"网页丢帧 {data[4]}")
            detail = f"\n{state}   ·   进度 {pos:.1f} 秒   ·   已缓冲 {ahead or 0:.1f} 秒"
        label = "   ·   ".join(text) + detail
        if self.codec_policy.enabled and self.codec_policy.origin:
            if self.codec_policy.compatible:
                label += "\n兼容播放   ·   F7 恢复硬解优先"
            elif not data or data[10] == 3 or data[11] == 4:
                label += "\n若网站只提供 AV1，按 F7 开启兼容播放，再按 F5 刷新"
        scan = self.engine.last_scanout()
        if scan:
            rate, count, slow, skipped = scan
            label += (f"\n最近硬件直出   {rate:.2f} fps   ·   提交 {count} 帧"
                      f"   ·   超过 48 ms {slow} 次   ·   追帧跳过 {skipped}")
        if (frame and frame.hw and not frame.sw and data and not data[2] and not data[12]
                and self.engine.direct_available is True):
            if self.full:
                label += "\n查看统计时暂用网页合成，关掉面板后可恢复直出" if self.direct.enabled else "\n网页合成   ·   F9 开启硬件直出"
            elif self.direct.enabled:
                label += "\n网页合成   ·   关闭统计，使用播放器全屏可尝试硬件直出"
            else:
                label += "\n网页合成   ·   F9 开启后使用播放器全屏"
        if getattr(self, "compact", False):
            free = available_mib()
            if free is not None:
                label += f"\n系统可用内存   {free} MiB"
        self.hud.set_text(label)

    def stats(self):
        self.diagnostics = not self.diagnostics
        self.sync_direct()
        self.monitor.set_name("active" if self.diagnostics else "regular")
        self.hud.set_visible(self.diagnostics)
        if self.diagnostics:
            self.sample = None
            self.hud.set_text("正在检测视频")
            self.video()
            def tick():
                if self.reading:
                    # Keep decoder and VOP telemetry live even if JS hangs.
                    self.refresh_stats(None, pending=True)
                else:
                    self.video()
                return True
            self.timer = GLib.timeout_add(1050, tick)
        else:
            self.reading = False
            GLib.source_remove(self.timer)

    def set_full(self, on):
        self.full = on
        self.sync_direct()
        self.bar.set_visible(not on)
        self.tools.set_visible(on and self.win.get_scale_factor() > 1)
        if on:
            self.win.fullscreen()
            self.view.grab_focus()
            tip = "Esc 退出全屏    遥控器主页键或 F12 返回桌面"
            if self.direct.available:
                self.reveal_tools()
                tip += "    鼠标停在上下沿显示控件    F9 显示弹幕和字幕" if self.direct.enabled else "    F9 开启硬件直出"
            self.notify(tip)
        else:
            if self.direct.available:
                self.clear_edge()
            self.update(self.view)
            self.win.unfullscreen()

    def toggle_full(self):
        if self.full:
            self.leave_full()
        else:
            self.set_full(True)

    def leave_full(self):
        if self.site_full:
            self.view.evaluate_javascript("document.exitFullscreen?.()", -1, WORLD, None, None)
        self.set_full(False)

    def site_enter(self, *_):
        self.site_full = True
        self.set_full(True)
        return True

    def site_leave(self, *_):
        self.site_full = False
        self.set_full(False)
        return True

    def mouse(self, _, event):
        if event.button not in (8, 9):
            return False
        (self.view.go_back if event.button == 8 else self.view.go_forward)()
        return True

    def key(self, _, event):
        key = Gdk.keyval_name(event.keyval) or ""
        # Some X input drivers do not set is_modifier for a standalone Shift.
        if (self.full and self.direct.available and key not in MODIFIERS and
                not getattr(event, "is_modifier", False)):
            self.direct.interrupt()
        ctrl, alt = event.state & Gdk.ModifierType.CONTROL_MASK, event.state & Gdk.ModifierType.MOD1_MASK
        if key in ("XF86HomePage", "HomePage"):
            self.quit()
        elif key in ("XF86Back", "Back"):
            if self.full:
                self.leave_full()
            elif self.view.can_go_back():
                self.view.go_back()
            elif allowed(self.view.get_uri()):
                self.home()
            else:
                self.quit()
        elif key in ("XF86AudioPlay", "AudioPlay", "XF86AudioPause", "AudioPause"):
            self.video("v.paused?v.play():v.pause();", True)
        elif key == "Escape":
            if self.full:
                self.leave_full()
            elif self.entry.is_focus():
                self.view.grab_focus()
                self.update(self.view)
            else:
                return False
        elif key == "F12" or (ctrl and key.lower() in ("w", "q")):
            self.quit()
        elif key == "F11":
            self.toggle_full()
        elif key == "F8":
            self.stats()
        elif key == "F7" and self.codec_policy.enabled and self.codec_policy.origin:
            self.toggle_codec()
        elif key == "F9" and self.direct.available:
            self.toggle_direct()
        elif key == "F5" or (ctrl and key.lower() == "r"):
            self.reload()
        elif alt and key in ("Left", "Right", "Home"):
            {"Left": self.view.go_back, "Right": self.view.go_forward, "Home": self.home}[key]()
        elif ctrl and key.lower() in ("l", "d", "b", "h"):
            if self.full:
                self.leave_full()
            if key.lower() == "l":
                if self.popup and self.popup.get_visible():
                    self.popup.popdown()
                self.entry.grab_focus()
                self.focus_entry()
            elif key.lower() == "d":
                self.bookmark()
            else:
                self.listing(key.lower() == "b")
        elif ctrl and key in ("plus", "equal", "minus", "0"):
            z = self.view.get_zoom_level() + (-.1 if key == "minus" else .1)
            self.view.set_zoom_level(self.zoom if key == "0" else min(2, max(.6, z)))
        else:
            return False
        return True

    def quit(self, *_):
        if not self.closing:
            self.closing = True
            self.direct.sync(False)
            self.view.stop_loading()
            Gtk.main_quit()
        return False


def main():
    os.umask(0o077)
    if sys.argv[1:] == ["--wait-wm"] and sys.stdin.buffer.read(1) != b"1":
        raise SystemExit(1)
    engine = VideoEngine()
    try:
        if os.environ.get("SLINT_BROWSER_VOP") == "1" and not engine.direct_available:
            raise SystemExit(1)
        db = Library(Path(os.environ["XDG_DATA_HOME"]) / "slint-browser" / "library.sqlite3")
        try:
            browser = Browser(engine, db)
            if engine.direct_available:
                (Path(os.environ["XDG_RUNTIME_DIR"]) / "mapped").touch(mode=0o600, exist_ok=False)
            Gtk.main()
            browser.win.destroy()
        finally:
            db.close()
    finally:
        engine.close()


if __name__ == "__main__":
    main()
