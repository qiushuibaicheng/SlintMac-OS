#!/usr/bin/env python3
"""
Phone Wireless Keyboard Server for RK3528 (Port 8891)
- Works over the home LAN and WireGuard, using the box's current IPv4 address.
- Zero App required on phone: open in any mobile browser (supports native IME + voice input + paste).
- Auto-routes input:
  * Native apps -> only WireGuard/local same-origin JSON, X11 clients run as mac.
  * LinkPad Chromium -> X11 clipboard (xclip) + xdotool ctrl+v (+ optional Return)
  * SlintMac OS forwards input to the focused field via http://127.0.0.1:8890/phone_input
"""
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
import stat
import subprocess
import threading
import time

from net_profile import wg_interface

PORT = 8891
NATIVE_AUTH = "/run/slint-os/native.Xauthority"
X11_LOCK = threading.Lock()
NATIVE_DENIED = "原生应用请连接 WireGuard，通过盒子的虚拟局域网地址打开手机键盘，或用屏幕触控键盘"
SESSION_BUSY = "输入目标已切换或暂不可用，请确认当前窗口后重试"

# A scanned URL identifies a particular dialog. No credentials or user content
# belong in it. These pages never follow the currently focused keyboard target.
MUSIC_FORMS = {
    "bind": ("关联曲库", "曲库链接", "支持 .m3u、.m3u8 或 .json 曲库直链。"),
    "add": ("在线导入", "音源链接", "支持 M3U、M3U8、JSON 曲库或 JS 脚本直链。"),
    "song": ("添加链接", "歌单或单曲链接", "支持 M3U、M3U8 歌单或音频文件直链。"),
}

