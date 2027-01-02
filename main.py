#!/usr/bin/env python3
import json
import os
import sys


def ime_process(parent_pid):
    # Run in a fresh interpreter *before* importing Slint, with only stdin
    # and stdout connected to the UI process. Large JSON loads hold the GIL.
    if sys.platform.startswith("linux"):
        import ctypes
        import signal
        # PR_SET_PDEATHSIG covers a launcher handoff even during dictionary
        # loading. Check the parent again to close the startup race.
        ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0)
        if os.getppid() != parent_pid:
            return
    import pinyin_ime
    pinyin_ime.get_candidates("ni", limit=6)
    for line in sys.stdin:
        try:
            words = pinyin_ime.get_candidates(json.loads(line), limit=6)
        except Exception:
            words = []
        print(json.dumps(words), flush=True)


if __name__ == "__main__" and sys.argv[1:2] == ["--ime-worker"]:
    ime_process(int(sys.argv[2]))
    raise SystemExit


import concurrent.futures
from http.server import BaseHTTPRequestHandler, HTTPServer
import ipaddress
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
if __name__ == "__main__" and os.environ.pop("SLINT_TV_POINTER", None) == "1":
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tv-pointer"))
    print("TV LinuxFB: bounded mouse motion, partial presentation", flush=True)
import slint
from bili_source import fetch_bili_popular, fetch_bili_search, fetch_bili_play_url
from net_profile import wg_interface

STATE_FILE = "/opt/slint_os/state.json"
FAVS_FILE = "/opt/slint_os/bili_favs.json"
LINKPAD_FILE = "/opt/slint_os/linkpad_last.json"
RELOAD_FILE = "/run/slint-os/slint_reload_tab.json"
SLEEP_FILE = "/run/slint-os/slint_sleep.json"
COVER_DIR = "/run/slint-os/bili_covers"
THEME_NAMES = ["cupertino", "material", "fluent", "cosmic"]

def _initial_style():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            st = json.load(f)
        idx = int(st.get("theme_idx", 0))
        light = bool(st.get("light_mode", False))
        name = THEME_NAMES[idx] if 0 <= idx < len(THEME_NAMES) else "cupertino"
        return f"{name}-{'light' if light else 'dark'}"
    except Exception:
        return "cupertino-dark"

slint_mod = slint.load_file(os.path.join(os.path.dirname(__file__), "app.slint"), style=_initial_style())
PLAY_FILE = "/run/slint-os/slint_play_video.json"
WEB_FILE = "/run/slint-os/slint_open_web.json"
RETURN_FILE = "/run/slint-os/video-return.json"
os.makedirs(COVER_DIR, exist_ok=True)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

UI_QUEUE = queue.Queue()
UI_POLL_MS = 16
UI_BUDGET_S = 0.003
_cover_pool = concurrent.futures.ThreadPoolExecutor(max_workers=6, thread_name_prefix="cover")
_prev_cpu = None
_prev_net = None
_prev_net_ts = None

def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"volume": 80, "muted": False}

def atomic_write(path, data):
    # A launcher handoff can terminate the process while a worker is writing.
    # Keep valid settings and cached JPEGs visible until the replacement is ready.
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

def save_state(st):
    try:
        atomic_write(STATE_FILE, json.dumps(st).encode())
        return True
    except Exception:
        return False