MUSIC_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="referrer" content="same-origin">
<title>__TITLE__ · 音乐</title>
<style>
:root{color-scheme:dark;font:16px/1.5 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;color:#fff9fc;background:radial-gradient(ellipse at 15% 0,#432132,transparent 62%),#15151d;padding:28px 18px;padding-top:max(28px,env(safe-area-inset-top))}
main{max-width:460px;margin:5vh auto 0}
header{display:flex;align-items:center;gap:10px;color:#ffbad0;font-size:15px;font-weight:600}
svg{background:linear-gradient(155deg,#ff7f8d,#dd224e);border-radius:10px;padding:7px}
h1{margin:20px 0 6px;font-size:30px;letter-spacing:.02em}
p{margin:0;color:#c6bdca;font-size:15px}
section{margin-top:24px;padding:18px;background:#24242e;border:1px solid #ffffff16;border-radius:22px}
label{display:block;font-size:15px;font-weight:600}
textarea,button{display:block;width:100%;font:inherit;border-radius:14px}
textarea{margin:10px 0 16px;padding:13px;border:1px solid #52525d;background:#17171f;color:white;resize:vertical}
textarea::placeholder{color:#a8a4b1}
textarea:focus{outline:2px solid #ff819c;outline-offset:1px}
button{min-height:50px;border:0;background:#d62550;color:white;font-weight:600;cursor:pointer;touch-action:manipulation}
button:active{background:#ae1c42}
button:disabled{opacity:.65}
#msg{margin-top:14px;font-size:14px;overflow-wrap:anywhere}
#msg[data-state=error]{color:#ff9fb1}
#msg[data-state=ok]{color:#79e5ba}
@media(max-height:550px){main{margin-top:0}header{display:none}h1{margin-top:0}section{margin-top:12px}}
</style>
</head>
<body>
<main>
  <header><svg width="36" height="36" viewBox="0 0 24 24" aria-hidden="true">
    <path fill="white" d="M8 5L21 2V16a4 3 0 1 1-2-2.6V7L10 9V19a4 3 0 1 1-2-2.6Z"/>
  </svg>音乐</header>
  <h1>__TITLE__</h1>
  <p id="hint">__HINT__</p>
  <section>
    <label for="txt">__LABEL__</label>
    <textarea id="txt" rows="4" inputmode="url" autocomplete="off" autocapitalize="off" autocorrect="off"
      spellcheck="false" aria-describedby="hint" placeholder="在这里粘贴完整链接"></textarea>
    <button type="button" id="send">发送到盒子</button>
    <p id="msg" role="status" aria-live="polite">最多 4096 个字符。发送后请在盒子上确认。</p>
  </section>
</main>
<script>
const input = document.getElementById('txt');
const send = document.getElementById('send');
const msg = document.getElementById('msg');
function statusText(state, text){
  msg.dataset.state = state;
  msg.textContent = text;
}
send.onclick = async function(){
  const text = input.value.trim();
  if(!text) return statusText('error','请先粘贴链接');
  if(Array.from(text).length > 4096) return statusText('error','链接超过 4096 个字符，请检查后重试');
  send.disabled = true;
  input.readOnly = true;
  statusText('', '正在等待盒子接收…');
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  let timer;
  try{
    const request = fetch('/api/type', {
      method:'POST', mode:'same-origin', redirect:'error', referrerPolicy:'origin',
      signal:controller ? controller.signal : undefined,
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({text, target:'slint', field:'__FIELD__', enter:false})
    }).then(r => r.json());
    const timeout = new Promise((resolve,reject) => {
      timer = setTimeout(() => { if(controller) controller.abort(); reject(); }, 6000);
    });
    const result = await Promise.race([request,timeout]);
    if(result.ok === true && result.private === true){
      input.value = '';
      statusText('ok',result.detail || '盒子已收到，请在盒子上确认');
    }else{
      statusText('error',result.error || '未收到确认，请打开盒子上的「__TITLE__」后重试');
    }
  }catch(e){
    statusText('error','未收到确认。请检查手机与盒子的网络，链接已保留在输入框。');
  }finally{
    clearTimeout(timer);
    input.readOnly = false;
    send.disabled = false;
  }
};
</script>
</body>
</html>
"""

HTML_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="apple-mobile-web-app-capable" content="yes">
<title>手机无线键盘 · RK3528</title>
<style>
:root{--bg:#0b1120;--card:#1e293b;--line:#334155;--text:#f8fafc;--sub:#94a3b8;--accent:#3b82f6;--green:#22c55e}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--text);padding:14px}
.wrap{max-width:520px;margin:0 auto}
.top{display:flex;justify-content:space-between;align-items:center;margin-bottom:12px}
.title{font-size:18px;font-weight:800}
.badge{font-size:12px;font-weight:700;padding:4px 10px;border-radius:999px;background:#1d4ed8;color:#fff}
.badge.x11{background:#7c3aed}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:14px;margin-bottom:12px}
textarea{width:100%;min-height:92px;border-radius:12px;border:2px solid #475569;background:#020617;color:#fff;font-size:16px;padding:12px;outline:none;resize:vertical}
textarea:focus{border-color:#38bdf8}
.row{display:flex;gap:8px;margin-top:10px}
button{border:0;border-radius:12px;font-size:15px;font-weight:700;padding:12px 10px;cursor:pointer;color:#fff;background:#334155;flex:1}
button:active{transform:scale(0.97)}
.primary{background:var(--accent)}
.go{background:var(--green);color:#052e16}
.keys{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-top:8px}
.keys button{font-size:13px;padding:11px 6px;background:#0f172a;border:1px solid var(--line)}
.msg{min-height:20px;font-size:13px;color:#38bdf8;margin-top:8px}
.hist{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.chip{font-size:12px;background:#0f172a;border:1px solid #334155;color:#cbd5e1;padding:5px 10px;border-radius:999px;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tip{font-size:12px;color:var(--sub);line-height:1.5}
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div class="title">📱 手机无线键盘</div>
    <div id="mode" class="badge">检测中...</div>
  </div>

  <div class="card">
    <textarea id="txt" aria-label="发送文字" autocomplete="off" spellcheck="false" placeholder="输入或语音听写，再点发送" autofocus></textarea>
    <label class="tip"><input type="checkbox" id="remember" autocomplete="off"> 仅本次保存为常用语（不要保存密码）</label>
    <div class="row">
      <button class="primary" onclick="sendText(false)">发送文字</button>
      <button class="go" onclick="sendText(true)">发送并回车 / 搜索</button>
    </div>
    <div id="msg" class="msg" role="status"></div>
  </div>

  <div class="card">
    <div style="font-size:13px;font-weight:700;color:#94a3b8">常用快捷键（直达当前窗口）</div>
    <div class="keys">
      <button onclick="sendKey('Return')">回车 ↵</button>
      <button onclick="sendKey('BackSpace')">退格 ⌫</button>
      <button onclick="sendKey('Tab')">Tab</button>
      <button onclick="sendKey('Escape')">Esc</button>
      <button onclick="sendKey('ctrl+c')">Ctrl+C</button>
      <button onclick="sendKey('ctrl+v')">Ctrl+V</button>
      <button onclick="sendKey('ctrl+a')">全选</button>
      <button onclick="sendKey('clear')">清空框</button>
    </div>
  </div>

  <div class="card">
    <div class="row">
      <button onclick="toggleHist()" id="toggleHist">显示已保存文字</button>
      <button onclick="clearHist()">清除保存记录</button>
    </div>
    <div id="hist" class="hist" style="display:none"></div>
  </div>

  <div class="tip">
    先在盒子上打开「聚焦」、音乐搜索、哔哩哔哩或抖音分享。在「聚焦」中输入应用名，回车即可打开。
  </div>
</div>

<script>
const txt = document.getElementById('txt');
const msg = document.getElementById('msg');
const modeEl = document.getElementById('mode');
const histEl = document.getElementById('hist');
const remember = document.getElementById('remember');
let target = null;

function loadHist(){
  try { return JSON.parse(localStorage.getItem('rk_kb_hist') || '[]'); } catch(e) { return []; }
}
function saveHist(t){
  if(!t) return;
  const arr = [t, ...loadHist().filter(x => x !== t)].slice(0, 6);
  localStorage.setItem('rk_kb_hist', JSON.stringify(arr));
  renderHist();
}
function toggleHist(){
  const show = histEl.style.display === 'none';
  histEl.style.display = show ? 'flex' : 'none';
  document.getElementById('toggleHist').textContent = show ? '隐藏已保存文字' : '显示已保存文字';
  if(show) renderHist();
}
function clearHist(){
  localStorage.removeItem('rk_kb_hist');
  renderHist();
}
function renderHist(){
  const arr = loadHist();
  histEl.innerHTML = '';
  if(!arr.length){ histEl.innerHTML = '<span style="font-size:12px;color:#64748b">暂无记录</span>'; return; }
  arr.forEach(t => {
    const b = document.createElement('button');
    b.className = 'chip';
    b.textContent = t;
    b.onclick = () => { txt.value = t; txt.focus(); };
    histEl.appendChild(b);
  });
}

async function pollStatus(){
  try{
    const r = await fetch('/api/status');
    const j = await r.json();
    target = j.ok ? j.mode : null;
    modeEl.textContent = ({native:'原生应用', x11:'LinkPad 远控', slint:'SlintMac OS'})[target] || '暂不可用';
    modeEl.className = 'badge' + (target === 'x11' ? ' x11' : '');
    if(!j.ok) msg.textContent = j.error;
  }catch(e){
    target = null;
    modeEl.textContent = '离线';
  }
}

async function sendText(enter){
  const t = txt.value;
  if(!t){ msg.textContent = '请先输入文字'; return; }
  if(!target){ await pollStatus(); if(!target) return; }
  const save = remember.checked;
  remember.checked = false;
  msg.style.color = '#38bdf8';
  msg.textContent = '发送中...';
  try{
    const r = await fetch('/api/type', {
      method: 'POST', mode: 'same-origin', redirect: 'error',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({text: t, enter: !!enter, target})
    });
    const j = await r.json();
    if(j.ok){
      if(save && !j.private) { try { saveHist(t); } catch(e) {} }
      if(txt.value === t) txt.value = '';
      msg.style.color = '#4ade80';
      msg.textContent = j.detail || '已发送！';
    }else{
      msg.style.color = '#f87171';
      msg.textContent = j.error || '发送失败';
    }
  }catch(e){
    msg.style.color = '#f87171';
    msg.textContent = '网络异常: ' + e;
  }
}

async function sendKey(k){
  if(!target){ await pollStatus(); if(!target) return; }
  try{
    const r = await fetch('/api/key', {
      method: 'POST', mode: 'same-origin', redirect: 'error',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({key: k, target})
    });
    const j = await r.json();
    msg.style.color = j.ok ? '#4ade80' : '#f87171';
    msg.textContent = j.ok ? ('已发送按键: ' + k) : (j.error || '失败');
  }catch(e){
    msg.style.color = '#f87171';
    msg.textContent = '网络异常: ' + e;
  }
}

pollStatus();
setInterval(pollStatus, 4000);
</script>
</body>
</html>
"""


def is_x11_active():
    try:
        r = subprocess.run(["pgrep", "-x", "Xorg"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return r.returncode == 0
    except Exception:
        return False


def native_session():
    """Only this root-owned marker determines whether native X11 rules apply."""
    try:
        info = os.stat(NATIVE_AUTH, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077
            or info.st_size == 0):
        raise PermissionError(SESSION_BUSY)
    return info.st_dev, info.st_ino, info.st_mtime_ns


def current_session():
    token = native_session()
    if token is not None:
        return "native", token
    return ("x11" if is_x11_active() else "slint"), None


def native_allowed(peer, local):
    try:
        src, dst = ipaddress.IPv4Address(peer), ipaddress.IPv4Address(local)
        if src.is_loopback or dst.is_loopback:
            return src.is_loopback and dst.is_loopback
        interface = wg_interface()
        return dst == interface.ip and src in interface.network and interface.network.prefixlen > 0
    except (ImportError, OSError, ValueError):
        return False


def native_client():
    import pwd
    mac = pwd.getpwnam("mac")
    if mac.pw_uid <= 0 or mac.pw_gid <= 0:
        raise PermissionError(SESSION_BUSY)
    # Inspect only names directly under /run. xclip and xdotool open the
    # per-session cookie AFTER dropping privileges. Never use the root cookie.
    names = [name for name in os.listdir("/run") if name.startswith("slint-native-")]
    if len(names) != 1:
        raise PermissionError(SESSION_BUSY)
    env = {"DISPLAY": ":0", "XAUTHORITY": "/run/" + names[0] + "/Xauthority",
           "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": "/home/mac/.slint-native"}
    prefix = ["/usr/bin/setpriv", f"--reuid={mac.pw_uid}", f"--regid={mac.pw_gid}",
              "--clear-groups", "--no-new-privs", "--"]
    return prefix, env


def send_to_x11(token, *, text=None, enter=False, key=None):
    if token is not None:
        prefix, env = native_client()
    else:
        prefix, env = [], dict(os.environ, DISPLAY=":0")

    def run(*args, data=None):
        # Never continue a paste/Return sequence across a session change.
        if native_session() != token:
            raise PermissionError(SESSION_BUSY)
        subprocess.run([*prefix, *args], input=data, env=env, cwd="/",
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3, check=True)

    def press(name):
        run("/usr/bin/xdotool", "key", "--clearmodifiers", name)

    if text is not None:
        run("/usr/bin/xclip", "-selection", "clipboard", "-i", data=text.encode("utf-8"))
        time.sleep(0.06)
        press("ctrl+v")
        if enter:
            time.sleep(0.08)
            press("Return")
    elif key == "clear":
        press("ctrl+a")
        time.sleep(0.04)
        press("BackSpace")
    else:
        press(key)

def forward_to_slint(payload):
    # Never send typed text through an environment proxy or follow a redirect.
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    connection = HTTPConnection("127.0.0.1", 8890, timeout=3)
    try:
        connection.request("POST", "/phone_input", body, {"Content-Type": "application/json"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise OSError(SESSION_BUSY)
            result = json.loads(response.read(32768).decode("utf-8"))
            if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
                raise OSError(SESSION_BUSY)
            return result
    finally:
        connection.close()


class PhoneKbHandler(BaseHTTPRequestHandler):
    timeout = 6

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, ctype, body):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _reply(self, status, **fields):
        self._send(status, "application/json", json.dumps({"ok": status == 200, **fields}))

    def _read_json(self):
        n = int(self.headers.get("Content-Length", "0"))
        if not 0 < n <= 32768:
            raise ValueError
        body = json.loads(self.rfile.read(n).decode("utf-8"))
        if not isinstance(body, dict):
            raise ValueError
        return body

    def _session(self):
        # QR codes use the exact listener IP. A host supplied by a third-party
        # page must never become the trusted origin, even on a private LAN.
        local = self.connection.getsockname()[0]
        hosts = {f"{local}:{PORT}"}
        if ipaddress.IPv4Address(local).is_loopback:
            hosts.add(f"localhost:{PORT}")
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        referers = self.headers.get_all("Referer", [])
        if (host not in hosts or len(self.headers.get_all("Host", [])) != 1
                or len(self.headers.get_all("Origin", [])) > 1
                or (origin is not None and origin != f"http://{host}")
                or any(not value.startswith(f"http://{host}/") for value in referers)
                or self.headers.get_all("Sec-Fetch-Site", ["same-origin"]) != ["same-origin"]):
            self._reply(403, error="请从盒子的手机键盘页面发送")
            return None
        # Some older WebViews omit Origin. JSON still requires a browser
        # preflight across origins and this server never grants CORS.
        if self.command == "POST" and (len(self.headers.get_all("Content-Type", [])) != 1
                                        or self.headers.get_content_type() != "application/json"):
            self._reply(415, error="需要 JSON 请求")
            return None
        mode, token = current_session()
        if mode == "native":
            if not native_allowed(self.client_address[0], local):
                self._reply(403, error=NATIVE_DENIED)
                return None
            if self.command == "POST" and origin is None:
                self._reply(403, error="请从盒子的手机键盘页面发送")
                return None
        return mode, token

    def do_GET(self):
        route = self.path.partition("?")[0].rstrip("/")
        if route.startswith("/") and route[1:] in MUSIC_FORMS:
            field = route[1:]
            title, label, hint = MUSIC_FORMS[field]
            page = (MUSIC_PAGE.replace("__TITLE__", title).replace("__LABEL__", label)
                    .replace("__HINT__", hint).replace("__FIELD__", field))
            self._send(200, "text/html; charset=utf-8", page)
        elif self.path == "/api/status":
            try:
                session = self._session()
                if session:
                    self._reply(200, mode=session[0])
            except OSError:
                self._reply(503, error=SESSION_BUSY)
        else:
            self._send(200, "text/html; charset=utf-8", HTML_PAGE)

    def do_POST(self):
        if self.path not in ("/api/type", "/api/key"):
            self._reply(404, error="not found")
            return
        private = False
        try:
            session = self._session()
            if not session:
                return
            mode, token = session
            body = self._read_json()
            private = "field" in body
            if private:
                field = body["field"]
                if mode != "slint" or body.get("target") != "slint":
                    self._reply(409, private=True, error=SESSION_BUSY)
                    return
                if (not isinstance(field, str) or field not in MUSIC_FORMS
                        or self.path != "/api/type" or body.get("enter", False) is not False):
                    self._reply(400, private=True, error="请重新扫描音乐窗口中的二维码")
                    return
            if body.get("target", mode) != mode:
                self._reply(409, error=SESSION_BUSY)
                return
            if self.path == "/api/type":
                text, enter = body.get("text"), body.get("enter", False)
                if not isinstance(text, str) or not text or not isinstance(enter, bool):
                    raise ValueError
                args = {"text": text, "enter": enter}
                if private:
                    if len(text) > 4096:
                        self._reply(400, private=True, error="链接最多 4096 个字符")
                        return
                    args["field"] = field
                action = "type"
            else:
                key = body.get("key")
                if key not in ("Return", "BackSpace", "Tab", "Escape", "ctrl+c", "ctrl+v", "ctrl+a", "space", "clear"):
                    raise ValueError
                args = {"key": key}
                action = "key"

            if mode == "slint":
                if native_session() is not None:
                    self._reply(409, private=private, error=SESSION_BUSY)
                    return
                res = forward_to_slint({"action": action, **args})
                if private and res.get("private") is not True:
                    self._reply(409, private=True, error="未收到音乐窗口的确认，请重新打开后重试")
                    return
                self._send(200, "application/json", json.dumps(res))
            else:
                with X11_LOCK:
                    send_to_x11(token, **args)
                destination = "原生应用" if mode == "native" else "远控输入框"
                self._reply(200, mode=mode, detail="已发送到" + destination)
        except (ValueError, TypeError, RecursionError):
            self._reply(400, private=private, error="请输入有效的文字或快捷键")
        except (OSError, HTTPException, KeyError, subprocess.SubprocessError):
            self._reply(503, private=private, error=SESSION_BUSY)


def main():
    ThreadingHTTPServer.allow_reuse_address = True
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), PhoneKbHandler)
    srv.serve_forever()


if __name__ == "__main__":
    main()