def load_favs():
    try:
        with open(FAVS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []

def save_favs(favs):
    try:
        atomic_write(FAVS_FILE, json.dumps(favs, ensure_ascii=False).encode("utf-8"))
        return True
    except Exception:
        return False

def get_wg_ip():
    try:
        return str(wg_interface().ip)
    except (ImportError, OSError, ValueError):
        return "未连接"

PUSH_HTML = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SlintMac OS</title><body style="margin:10%;font:20px system-ui;background:#171e34;color:white">
<h2>SlintMac OS</h2><p>远程控制已暂停。手机输入仍可使用。</p></body></html>"""


def valid_phone_input(data):
    """Only the two message shapes produced by the local keyboard bridge."""
    if not isinstance(data, dict):
        return False
    if data.get("action") == "key":
        return (data.keys() == {"action", "key"} and isinstance(data["key"], str)
                and 0 < len(data["key"]) <= 32)
    text = data.get("text")
    if (data.get("action") != "type" or data.keys() - {"action", "text", "enter", "field"}
            or not isinstance(text, str) or not text or "\0" in text
            or not isinstance(data.get("enter", False), bool)):
        return False
    text.encode("utf-8")  # JSON may contain an unpaired surrogate, invalid in the UI.
    return ("field" not in data or (data["field"] in ("bind", "add", "song")
            and not data.get("enter") and len(text) <= 4096))


class InputHandler(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, ctype, body):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/status":
            self._send(200, "application/json", json.dumps({"ok": True, "remote_enabled": False, "phone_input": True}))
        else:
            self._send(200, "text/html; charset=utf-8", PUSH_HTML)

    def do_POST(self):
        if self.path == "/phone_input":
            # The browser uses port 8891. This endpoint is only for its local bridge.
            if ("Origin" in self.headers or "Sec-Fetch-Site" in self.headers
                    or self.headers.get_all("Host") != ["127.0.0.1:8890"]):
                self._send(403, "application/json", '{"ok":false,"private":true}')
                return
            if (len(self.headers.get_all("Content-Type", [])) != 1
                    or self.headers.get_content_type() != "application/json"):
                self._send(415, "application/json", '{"ok":false,"private":true}')
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 32768:
                    raise ValueError
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                if not valid_phone_input(data):
                    raise ValueError
                # Only the HTTP worker waits. Do not clear a phone draft on enqueue.
                reply = concurrent.futures.Future()
                UI_QUEUE.put(("phone_input", data, reply))
                try:
                    result = reply.result(timeout=1.5)
                except concurrent.futures.TimeoutError:
                    reply.cancel()
                    result = {"ok":False,"private":True,"error":"桌面未响应，请检查盒子后重试"}
                self._send(200, "application/json", json.dumps({"mode":"slint",**result}))
            except (ValueError,TypeError,RecursionError):
                self._send(400, "application/json", json.dumps({"ok":False,"private":True,"error":"输入无效或过长"}))
            return
        if self.path != "/open":
            self._send(404, "application/json", '{"ok":false,"error":"not found"}')
            return
        # No pairing URL is read, cached, logged or dispatched while disabled.
        self.close_connection = True
        self._send(403, "application/json", json.dumps({"ok": False, "error": "远程控制已暂停"}))


def start_push_server():
    try:
        HTTPServer.allow_reuse_address = True
        srv = HTTPServer(("127.0.0.1", 8890), InputHandler)
        srv.serve_forever()
    except Exception:
        pass

def read_cpu():
    global _prev_cpu
    with open("/proc/stat") as f:
        parts = f.readline().split()
    nums = [int(x) for x in parts[1:8]]
    idle = nums[3] + nums[4]
    total = sum(nums)
    if _prev_cpu is None:
        _prev_cpu = (idle, total)
        return 0.0
    di = idle - _prev_cpu[0]
    dt = total - _prev_cpu[1]
    _prev_cpu = (idle, total)
    return round(max(0.0, min(100.0, (1.0 - di / dt) * 100.0)), 1) if dt > 0 else 0.0

def read_mem():
    info = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            info[k.strip()] = int(v.strip().split()[0])
    total = info.get("MemTotal", 1)
    avail = info.get("MemAvailable", 0)
    used = max(0, total - avail)
    return round(used / 1024), round(total / 1024), round(avail / 1024), used / total

def read_self_ram_mb():
    try:
        with open("/proc/self/status") as f:
            for ln in f:
                if ln.startswith("VmRSS:"):
                    return round(int(ln.split()[1]) / 1024, 1)
    except Exception:
        pass
    return 0.0

def read_temp():
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return round(int(f.read().strip()) / 1000.0, 1)
    except Exception:
        return 0.0

def read_freq():
    try:
        with open("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq") as f:
            return int(int(f.read().strip()) / 1000)
    except Exception:
        return 0

def read_net():
    global _prev_net, _prev_net_ts
    rx = tx = 0
    with open("/proc/net/dev") as f:
        for ln in f.readlines()[2:]:
            if ":" not in ln:
                continue
            name, data = ln.split(":", 1)
            name = name.strip()
            if name == "lo":
                continue
            cols = data.split()
            r, t = int(cols[0]), int(cols[8])
            if name.startswith("wl") or r > rx:
                rx, tx = r, t
    now = time.time()
    rx_kb = tx_kb = 0.0
    if _prev_net is not None and _prev_net_ts is not None:
        dt = max(0.2, now - _prev_net_ts)
        rx_kb = max(0.0, (rx - _prev_net[0]) / 1024.0 / dt)
        tx_kb = max(0.0, (tx - _prev_net[1]) / 1024.0 / dt)
    _prev_net = (rx, tx)
    _prev_net_ts = now
    return rx_kb, tx_kb

def fmt_speed(kb):
    return f"{kb/1024:.2f} MB/s" if kb >= 1024 else f"{kb:.1f} KB/s"

def get_ip():
    try:
        out = subprocess.check_output(["ip","-4","-o","addr","show","scope","global","up"],
                                      text=True,timeout=1)
        lans = {}
        for line in out.splitlines():
            cols = line.split()
            if len(cols)>=4 and cols[2]=="inet" and cols[1].startswith(("wl","eth","en","usb")):
                lans[cols[1]] = cols[3].split("/",1)[0]
        return lans.get("wlan0") or next(iter(lans.values()),"--")
    except Exception:
        return "--"

def get_current_wifi():
    try:
        out = subprocess.check_output(["nmcli", "-t", "-f", "ACTIVE,SSID", "dev", "wifi", "list", "--rescan", "no"], text=True, timeout=3)
        for ln in out.splitlines():
            if ln.startswith("yes:"):
                return ln.split(":", 1)[1]
    except Exception:
        pass
    return "未连接"

def get_uptime():
    try:
        with open("/proc/uptime") as f:
            sec = int(float(f.read().split()[0]))
        h, r = divmod(sec, 3600)
        m, s = divmod(r, 60)
        return f"{h}h {m:02d}m {s:02d}s"
    except Exception:
        return "--"

def download_cover(bvid, pic_url):
    if not pic_url or not re.fullmatch(r"[a-zA-Z0-9_-]+", bvid):
        return ""
    if pic_url.startswith("//"):
        pic_url = "https:" + pic_url
    path = os.path.join(COVER_DIR, f"{bvid}.jpg")
    if os.path.exists(path) and os.path.getsize(path) > 1000:
        return path
    try:
        thumb = pic_url + "@320w_200h_1c.jpg"
        req = urllib.request.Request(thumb, headers={"User-Agent": UA, "Referer": "https://www.bilibili.com"})
        data = urllib.request.urlopen(req, timeout=6).read()
        atomic_write(path, data)
        return path
    except Exception:
        return ""

# ---- Pure top-level worker functions (zero reference to Slint ComponentInstance!) ----

def _stop_ime(proc):
    if proc is None:
        return
    try:
        proc.stdin.close()  # Clean EOF when the dictionary has been idle.
    except OSError:
        pass
    try:
        proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    proc.stdout.close()


def worker_ime(jobs):
    # One serial pipe keeps subprocess I/O and process management off the UI
    # thread. Reclaim the dictionary after two minutes without composition.
    proc = None
    while True:
        try:
            token, buf = jobs.get(timeout=120 if proc else None)
        except queue.Empty:
            _stop_ime(proc)
            proc = None
            continue
        if token is not None and token.is_set():
            continue
        try:
            if proc is None or proc.poll() is not None:
                _stop_ime(proc)
                proc = subprocess.Popen(
                    [sys.executable, "-u", os.path.abspath(__file__), "--ime-worker", str(os.getpid())],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, encoding="utf-8", close_fds=True,
                )
            if token is None:
                continue  # Prewarm only.
            proc.stdin.write(json.dumps(buf) + "\n")
            proc.stdin.flush()
            if sys.platform.startswith("linux"):
                import select
                if not select.select([proc.stdout], [], [], 10)[0]:
                    raise TimeoutError
            words = json.loads(proc.stdout.readline())
        except (OSError, ValueError):
            _stop_ime(proc)
            proc = None
            words = []
        if token is not None and not token.is_set():
            UI_QUEUE.put(("ime", token, buf, words))


def worker_cover(cancelled, bvid, pic):
    if not cancelled.is_set():
        path = download_cover(bvid, pic)
        if path and not cancelled.is_set():
            UI_QUEUE.put(("cover", cancelled, bvid, path))

def _has_more_bili(items):
    return bool(items) and items[-1].get("has_more", len(items) == 6)


def worker_load_bili(cancelled, keyword, page, recent=None, cached=None):
    try:
        if recent is not None:
            import bili_account
            items = cached or bili_account.recommend(page, exclude=recent)
            if not items:
                raise ValueError("no recommendations")
            status = "账号推荐 · 轻点推荐换一批"
        elif keyword:
            items = fetch_bili_search(keyword, page)
            status = f"「{keyword}」的搜索结果" if items else f"没有找到「{keyword}」相关的视频"
        else:
            items = fetch_bili_popular(page)
            status = "综合热门 · 点击封面播放" if items else "暂时没有更多热门视频"
    except Exception:
        if not cancelled.is_set():
            UI_QUEUE.put(("bili_error", cancelled))
        return
    if cancelled.is_set():
        return
    # Titles are usable as soon as the API returns. A slow image never holds up
    # its neighbours. Both the worker and UI reject results from previous pages.
    UI_QUEUE.put(("bili", cancelled, status, page, items))
    for it in items:
        if it.get("pic"):
            _cover_pool.submit(worker_cover, cancelled, it["bvid"], it["pic"])

def worker_dy_audio(token):
    import bt_audio
    UI_QUEUE.put(("dy_audio", token, bt_audio.playback_device(recover=True) != "null"))


def worker_play_bili(token, bvid, cid, title):
    try:
        url = fetch_bili_play_url(bvid, cid)
        error = "" if url else "此视频暂时无法播放"
    except Exception:
        url, error = None, "播放请求失败，请检查网络"
    if url:
        import bt_audio
        if bt_audio.playback_device(recover=True) == "null":
            url, error = None, "耳机未就绪，请在「音量与蓝牙」重连或切回外放"
    UI_QUEUE.put(("play", token, url, title, error))

def worker_network():
    while True:
        UI_QUEUE.put(("network", get_ip(), get_wg_ip(), get_current_wifi()))
        time.sleep(15)

def worker_metrics():
    while True:
        try:
            cpu = read_cpu()
            used, total, avail, mpct = read_mem()
            temp = read_temp()
            rx_kb, tx_kb = read_net()
            du = shutil.disk_usage("/")
            UI_QUEUE.put(("metrics", {
                "cpu_text": f"{cpu:.1f}%", "cpu_pct": cpu / 100.0,
                "cpu_sub": f"{read_freq()} MHz · 四核处理器",
                "mem_text": f"{used} MB", "mem_pct": mpct,
                "mem_sub": f"总计 {total} MB · 可用 {avail} MB",
                "temp_text": f"{temp:.1f} °C",
                "temp_pct": min(1.0, max(0.0, (temp - 25.0) / 60.0)),
                "temp_sub": "凉爽运行" if temp < 55 else ("正常温度" if temp < 72 else "负载偏高"),
                "net_text": f"↓ {fmt_speed(rx_kb)}", "net_pct": min(1.0, rx_kb / 5120.0),
                "net_sub": f"↑ {fmt_speed(tx_kb)} · Wi-Fi",
                "app_ram_text": f"{read_self_ram_mb()} MB", "uptime_text": get_uptime(),
                "disk_text": f"已用 {du.used/(1024**3):.1f} GB / 总计 {du.total/(1024**3):.1f} GB (剩余 {du.free/(1024**3):.1f} GB)",
            }))
        except (OSError, ValueError, IndexError):
            pass  # A transient /proc read failure shouldn't stop later samples.
        time.sleep(2)

def worker_diagnostic(act):
    link_status = None
    try:
        if act == "drop_cache":
            os.sync()
            with open("/proc/sys/vm/drop_caches", "w") as f:
                f.write("3\n")
            message = "已释放系统内存缓存"
        elif act == "scan_lan":
            message = f"局域网 IP: {get_ip()} · 虚拟局域网 WG: {get_wg_ip()} · Wi-Fi: {get_current_wifi()}"
        else:
            args = ["ping", "-c", "1", "-W", "2"]
            target = "223.5.5.5"
            if act == "ping_wg_pc":
                try:
                    address = ipaddress.IPv4Address(os.environ.get("SLINT_WG_PC", "").strip())
                    if address.is_unspecified or address.is_loopback or address.is_multicast or address.is_reserved:
                        raise ValueError
                except ValueError:
                    message = "请将 SLINT_WG_PC 设为电脑的 WireGuard IPv4 地址"
                    UI_QUEUE.put(("diagnostic", act, message, message))
                    return
                target = str(address)
                args.extend(["-I", "wg0"])
            out = subprocess.check_output([*args, target], text=True, timeout=4)
            delay = next((ln.split("time=")[-1] for ln in out.splitlines() if "time=" in ln), "可达")
            if act == "ping_wg_pc":
                link_status = f"电脑 ({target}) 虚拟局域网连通正常 ({delay})"
                message = f"WireGuard → PC {target} 延迟 {delay}"
            else:
                message = f"外网连通正常: {delay}"
    except Exception as e:
        if act == "ping_wg_pc":
            link_status = f"无法连接 {target}（请确认两端 WireGuard 已开启）"
            message = f"WireGuard 检测失败：{target} 不可达"
        else:
            message = f"操作失败: {e}"
    UI_QUEUE.put(("diagnostic", act, message, link_status))

def worker_scan_wifi():
    try:
        subprocess.run(["nmcli", "dev", "wifi", "rescan"], timeout=5, stderr=subprocess.DEVNULL)
    except Exception:
        pass
    try:
        out = subprocess.check_output(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL", "dev", "wifi", "list"], text=True, timeout=6)
        seen = set()
        res = []
        cur = ""
        for ln in out.splitlines():
            parts = ln.split(":")
            if len(parts) < 3:
                continue
            in_use = parts[0].strip() == "*"
            ssid = parts[1].strip()
            sig = parts[2].strip()
            if not ssid or ssid in seen:
                continue
            seen.add(ssid)
            if in_use:
                cur = ssid
            res.append({"ssid": ssid, "signal": sig, "connected": in_use})
            if len(res) >= 24:
                break
        UI_QUEUE.put(("wifi", f"发现 {len(res)} 个 Wi-Fi · 点击任意网络输入密码连接", res, cur or get_current_wifi(), get_ip()))
    except Exception as e:
        UI_QUEUE.put(("wifi", f"Wi-Fi 扫描失败: {e}", None, "", ""))

def worker_connect_wifi(ssid, password):
    try:
        cmd = ["nmcli", "dev", "wifi", "connect", ssid]
        if password:
            cmd += ["password", password]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=18)
        if r.returncode == 0:
            UI_QUEUE.put(("wifi", f"已成功连接 {ssid} !", None, ssid, get_ip()))
        else:
            msg = (r.stderr or r.stdout).strip().splitlines()[-1] if (r.stderr or r.stdout) else "密码错误或超时"
            UI_QUEUE.put(("wifi", f"连接失败: {msg[:40]}", None, "", ""))
    except Exception:
        # TimeoutExpired can include the full nmcli command and password.
        UI_QUEUE.put(("wifi", "连接异常，请检查网络后重试", None, "", ""))

def worker_apply_volume(eff):
    for cmd in (
        ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{eff}%"],
        ["amixer", "sset", "Master", f"{eff}%"],
        ["amixer", "sset", "PCM", f"{eff}%"],
    ):
        try:
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1)
        except Exception:
            pass
    UI_QUEUE.put(("volume_applied",))

# On a single radio let StopDiscovery finish before pairing. A new request
# invalidates pending scan results without ever blocking the UI thread.
_BT_LOCK = threading.Lock()


def worker_bt(token, action, argument):
    import bt_audio
    if action == "test":
        try:
            status = bt_audio.test_output(argument)
        except (OSError, subprocess.TimeoutExpired, ValueError):
            status = "测试音未能发送，请检查声音输出"
        UI_QUEUE.put(("bt", token, None, status, True))
        return
    if action == "speaker":
        # This action only changes the local preference. Do not wait on
        # StopDiscovery or require a working BlueZ session to select HDMI.
        try:
            view = bt_audio.speaker_view(argument)
            status = "已切换到 HDMI 扬声器"
        except OSError:
            view, status = None, "未能保存扬声器设置，请重试"
        UI_QUEUE.put(("bt", token, view, status, True))
        return
    with _BT_LOCK:
        if token.is_set() and action != "scan":
            return
        view = status = None
        try:
            with bt_audio.Bluetooth() as bt:
                try:
                    if action == "scan":
                        def publish(state):
                            UI_QUEUE.put(("bt", token, state.view(), "正在搜索 · 可直接连接", False))
                        status = bt.scan(token, publish)
                    elif action == "power":
                        bt.power(argument)
                        status = "蓝牙已开启" if argument else "蓝牙已关闭"
                    elif action == "connect":
                        status = bt.connect(argument)
                finally:
                    view = bt.state().view()
        except Exception as exc:
            print("Bluetooth", action, type(exc).__name__, flush=True)
            if view is None:
                # Recover the local selection without claiming a headset is ready.
                view = bt_audio.State("", False, (), bt_audio.preference()).view()
            status = {"scan": "搜索未完成，请重试", "connect": "连接失败，请检查设备状态",
                      "power": "蓝牙开关操作失败"}.get(action, "蓝牙服务暂时不可用")
        UI_QUEUE.put(("bt", token, view, status, True))


class App(slint_mod.SlintOS):
    def __init__(self, start_tab=-1, start_subtab=0):
        super().__init__()
        st = load_state()
        self._state = st
        self.motion = bool(st.get("dock_motion", True))
        self._save_at = None
        self._next_volume = None
        self._volume_busy = False
        self._volume_due = 0
        self._diagnostics = set()
        self._wifi_busy = False
        self._bt_token = None
        self._bt_view = None
        self._bt_visible = False
        self._bt_due = 0
        self._metrics = {}
        self._history = {name: [] for name in ("cpu","mem","temp","net")}
        self._ime_jobs = None
        self._ime_visible = False
        self._ime_current = None
        self._pending_words = {}
        self._pending_submit = {}
        self.volume = int(st.get("volume", 80))
        self.muted = bool(st.get("muted", False))
        self.brightness = max(20, min(100, int(st.get("brightness", 100))))
        self.theme_idx = int(st.get("theme_idx", 0))
        self.light_mode = bool(st.get("light_mode", False))
        self.settings_subtab = int(start_subtab)
        self.sys_info = "Armbian 26.05 Noble · RK3528 4xA53 · Direct KMS"
        self.ip_text = "…"
        self.wg_ip_text = "未连接"
        self.wifi_current = "…"
        self.active_tab = start_tab
        self._current_bili_raw = []
        self._bili_requested = False
        self._feed = threading.Event()
        self._feed_key = None
        self._bili_keyword = ""
        self._recommendations = {}
        self._login = None
        if hasattr(self, "bili_login_open"):
            from bili_login import Login
            self._login = Login(UI_QUEUE, slint.Image)
        self._bili_retry = None
        self.bili_loading = False
        self.bili_playing = ""
        self.bili_has_next = False
        self.bili_retry_ready = False
        self._play_token = None
        self._cover_images = {}
        self._pending_covers = {}
        self._favs = load_favs()
        self.bili_fav_count = len(self._favs)

        for worker in (start_push_server, worker_network, worker_metrics):
            threading.Thread(target=worker, daemon=True).start()

        self._dy = self._dy_play = None
        if hasattr(self, "dy_list"):
            from douyin_app import Douyin
            self._dy = Douyin(UI_QUEUE, slint, slint_mod, atomic_write)
        self._hall = None
        if start_tab in (1, 5, 8):
            self._restore_feed()
        self._motion = self._windows = self._music = None
        self._next_gesture_housekeeping = 0.
        self._last_poll_class = 0
        self._music_favorite_path = "/var/lib/slint-music/sources/favorite-songs.json"
        if hasattr(self,"panes"):
            from window_controller import Controller
            self._windows = Controller(self, slint, slint_mod, start_tab)
            from window_motion import Motion
            self._motion = Motion(self._windows)
        self._start_bt("refresh")
        self._link = None
        self._desk = None
        if hasattr(self, "wall_style"):
            from desktop import Desktop
            self._desk = Desktop(self, slint, atomic_write)
        self.refresh_clock()
        self._timer = slint.Timer()
        self._timer.start(slint.TimerMode.Repeated, timedelta(seconds=1), self.refresh_clock)

        self._poll_timer = slint.Timer()
        self._poll_timer.start(slint.TimerMode.Repeated, timedelta(milliseconds=UI_POLL_MS), self.drain_queue)

    @slint.callback
    def music_text(self, text: str):
        if self._music and self.music_open and self.song_typing:
            self._music.search(self.song_query + text, True)

    def _music_window(self, focused, exists):
        if focused and self._music is None:
            from music_panel import Panel
            self._music = Panel(self,slint)
            self._music.action("show",0)
        elif self._music is not None:
            if not exists:
                self._music.shutdown()
                self._music = None
            elif focused != self.music_open:
                self._music.focus(focused)
            elif focused and self._windows and not self._windows.is_wide(3):
                self._music.compact()

    @slint.callback
    def music_action(self, name: str, n: int):
        if name == "show":
            self.wm("go",3)
        elif self._music and self.music_open:
            if name in ("hide", "stop"):
                self.wm("min" if name == "hide" else "close",3)
            else:
                self._music.action(name,n)

    @slint.callback
    def wm(self, command: str, argument: int):
        resolved = self._motion.command(command,argument)
        if command == "dock":
            command = resolved
        # Start only on a committed selection, never on Dock press/hover.
        # A deferred go already has a destination while the old tab is visible.
        if command == "go" and self._motion.pending == ("go", argument):
            self._open_content((argument,), argument)
        elif command == "keyboard" and self.finder_keys:
            self._warm_ime()
        elif not self._motion.pending and command in ("go", "pair", "partner", "result", "cycle", "space"):
            self._open_content(self._windows.visible, self.active_tab)

    def _open_content(self, visible, tab):
        if 1 in visible:
            self._begin_bili()
        if 8 in visible and self._dy:
            self._dy.begin(self)
        if tab == 1 and self.bili_search_open:
            self._warm_ime()

    def _begin_bili(self):
        # enter() establishes the local account before choosing the feed.
        if self._login:
            self._login.enter(self)
        if not self._bili_requested and not self.bili_search_open and not getattr(self, "bili_login_open", False):
            self._load_feed("", 1, bool(getattr(self, "bili_account", "")))

    def _warm_ime(self):
        if self.ime_zh and not self._ime_visible:
            self._start_ime()
            self._ime_jobs.put((None, ""))
            self._ime_visible = True

    @slint.callback
    def wm_move(self, tab: int, space: int):
        self._windows.move(tab,space)

    @slint.callback
    def wm_box(self, tab: int, x: float, y: float, w: float, h: float, snap: int):
        self._motion.commit(tab,x,y,w,h,snap)

    @slint.callback
    def wm_lens(self, x: int, light: bool):
        return self._motion.lens(x,light)

    @slint.callback
    def wm_prime(self):
        self._motion.prime()

    @slint.callback
    def wm_track(self, tab:int, x:float, y:float, w:float, h:float):
        return self._motion.track(tab,x,y,w,h)

    @slint.callback
    def wm_search(self, text: str):
        if self._windows:
            self._windows.results(text)

    @slint.callback
    def compact_action(self, tab: int, name: str, value: str):
        self._windows.compact(tab,name,value)

    def _film_hall(self):
        if self._hall is None:
            from cinema_app import Hall
            self._hall = Hall(UI_QUEUE, slint, slint_mod)
        return self._hall

    @slint.callback
    def film_action(self, action: str, index: int):
        if not self.film_open and action != "enter":
            return
        if self.film_typing:
            if action == "submit":
                if self.pinyin_buf:
                    self._type_key("film_query", "space")
                if self._defer_submit("film_query", self.film_query):
                    return
                query = self.film_query.strip()[:80]
                if not query:
                    return
                self.film_typing = False
                self._hall.start(self, (self.film_genre or "tv", query, 1))
            elif action == "back":
                self._delete_text("film_query", clear=True)
                self.film_typing = False
            elif action in ("clear", "space", "erase"):
                self._type_key("film_query", "back" if action == "erase" else action)
            return
        if action == "enter":
            self._clear_ime()
            self.popover = 0
        self._film_hall().action(self, action, index)

    @slint.callback
    def film_text(self, text: str):
        if (not self.film_open or not self.film_typing or len(text) != 1
                or not text.isprintable() or len(self.film_query) + len(self.pinyin_buf) >= 80):
            return
        if self.pinyin_buf and text in "123456":
            word = getattr(self, f"cand{int(text) - 1}")
            if word:
                self.ime_pick("film", word)
            elif text == "1" and self._ime_current is not None:
                self._type_key("film_query", "space")
        elif text.isascii() and text.isalpha() and self.ime_zh:
            self._type_key("film_query", "char:" + text)
        else:
            if self.pinyin_buf:
                self._type_key("film_query", "space")
            self.film_query += text

    def _restore_feed(self):
        try:
            with open(RETURN_FILE, encoding="utf-8") as f:
                data = json.load(f)
            os.unlink(RETURN_FILE)
            if data["source"] == "cinema" and self.active_tab == 5:
                self._film_hall().restore(self, data)
            elif data["source"] == "douyin" and self.active_tab == 8 and self._dy:
                self._dy.restore(self, data)
            elif data["source"] == "bili" and self.active_tab == 1:
                if data["mode"] == "favs":
                    self._show_favs_page(data["page"])
                else:
                    self._bili_requested = True
                    self.bili_page = data["page"]
                    self._bili_keyword = self.bili_query = data.get("keyword", "")
                    self.bili_mode = 3 if data["mode"] == "recommend" else (2 if self._bili_keyword else 0)
                    if self.bili_mode == 3:
                        self._recommendations = {int(k):v for k,v in data.get("history", {}).items()}
                        self._recommendations[data["page"]] = data["items"]
                    self.bili_has_next = self.bili_mode == 3 or _has_more_bili(data["items"])
                    self._render_bili_slots(data["items"])
                    for item in data["items"]:
                        if item.get("pic") and not os.path.isfile(item.get("cover_path") or ""):
                            _cover_pool.submit(worker_cover, self._feed, item["bvid"], item["pic"])
                quality = data.get("quality")
                self.bili_status = data.get("error") or (
                    f"上条片源 {quality} · 硬解" if quality else "上滑翻页 · 点击封面继续刷视频")
        except FileNotFoundError:
            pass
        except Exception as exc:
            print("Restore feed:", type(exc).__name__, flush=True)

    @slint.callback
    def dy_action(self, action: str, value: str):
        if self._dy:
            self._dy_play = None
            self._dy.action(self, action, value)

    @slint.callback
    def bili_account_action(self, action: str):
        if self._login and self.active_tab == 1:
            self._login.action(self, action)

    def _forget_account(self):
        self._recommendations.clear()
        self._cover_images.clear()
        self._render_bili_slots([])
        self._load_feed("", 1)

    def _set_slot(self, idx):
        it = self._current_bili_raw[idx] if idx < len(self._current_bili_raw) else {}
        bvid = it.get("bvid", "")
        image = self._cover_images.get(bvid)
        setattr(self, f"b{idx}", slint_mod.BiliItem(
            title=it.get("title", ""), author=it.get("author", ""),
            meta=it.get("meta", ""), bvid=bvid, cid=it.get("cid", ""),
            cover=image if image is not None else slint.Image(),
            has_cover=image is not None, fav=bvid in self._fav_ids,
        ))

    def _render_bili_slots(self, items):
        self._current_bili_raw = items[:6]
        self._fav_ids = {f["bvid"] for f in self._favs}
        visible = {it["bvid"] for it in self._current_bili_raw}
        self._cover_images = {k: v for k, v in self._cover_images.items() if k in visible}
        self._pending_covers = {
            idx: it["cover_path"] for idx, it in enumerate(self._current_bili_raw)
            if it.get("cover_path") and it["bvid"] not in self._cover_images
        }
        for idx in range(6):
            self._set_slot(idx)

    def _decode_one_cover(self):
        idx = next(iter(self._pending_covers))
        path = self._pending_covers.pop(idx)
        try:
            image = slint.Image.load_from_path(path)
        except Exception:
            return
        self._cover_images[self._current_bili_raw[idx]["bvid"]] = image
        self._set_slot(idx)

    @slint.callback
    def desktop_action(self, action: str):
        if action in ("link-start", "link-stop", "link-refresh"):
            if self._link is None:
                from linkpad_bridge import Bridge
                self._link = Bridge()
            self._link.action(self, action)
            return
        self._desk.action(self, action)

    def drain_queue(self):
        if getattr(self, "active_tab", -1) == 9 and getattr(self,"_link",None) is None:
            from linkpad_bridge import Bridge
            self._link = Bridge()
        link = getattr(self, "_link", None)
        if link and (self.active_tab == 9 or link.visible or link.child or link.probe):
            link.poll(self)
        now = time.monotonic()
        if getattr(self,"_music",None):
            self._music.poll(now)
        if self._motion:
            self._motion.tick()
            # Effects and audio get serviced every tick. During a touch sweep
            # the video plane is independent, so we can batch idle housekeeping
            # without delaying a pending event, an effect handoff or release.
            mode = getattr(self,"poll_class",0)
            if (mode and not self._motion.pending and not self._motion.after
                    and not self._bt_visible and self._next_volume is None
                    and not self._play_token and not self._dy_play and not self._pending_covers
                    and not (self._hall and self._hall.pending)
                    and (mode==2 or not self._windows.visible.intersection((1,4,6,8)))
                    and UI_QUEUE.empty()):
                if mode == self._last_poll_class and now < self._next_gesture_housekeeping:
                    return
                self._last_poll_class = mode
                self._next_gesture_housekeeping = now + (.28 if mode==2 else .08)
            else:
                self._last_poll_class = 0
            ready = self._motion.channel() is not None
            if self.fx_ready != ready:
                self.fx_ready = ready
        if self._desk:
            self._desk.poll(self)
        # Never pass a bound method or Slint value to a worker. Keep bursts of
        # input responsive and decode at most one thumbnail per UI timer tick.
        now = time.monotonic()
        deadline = now + UI_BUDGET_S
        if self._save_at is not None and now >= self._save_at:
            self._flush_state()
        if self._next_volume is not None and not self._volume_busy and now >= self._volume_due:
            self._volume_busy = True
            self._volume_due = now + 0.08
            threading.Thread(target=worker_apply_volume, args=(self._next_volume,), daemon=True).start()
            self._next_volume = None

        tab = self.active_tab
        wm = getattr(self,"_windows",None)
        visible = wm.visible if wm else (tab,)
        overlay = wm and (self.mission_open or self.finder_open or self.popover or self.quick_open
                          or (getattr(self,"music_open",False) and self.song_scene))
        overlay = overlay or getattr(self, "film_open", False)
        pending = self._motion.pending if self._motion else None
        focus = pending[1] if pending and pending[0] == "go" else tab
        if 1 in visible:
            self._begin_bili()
        elif self._login and self.bili_login_open:
            self._login.action(self, "close")
        if self._dy:
            self._dy.poll(self, 8 in visible or focus == 8, decode=False)
        if tab != 8 or focus != 8 or overlay:
            self._dy_play = None
        bt_visible = (tab == 4 and self.settings_subtab == 1) or getattr(self, "quick_open", False)
        if bt_visible and self._bt_token is None and (not self._bt_visible or now >= self._bt_due):
            self._start_bt("refresh")
        if self._bt_visible and not bt_visible and self.bt_scanning:
            self._bt_token.set()
        self._bt_visible = bt_visible
        in_feed = 1 in visible and not self.bili_search_open and not getattr(self, "bili_login_open", False)
        if (self.finder_keys or (focus == 1 and self.bili_search_open)
                or getattr(self, "film_typing", False)) and self.ime_zh:
            self._warm_ime()
        else:
            self._ime_visible = False
        if not in_feed or tab != 1 or focus != 1 or overlay:
            self._cancel_play()

        while time.monotonic() < deadline:
            try:
                ev = UI_QUEUE.get_nowait()
            except queue.Empty:
                break
            kind = ev[0]
            if kind == "cinema" and self._hall:
                self._hall.event(self, ev)
            elif kind == "account" and self._login:
                self._login.event(self, ev)
            elif kind == "dy":
                if self._dy:
                    self._dy.event(self, ev)
            elif kind == "dy_audio":
                if self._dy_play is ev[1] and self.active_tab == 8 and focus == 8 and not overlay:
                    self._dy_play = None
                    if ev[2]:
                        self._launch_feed(ev[1])
                    else:
                        self.dy_status = "耳机未就绪，请在「音量与蓝牙」重连或切回外放"
            elif kind == "bili":
                _, feed, status, page, items = ev
                if feed is self._feed and self._feed_key is not None:
                    self._bili_keyword = self._feed_key[0]
                    self.bili_mode = 3 if len(self._feed_key) == 3 else (2 if self._bili_keyword else 0)
                    if self.bili_mode == 3:
                        self._recommendations[page] = items
                        if len(self._recommendations) > 10:
                            del self._recommendations[max(self._recommendations, key=lambda p: abs(page-p))]
                    self._feed_key = None
                    self.bili_loading = False
                    self.bili_has_next = self.bili_mode == 3 or _has_more_bili(items)
                    self.bili_status = status
                    self.bili_page = page
                    self._render_bili_slots(items)
            elif kind == "bili_error":
                if ev[1] is self._feed and self._feed_key is not None:
                    personal = len(self._feed_key) == 3
                    self._set_bili_retry(("feed", *self._feed_key))
                    self._feed_key = None
                    self.bili_loading = False
                    self.bili_status = "加载失败，已保留当前内容" if self._current_bili_raw else "暂时无法加载，请检查网络"
                    if personal:
                        self.bili_status = "账号推荐暂不可用 · 可重试或切换热门"
            elif kind == "cover":
                _, feed, bvid, path = ev
                if feed is self._feed:
                    for idx, it in enumerate(self._current_bili_raw):
                        if it["bvid"] == bvid:
                            it["cover_path"] = path
                            self._pending_covers[idx] = path
            elif kind == "play":
                _, token, url, title, error = ev
                if token is self._play_token:
                    self._play_token = None
                    self.bili_playing = ""
                    if error:
                        self._set_bili_retry(("play", *token))
                        self.bili_status = error
                    else:
                        rows = self._current_bili_raw
                        idx = next((i for i,r in enumerate(rows) if r["bvid"] == token[0]), -1)
                        if idx < 0:
                            rows = [{"bvid":token[0], "cid":token[1], "title":title}]
                            idx = 0
                        if not rows[idx].get("title"):
                            rows[idx] = dict(rows[idx], title=title)
                        self._start_feed("bili", rows, idx, url, int(self.bili_page),
                                         {1:"favs", 3:"recommend"}.get(self.bili_mode, "feed"))
            elif kind == "volume_applied":
                self._volume_busy = False
            elif kind == "ime":
                if self._music and self._music.accept_word(*ev[1:]):
                    continue
                self._accept_candidates(*ev[1:])
            elif kind == "diagnostic":
                _, act, message, link_status = ev
                self._diagnostics.discard(act)
                self.log_text = f"[{datetime.now():%H:%M:%S}] {message}"
            elif kind == "network":
                _, self.ip_text, self.wg_ip_text, self.wifi_current = ev
            elif kind == "metrics":
                for key, value in ev[1].items():
                    if self._metrics.get(key) != value:
                        setattr(self, key, value)
                self._metrics = ev[1]
                for name, values in self._history.items():
                    if name + "_pct" in ev[1]:
                        values.append(ev[1][name + "_pct"])
                        del values[:-24]
                        if tab == 0 and wm and wm.is_wide(0) and not overlay:
                            setattr(self, name + "_history", slint.ListModel(list(values)))
            elif kind == "wifi":
                _, status, wlist, cur_ssid, ip = ev
                self._wifi_busy = False
                self.wifi_status = status
                if cur_ssid:
                    self.wifi_current = cur_ssid
                if ip:
                    self.ip_text = ip
                if wlist is not None:
                    self.wifi_list = slint.ListModel([
                        slint_mod.WifiItem(ssid=w["ssid"], signal=w["signal"], connected=w["connected"])
                        for w in wlist
                    ])
            elif kind == "bt":
                import bt_audio
                _, token, view, status, done = ev
                if token is not self._bt_token or (not done and token.is_set()):
                    continue
                if view is not None:
                    powered, speaker, output, rows = view
                    self.bt_enabled = powered
                    if view != self._bt_view:
                        if (getattr(self, "_music", None) and (self._bt_view is None
                                or bt_audio.output_key(view) != bt_audio.output_key(self._bt_view))):
                            self._music.player.output_changed()
                        self.bt_speaker = speaker
                        self.bt_output = output
                        self.bt_list = slint.ListModel([slint_mod.BtItem(**row) for row in rows])
                        self.bt_outputs = slint.ListModel([slint_mod.BtItem(**r)
                                                           for r in bt_audio.quick_outputs(rows)])
                        if not status:
                            status = "点击设备连接或切换声音输出" if powered else "蓝牙已关闭"
                        self._bt_view = view
                if status:
                    self.bt_status = status
                if done:
                    self._bt_token = None
                    self.bt_busy = self.bt_scanning = False
                    self._bt_due = now + 2.0
            elif kind == "phone_input":
                data = ev[1]
                reply = ev[2] if len(ev)>2 else None
                if reply is not None and not reply.set_running_or_notify_cancel():
                    continue
                action = data.get("action", "")
                if getattr(self, "film_open", False):
                    accepted = "field" not in data and not self.film_scan
                    if accepted:
                        if not self.film_typing:
                            self.film_action("search", 0)
                        key = data.get("key")
                        if action == "type":
                            self.film_query = (self.film_query + str(data.get("text", "")))[:80]
                        elif key in ("BackSpace", "clear"):
                            self.film_action("erase" if key == "BackSpace" else "clear", 0)
                        if data.get("enter") or key == "Return":
                            self.film_action("submit", 0)
                    if reply is not None:
                        reply.set_result({"ok": accepted})
                    continue
                if (getattr(self,"music_open",False) and getattr(self,"_music",None)
                        and not overlay and not (wm and self.look_open)):
                    if wm and not wm.is_wide(3):
                        wm.command("layout",3)
                    result = self._music.phone(data)
                    if reply is not None:
                        reply.set_result(result)
                    continue
                if "field" in data:
                    # Never deliver a link to an unrelated field after closing Music.
                    if reply is not None:
                        reply.set_result({"ok":False,"private":True,"error":"请先在盒子上打开对应的音乐链接窗口"})
                    continue
                if wm and self.finder_open:
                    wm.phone(data)
                    if reply is not None:
                        reply.set_result({"ok":True,"detail":"已发送到聚焦"})
                    continue
                blocked = wm and (self.mission_open or self.look_open or self.popover or self.quick_open)
                wifi_input = self.active_tab == 4 and self.selected_ssid
                if blocked or (self.active_tab not in (1, 8) and not wifi_input):
                    if reply is not None:
                        reply.set_result({"ok":False,"error":"请先在盒子上打开「聚焦」或应用的输入框"})
                    continue
                if reply is not None:
                    reply.set_result({"ok":True,"detail":"已发送到 SlintMac OS"})
                if wm and self.active_tab in (1,8) and not wm.is_wide(self.active_tab):
                    wm.command("layout",3)
                if self.active_tab == 8:
                    self.dy_input = True
                    key = data.get("key", "")
                    if action == "type":
                        self.dy_link = (self.dy_link + str(data.get("text", "")))[:4096]
                    elif key == "BackSpace":
                        self.dy_link = self.dy_link[:-1]
                    elif key == "clear":
                        self.dy_link = ""
                    if (data.get("enter") or key == "Return") and self.dy_link.strip():
                        self.dy_action("share", self.dy_link)
                elif action == "type":
                    text = str(data.get("text", ""))
                    enter = bool(data.get("enter", False))
                    if self.active_tab == 1:
                        self._cancel_play()
                        self.bili_query += text
                        self.bili_search_open = True
                        if enter and self.bili_query.strip():
                            self.search_bili(self.bili_query, 1)
                    elif self.active_tab == 4 and self.selected_ssid:
                        self.wifi_pass += text
                        if enter:
                            self.connect_wifi(self.selected_ssid, self.wifi_pass)
                elif action == "key":
                    k = str(data.get("key", ""))
                    if k == "BackSpace":
                        if self.active_tab == 1:
                            self._delete_text("bili_query")
                        elif self.active_tab == 4 and self.selected_ssid:
                            self.wifi_pass = self.wifi_pass[:-1]
                    elif k == "clear":
                        if self.active_tab == 1:
                            self._delete_text("bili_query", clear=True)
                        elif self.active_tab == 4 and self.selected_ssid:
                            self.wifi_pass = ""
                    elif k == "Return":
                        if self.active_tab == 1 and self.bili_query.strip():
                            self.search_bili(self.bili_query, 1)
                        elif self.active_tab == 4 and self.selected_ssid:
                            self.connect_wifi(self.selected_ssid, self.wifi_pass)
        # Both panes share one decode budget. Let touch events and the first
        # Slint paint through before spending a frame on a thumbnail.
        if overlay or time.monotonic() >= deadline or (self._motion and (
                self.wall_busy or
                self._motion.pending or self._motion.after or self._motion.drag is not None
                or getattr(self._motion,"capturing",0)>now)):
            return
        dy_cover = self._dy and 8 in visible and self._dy.pending
        if self._hall and self._hall.pending and self.film_open:
            self._hall.decode_one(self)
        elif self._pending_covers and in_feed and (tab == 1 or not dy_cover):
            self._decode_one_cover()
        elif dy_cover:
            self._dy.decode_one_cover()

    def refresh_clock(self):
        if self._desk:
            self._desk.tick(self)
        now = datetime.now()
        clock = now.strftime("%H:%M")
        date = f"{now.month} 月 {now.day} 日  星期{'一二三四五六日'[now.weekday()]}"
        if self.clock_text != clock:
            self.clock_text = clock
        if getattr(self, "date_text", date) != date:
            self.date_text = date

    def _flush_state(self):
        if self._save_at is not None:
            self._save_at = None if save_state(self._state) else time.monotonic() + 2

    def _exit(self):
        if getattr(self, "_link", None):
            self._link.kill()
        # os._exit bypasses cleanup hooks. Persist the final slider values
        # even if a handoff happens during the debounce window.
        if getattr(self, "_windows", None):
            try:
                self._windows.save(atomic_write)
            except Exception as exc:
                print("Workspace save:",type(exc).__name__,flush=True)
        if getattr(self,"_music",None):
            self._music.player.close(wait=True)
        if getattr(self, "_music_favorites", None):
            self._music_favorites.flush(timeout=1.0)
        if getattr(self, "_desk", None):
            self._desk.close()
        self._flush_state()
        os._exit(0)

    @slint.callback
    def scan_wifi(self):
        if self._wifi_busy:
            return
        self._wifi_busy = True
        self.wifi_status = "正在扫描附近 Wi-Fi..."
        threading.Thread(target=worker_scan_wifi, daemon=True).start()

    @slint.callback
    def connect_wifi(self, ssid: str, password: str):
        self._wifi_busy = True
        self.wifi_status = f"正在连接 {ssid}..."
        self.selected_ssid = ""
        self.wifi_pass = ""
        threading.Thread(target=worker_connect_wifi, args=(ssid, password), daemon=True).start()

    @slint.callback
    def set_volume(self, vol: int, muted: bool):
        v = max(0, min(100, int(vol)))
        m = bool(muted)
        self.volume = v
        self.muted = m
        self._state.update({"volume": v, "muted": m})
        self._save_at = time.monotonic() + 0.25
        self._next_volume = 0 if m else v
        if getattr(self,"_music",None):
            self._music.player.set_volume(v,m)

    @slint.callback
    def set_brightness(self, val: int):
        b = max(20, min(100, int(val)))
        self.brightness = b
        self._state["brightness"] = b
        self._save_at = time.monotonic() + 0.25

    @slint.callback
    def sleep_screen(self):
        try:
            with open(SLEEP_FILE, "w", encoding="utf-8") as f:
                json.dump({"tab": int(self.active_tab), "subtab": int(self.settings_subtab)}, f)
        except Exception:
            pass
        self._exit()

    @slint.callback
    def apply_theme(self, theme_idx: int, light_mode: bool):
        idx = max(0, min(len(THEME_NAMES) - 1, int(theme_idx)))
        lm = bool(light_mode)
        if idx == self._state.get("theme_idx", 0) and lm == self._state.get("light_mode", False):
            return
        self._state.update({"theme_idx": idx, "light_mode": lm})
        self._save_at = time.monotonic()
        # All visible controls now bind to our live palette. No need to
        # interrupt the video plane or restart the workspace for a colour.
        self.theme_idx = idx
        self.light_mode = lm

    def _start_bt(self, action, argument=None, message=None):
        if self._bt_token:
            self._bt_token.set()
        self._bt_token = threading.Event()
        self.bt_busy = action not in ("scan", "refresh")
        self.bt_scanning = action == "scan"
        if message:
            self.bt_status = message
        threading.Thread(target=worker_bt, args=(self._bt_token, action, argument), daemon=True).start()

    @slint.callback
    def toggle_bt(self, enable: bool):
        if not self.bt_busy:
            self._start_bt("power", bool(enable), "正在开启蓝牙…" if enable else "正在关闭蓝牙…")

    @slint.callback
    def scan_bt(self):
        if self.bt_busy:
            return
        if self.bt_scanning:
            self._bt_token.set()
            self.bt_status = "正在停止搜索…"
        elif self.bt_enabled:
            self._start_bt("scan", message="正在搜索 · 可直接连接")

    @slint.callback
    def connect_bt(self, mac: str, name: str):
        if not self.bt_busy and self.bt_enabled:
            self._start_bt("connect", mac, "正在连接 " + name[:22] + "…")

    @slint.callback
    def speaker_output(self):
        if not self.bt_busy:
            self._start_bt("speaker", self._bt_view, message="正在切换声音输出…")

    @slint.callback
    def test_output(self):
        if self.bt_busy:
            return
        if self.muted or not self.volume:
            self.bt_status = "已静音，未发送测试音"
        elif self._music and self._music.player.snapshot().state in ("loading", "playing", "paused"):
            self.bt_status = "音乐播放器正在使用输出，请先停止播放"
        else:
            self._start_bt("test", self.volume, message="正在发送测试音…")

    def _set_bili_retry(self, request=None):
        self._bili_retry = request
        self.bili_retry_ready = request is not None

    @slint.callback
    def retry_bili(self):
        if self._bili_retry is None:
            return
        kind, *args = self._bili_retry
        if kind == "play":
            self.play_bili(*args)
        else:
            self._load_feed(*args)

    @slint.callback
    def cancel_bili_task(self):
        self._cancel_play()
        if self._feed_key is not None:
            self._feed.set()
            self._feed = threading.Event()
            if self._current_bili_raw:
                self.bili_status = self._before_feed
            else:
                self._set_bili_retry(("feed", *self._feed_key))
                self.bili_status = "已取消加载"
            self._feed_key = None
            self.bili_loading = False
            self.bili_query = self._bili_keyword

    @slint.callback
    def edit_bili_search(self, opened: bool):
        if opened:
            self.cancel_bili_task()
            self._warm_ime()
        elif self.bili_search_open:
            # Discard the draft (including unfinished IME jobs). Page changes
            # below always use the query that produced the visible results.
            self._delete_text("bili_query", clear=True)
            self.bili_query = self._bili_keyword
        self.bili_search_open = opened

    @slint.callback
    def bili_text(self, text: str):
        """Only characters from the foreground search, never a global key listener."""
        if (self.active_tab != 1 or not self.bili_search_open or self.finder_open
                or self.mission_open or self.bili_login_open or self.quick_open or self.popover
                or len(text) != 1 or not text.isprintable()):
            return
        composing = self.ime_zh and self.pinyin_buf
        if composing and text in "123456":
            word = getattr(self, "cand" + str(int(text) - 1))
            if word:
                self.ime_pick("bili", word)
            elif text == "1" and self._ime_current is not None:
                self._type_key("bili_query", "space")
            return
        if len(self.bili_query) + len(self.pinyin_buf) >= 256:
            return
        if self.ime_zh and text.isascii() and text.isalpha():
            self._type_key("bili_query", "char:" + text)
        else:
            if composing:
                self._type_key("bili_query", "space")
            # The hardware layout has already applied Shift or Caps Lock.
            self.bili_query += text

    def _load_feed(self, keyword, page, personal=False, revisit=False):
        self._pending_submit.pop("bili_query", None)
        self._cancel_play()
        page = max(1, page)
        key = (keyword, page, True) if personal else (keyword, page)
        if self._feed_key == key:
            return
        if self._feed_key is None:
            self._before_feed = self.bili_status
        self._set_bili_retry()
        self._bili_requested = True
        self._feed.set()
        self._feed = threading.Event()
        self._feed_key = key
        self.bili_search_open = False
        self.bili_loading = True
        self.bili_query = keyword
        self.bili_status = f"正在搜索「{keyword}」…" if keyword else f"正在加载热门第 {page} 页…"
        args = self._feed, keyword, page
        if personal:
            self.bili_status = "正在加载账号推荐…"
            recent = {item["bvid"] for rows in self._recommendations.values() for item in rows}
            cached = self._recommendations.get(page) if revisit else None
            if page == 1 and not revisit:
                self._recommendations.clear()
            args += (recent, cached)
        threading.Thread(target=worker_load_bili, args=args, daemon=True).start()

    @slint.callback
    def load_bili(self, page: int):
        self.edit_bili_search(False)
        self._load_feed("", int(page))

    @slint.callback
    def search_bili(self, keyword: str, page: int):
        if keyword.strip():
            if self._defer_submit("bili_query", keyword, page):
                return
            if self.bili_search_open:
                self._delete_text("bili_query", clear=True)
            self._load_feed(keyword.strip(), int(page))

    @slint.callback
    def turn_bili_page(self, step: int):
        if self.bili_loading or self.bili_playing or self.bili_search_open:
            return
        if (step == 1 and not self.bili_has_next) or (step == -1 and self.bili_page <= 1):
            return
        page = self.bili_page + step
        if self.bili_mode == 1:
            self._show_favs_page(page)
        elif self.bili_mode == 3:
            self._load_feed("", page, True, True)
        else:
            self._load_feed(self._bili_keyword, page)

    @slint.callback
    def show_bili_favs(self):
        self.edit_bili_search(False)
        self._favs = load_favs()
        self._show_favs_page(1)

    def _show_favs_page(self, page):
        self._cancel_play()
        self._set_bili_retry()
        self._bili_requested = True
        self._feed.set()
        self._feed = threading.Event()
        self._feed_key = None
        self._bili_keyword = ""
        self.bili_loading = False
        self.bili_mode = 1
        self.bili_fav_count = len(self._favs)
        self.bili_fav_pages = max(1, (len(self._favs) + 5) // 6)
        self.bili_page = max(1, min(page, self.bili_fav_pages))
        self.bili_has_next = self.bili_page < self.bili_fav_pages
        self.bili_status = "按收藏时间排列，最近的在前" if self._favs else "在视频卡片上点「收藏」即可加入"
        start = (self.bili_page - 1) * 6
        items = [dict(fav) for fav in self._favs[start:start + 6]]
        for item in items:
            # New records retain the thumbnail source across reboots. Older
            # records with only a local JPEG remain readable and playable.
            if item.get("pic") and item["bvid"] not in self._cover_images:
                item.pop("cover_path", None)
                _cover_pool.submit(worker_cover, self._feed, item["bvid"], item["pic"])
        self._render_bili_slots(items)

    @slint.callback
    def toggle_bili_fav(self, bvid: str, cid: str, title: str, author: str, meta: str):
        if not bvid or self.bili_loading or self.bili_playing:
            return
        favs = [f for f in self._favs if f["bvid"] != bvid]
        removed = len(favs) < len(self._favs)
        if not removed:
            current = next((it for it in self._current_bili_raw if it["bvid"] == bvid), {})
            favs.insert(0, {
                "bvid": bvid, "cid": cid, "title": title, "author": author, "meta": meta,
                "pic": current.get("pic", ""), "cover_path": os.path.join(COVER_DIR, f"{bvid}.jpg"),
            })
        if not save_favs(favs):
            self.bili_status = "未能保存收藏，请检查剩余空间后再试"
            return
        self._favs = favs
        self.bili_fav_count = len(favs)
        if self.bili_mode == 1:
            self._show_favs_page(self.bili_page)
        else:
            self._render_bili_slots(self._current_bili_raw)
        self.bili_status = ("已取消收藏 · " if removed else "已收藏 · ") + title[:20]

    def _cancel_play(self):
        if self._play_token is not None:
            self._play_token = None
            self.bili_playing = ""
            self.bili_status = self._before_play

    @slint.callback
    def play_bili(self, bvid: str, cid: str, title: str):
        if not bvid or self.bili_loading or self.bili_search_open:
            return
        if self._play_token is not None and self._play_token[0] == bvid:
            return
        self._cancel_play()
        self._set_bili_retry()
        self._before_play = self.bili_status
        self._play_token = (bvid, cid, title)
        self.bili_playing = bvid
        self.bili_status = f"准备播放 · {title[:20]}"
        threading.Thread(target=worker_play_bili, args=(self._play_token, bvid, cid, title), daemon=True).start()

    def _start_feed(self, source, items, index, url, page, mode):
        info = dict(source=source, items=items, index=index, page=page, mode=mode,
                    keyword=self._bili_keyword if source == "bili" else "",
                    url=url, title=items[index].get("title",""))
        if mode == "recommend":
            info["history"] = self._recommendations
        if source == "douyin":
            if self.active_tab != 8:
                return
            self._dy_play = info
            self.dy_status = "正在准备播放…"
            threading.Thread(target=worker_dy_audio, args=(info,), daemon=True).start()
        else:
            self._launch_feed(info)

    def _launch_feed(self, info):
        try:
            info["volume"] = int(0 if self.muted else self.volume)
            info["brightness"] = self.brightness
            atomic_write(PLAY_FILE, json.dumps(info, ensure_ascii=False).encode("utf-8"))
            self._exit()
        except Exception:
            if info["source"] == "cinema":
                self.film_status = "无法启动播放器，请重试"
            elif info["source"] == "douyin":
                self.dy_status = "无法启动播放器，请重试"
            else:
                self.bili_status = "无法启动播放器，请重试"

    def _start_ime(self):
        if self._ime_jobs is None:
            self._ime_jobs = queue.Queue()
            threading.Thread(target=worker_ime, args=(self._ime_jobs,), daemon=True).start()

    def _show_candidates(self, words):
        for i in range(6):
            setattr(self, f"cand{i}", words[i] if i < len(words) else "")

    def _clear_ime(self):
        self.pinyin_buf = ""
        self._update_candidates()

    def _update_candidates(self):
        if self._ime_current is not None:
            self._ime_current.set()
            self._ime_current = None
        self._show_candidates([])
        if self.pinyin_buf:
            self._start_ime()
            self._ime_current = threading.Event()
            self._ime_jobs.put((self._ime_current, self.pinyin_buf))

    def _accept_candidates(self, token, buf, words):
        if token is self._ime_current:
            self._ime_current = None
            if self.pinyin_buf == buf:
                self._show_candidates(words)
            return

        # Space was pressed before the lookup completed. Only touch the raw
        # span reserved for this word, preserving anything typed since then.
        info = self._pending_words.pop(token, None)
        if not info:
            return
        attr, start, raw = info
        text = getattr(self, attr)
        end = start + len(raw)
        if text[start:end] != raw:
            self._pending_submit.pop(attr, None)
            return
        word = words[0] if words else raw
        updated = text[:start] + word + text[end:]
        setattr(self, attr, updated)
        for other, (field, pos, syllables) in self._pending_words.items():
            if field == attr and pos >= end:
                self._pending_words[other] = (field, pos + len(word) - len(raw), syllables)

        submit = self._pending_submit.pop(attr, None)
        if submit and submit[0] == text and attr == "bili_query":
            self.search_bili(updated, submit[1])
        elif submit and submit[0] == text and attr == "film_query" and self.film_typing:
            self.film_action("submit", 0)

    def _defer_submit(self, attr, text, page=None):
        if text == getattr(self, attr) and any(info[0] == attr for info in self._pending_words.values()):
            self._pending_submit[attr] = (text, page)
            return True
        return False

    def _delete_text(self, attr, clear=False):
        self._pending_submit.pop(attr, None)
        owns_ime = attr != "finder_text" or self.finder_keys
        if owns_ime and not clear and self.ime_zh and self.pinyin_buf:
            self.pinyin_buf = self.pinyin_buf[:-1]
            self._update_candidates()
            return
        text = getattr(self, attr)
        cut = len(text) - 1
        for token, (field, pos, raw) in list(self._pending_words.items()):
            if field == attr and (clear or (pos + len(raw) == len(text) and text[pos:] == raw)):
                token.set()
                del self._pending_words[token]
                cut = pos
        if clear and owns_ime:
            self._clear_ime()
        setattr(self, attr, "" if clear else text[:cut])

    def _type_key(self, attr, key):
        if key in ("back", "clear"):
            self._delete_text(attr, clear=(key == "clear"))
        elif key == "space":
            text = getattr(self, attr)
            if self.ime_zh and self.pinyin_buf:
                if self._ime_current is not None:
                    self._pending_words[self._ime_current] = (attr, len(text), self.pinyin_buf)
                    self._ime_current = None
                setattr(self, attr, text + (self.cand0 or self.pinyin_buf))
                self._clear_ime()
            else:
                setattr(self, attr, text + " ")
        elif key.startswith("char:"):
            ch = key.split(":", 1)[1]
            if self.ime_zh and ch.isalpha():
                self.pinyin_buf += ch.lower()
                self._update_candidates()
            else:
                setattr(self, attr, getattr(self, attr) + (ch.upper() if self.kb_shift else ch))

    @slint.callback
    def ime_toggle(self):
        self.ime_zh = not self.ime_zh
        self._clear_ime()

    @slint.callback
    def ime_pick(self, target: str, word: str):
        if target == "film" and self.film_open and self.film_typing:
            self.film_query += word
        elif target == "bili":
            self.bili_query += word
        elif target == "kb" and self.finder_keys:
            self.finder_text += word
        else:
            return
        self._clear_ime()

    @slint.callback
    def run_action(self, act: str):
        if act == "motion":
            self._state["dock_motion"] = self.motion
            self._save_at = time.monotonic() + 0.25
            return
        if act.startswith(("kb_", "bili_")):
            prefix, key = act.split("_", 1)
            if prefix == "bili" or self.finder_keys:
                self._type_key("bili_query" if prefix == "bili" else "finder_text", key)
            return
        if act == "wifi_back":
            self.wifi_pass = self.wifi_pass[:-1]
            return
        if act.startswith("wifi_char:"):
            ch = act.split(":", 1)[1]
            self.wifi_pass += ch.upper() if self.kb_shift else ch
            return

        if act in ("drop_cache", "ping_test", "ping_wg_pc", "scan_lan"):
            if act in self._diagnostics:
                return
            self._diagnostics.add(act)
            self.log_text = "正在处理…" if act == "drop_cache" else "正在检测网络…"
            threading.Thread(target=worker_diagnostic, args=(act,), daemon=True).start()
        elif act == "reboot":
            self._flush_state()
            self.log_text = "正在重启盒子..."
            subprocess.Popen(["reboot"])
        else:
            self.log_text = f"[{datetime.now().strftime('%H:%M:%S')}] 已触发动作: {act}"

if __name__ == "__main__":
    tab = -1
    subtab = 0
    for a in sys.argv[1:]:
        if a.startswith("--tab="):
            tab = int(a.split("=", 1)[1])
        elif a.startswith("--subtab="):
            subtab = int(a.split("=", 1)[1])
    app = App(start_tab=tab, start_subtab=subtab)
    app.run()
