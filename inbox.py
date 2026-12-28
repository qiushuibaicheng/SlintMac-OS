"""Short-lived, upload-only receiver. Linux Python 3.9+, no Slint dependency.

start(ip, notify, mode="lan") creates a session. Scan session.url (including its fragment)
on a trusted LAN or over WireGuard. HTTP on the LAN is not encrypted. The
worker runs as mac and closes on timeout, session.close(), or parent exit.
"""
import codecs
import contextlib
import errno
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
import re
import secrets
import select
import socket
import subprocess
import sys
import threading
import time
import unicodedata
from urllib.parse import unquote

if __name__ == "__main__" and sys.flags.isolated:
    # The -I worker cannot import siblings. Never add the cwd to sys.path.
    import importlib.util
    _spec = importlib.util.spec_from_file_location(
        "net_profile", os.path.join(os.path.dirname(os.path.abspath(__file__)), "net_profile.py"))
    net_profile = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(net_profile)
else:
    import net_profile

DEST = "/home/mac/Downloads/Inbox"
PORT, DURATION, MAX_BYTES = 8892, 180, 200 * 1024 * 1024
MAX_LRC_BYTES = 128 << 10
MAX_JS_BYTES = 512 << 10
_TEXT_LIMITS = {
    "lrc": (MAX_LRC_BYTES, "LRC 歌词文件不能超过 128 KB"),
    "js": (MAX_JS_BYTES, "JS 音源脚本不能超过 512 KiB"),
}
_TEXT = {"txt", *_TEXT_LIMITS}
_PRIVATE = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
_TYPES = _TEXT | set("jpg jpeg png webp gif heic heif avif mp3 m4a aac wav flac ogg opus mp4 m4v mov mkv webm avi".split())


def _address(ip):
    """Validate a private IPv4 snapshot. Only _binding authorizes listening."""
    if not isinstance(ip, str):
        raise ValueError("expected an IPv4 address")
    host = ipaddress.IPv4Address(ip)
    if not any(host in net for net in _PRIVATE):
        raise ValueError("请选择盒子的局域网或 WireGuard 地址")
    return str(host)


def _binding(ip, mode):
    """Validate in the unprivileged worker just before binding, never in a UI tick."""
    host = ipaddress.IPv4Address(_address(ip))
    if mode not in ("lan", "wg"):
        raise ValueError("unknown network")
    try:
        tunnel = net_profile.wg_interface(require_up=mode == "wg")
    except OSError as exc:
        if mode == "wg" or exc.errno not in (errno.ENODEV, errno.ENXIO, errno.EADDRNOTAVAIL):
            raise
        tunnel = None  # No wg0 IPv4 subnet on this machine.

    prefix = 24  # Preserve the existing /24 source limit, even for wider tunnels.
    if mode == "wg":
        if host != tunnel.ip:
            raise ValueError("wg0 address changed")
        prefix = max(prefix, tunnel.network.prefixlen)
    elif tunnel is not None and host in tunnel.network:
        raise ValueError("not a LAN address")
    return ipaddress.IPv4Network((host, prefix), strict=False)


def _name(encoded):
    name = unicodedata.normalize("NFKC", unquote(encoded, errors="strict"))
    if (not name or name != name.strip() or name.startswith(".") or ".." in name
            or any(c in "/\\:" or unicodedata.category(c).startswith("C") for c in name)
            or len(name.encode()) > 240 or "." not in name or name.rsplit(".", 1)[1].lower() not in _TYPES):
        raise ValueError("请选择图片、音视频、TXT、LRC 或 JS 文件，文件名不要含路径或特殊字符")
    return name


def _matches(ext, b):
    if ext in _TEXT:
        return True  # Whole stream validated by _receive.
    if ext in ("jpg", "jpeg"):
        return b.startswith(b"\xff\xd8\xff")
    if ext in ("mp4", "mov", "m4v", "m4a", "heic", "heif", "avif"):
        return b[4:8] == b"ftyp"
    if ext in ("webp", "wav", "avi"):
        return b[:4] == b"RIFF" and b[8:12] == {"webp": b"WEBP", "wav": b"WAVE", "avi": b"AVI "}[ext]
    if ext in ("mp3", "aac"):
        return b.startswith(b"ID3") or (len(b) >= 2 and b[0] == 255 and b[1] & 224 == 224)
    return b.startswith({"png": b"\x89PNG\r\n\x1a\n", "gif": (b"GIF87a", b"GIF89a"),
                         "ogg": b"OggS", "opus": b"OggS", "flac": b"fLaC",
                         "mkv": b"\x1aE\xdf\xa3", "webm": b"\x1aE\xdf\xa3"}[ext])


def _directory(path):
    # Open and retain the actual directory, never follow a link at any level.
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    fd = os.open("/", flags)
    try:
        for part in path.strip("/").split("/"):
            if part in ("Downloads", "Inbox"):
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=fd)
            nxt = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = nxt
        stat = os.fstat(fd)
        if stat.st_uid != os.geteuid() or stat.st_mode & 0o022:
            raise PermissionError("unsafe inbox")
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextlib.contextmanager
def _output(folder, name, size):
    v = os.fstatvfs(folder)
    if v.f_bavail * v.f_frsize < size + 128 * 1024 * 1024:
        raise ValueError("盒子剩余空间不足")
    tmp = ".incoming-" + secrets.token_hex(16)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    try:
        with os.fdopen(fd, "wb") as out:
            yield out
            out.flush()
            # linkat publishes the open inode atomically, refusing existing names
            # (including dangling symlinks). A renamed temp cannot redirect it.
            os.link("/proc/self/fd/" + str(fd), name, dst_dir_fd=folder, follow_symlinks=True)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp, dir_fd=folder)


def _receive(server, name, size, stream):
    ext = name.rsplit(".", 1)[1].lower()
    if ext in _TEXT_LIMITS and not 0 < size <= _TEXT_LIMITS[ext][0]:
        raise ValueError(_TEXT_LIMITS[ext][1])
    decoder = codecs.getincrementaldecoder("utf-8")() if ext in _TEXT else None
    server.done, server.total = 0, size
    with _output(server.folder, name, size) as out:
        while server.done < size:
            chunk = stream.read(min(128 * 1024, size - server.done))
            if not chunk or server.remaining() <= 0:
                raise ValueError("连接中断或会话已结束")
            if not server.done and not _matches(ext, chunk):
                raise ValueError("文件格式和扩展名不匹配")
            if decoder:
                if b"\x00" in chunk:
                    raise ValueError("仅支持 UTF-8 纯文本")
                decoder.decode(chunk, final=server.done + len(chunk) == size)
            out.write(chunk)
            server.done += len(chunk)
        if server.remaining() <= 0:
            raise ValueError("会话已结束")
    server.notify("received", DEST + "/" + name)


class _Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "Inbox", ""

    def log_message(self, *args):
        pass

    def _reply(self, code, message="", *, page=False):
        self.close_connection = True
        body = _PAGE.encode() if page else json.dumps(dict(message=message, left=self.server.remaining(),
            done=self.server.done, total=self.server.total)).encode()
        self.send_response(code)
        self.send_header("Content-Type", ("text/html" if page else "application/json") + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'; "
                         "base-uri 'none'; connect-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'")
        self.end_headers()
        self.wfile.write(body)
        self._rejected = code >= 400

    def finish(self):
        # A peer may still be writing when headers are rejected. Half-close
        # first so a TCP reset does not hide a useful error from the sender.
        if getattr(self, "_rejected", False):
            with contextlib.suppress(OSError):
                self.connection.shutdown(socket.SHUT_WR)
                self.connection.settimeout(.08)
                for _ in range(4):
                    if not self.connection.recv(65536):
                        break
        super().finish()

    def _local(self):
        host = "%s:%d" % self.server.server_address
        return (self.headers.get_all("Host") == [host]
                and self.headers.get("Origin", "http://" + host) == "http://" + host
                and self.server.remaining() > 0)

    def do_GET(self):
        if self.path == "/" and self._local():
            return self._reply(200, page=True)
        self._reply(404)

    def do_POST(self):
        srv = self.server
        if (not self._local() or not secrets.compare_digest(
                self.headers.get("X-Inbox-Token", "").encode(), srv.token.encode())):
            return self._reply(403, "会话无效，请重新扫码")
        if self.path == "/progress":
            return self._reply(200)
        if self.path != "/upload":
            return self._reply(404)
        lengths = self.headers.get_all("Content-Length", [])
        if ("Transfer-Encoding" in self.headers or len(lengths) != 1
                or not re.fullmatch("[0-9]{1,10}", lengths[0]) or not 0 < int(lengths[0]) <= MAX_BYTES):
            return self._reply(413, "单个文件需大于 0 且不超过 200 MB")
        if not srv.upload.acquire(False):
            return self._reply(409, "另一台设备正在发送，请稍后再试")
        try:
            name = _name(self.headers.get("X-File-Name", ""))
            size = int(lengths[0])
            limit = _TEXT_LIMITS.get(name.rsplit(".", 1)[1].lower())
            if limit and size > limit[0]:
                return self._reply(413, limit[1])
            _receive(srv, name, size, self.rfile)
        except FileExistsError:
            return self._reply(409, "已有同名文件，请改名后再试")
        except UnicodeError:
            return self._reply(400, "文件名和纯文本需使用 UTF-8 编码")
        except ValueError as error:
            return self._reply(400, str(error))
        except OSError:
            return self._reply(500, "写入失败，请检查连接和剩余空间")
        finally:
            srv.upload.release()
        self._reply(201, "已送达")


class _Receiver(ThreadingHTTPServer):
    done = total = 0
    daemon_threads = False

    def __init__(self, address, token, deadline, folder, notify, *, subnet):
        self.folder, self.token, self.deadline, self.notify = folder, token, deadline, notify
        self.upload = threading.Lock()
        self.peers, self.lock = set(), threading.Lock()
        self.subnet = subnet
        super().__init__(address, _Handler)

    def remaining(self):
        return max(0, self.deadline - time.monotonic())

    def verify_request(self, request, client_address):
        if ipaddress.IPv4Address(client_address[0]) not in self.subnet or not self.remaining():
            return False
        with self.lock:
            if len(self.peers) >= 6:
                return False
            request.settimeout(12)
            self.peers.add(request)
        return True

    def shutdown_request(self, request):
        with self.lock:
            self.peers.discard(request)
        super().shutdown_request(request)

    def handle_error(self, request, client_address):
        pass  # Never put request information or filenames in the service log.

    def server_close(self):
        self.deadline = 0
        with self.lock:
            for peer in self.peers:
                with contextlib.suppress(OSError):
                    peer.shutdown(socket.SHUT_RDWR)
        super().server_close()


def _worker():
    def emit(kind, value=""):
        print(json.dumps([kind, value]), flush=True)

    try:
        ip, token, deadline, mode = json.loads(sys.stdin.buffer.readline())
        if os.geteuid() == 0:
            raise PermissionError()
        folder = _directory(DEST)
    except Exception:
        emit("error", "收件目录不可用，请检查 mac 用户权限")
        return
    try:
        subnet = _binding(ip, mode)
        with _Receiver((ip, PORT), token, deadline, folder, emit, subnet=subnet) as srv:
            while srv.remaining():
                readable = select.select([sys.stdin, srv], [], [], srv.remaining())[0]
                if sys.stdin in readable:  # Explicit stop or parent process exited.
                    return
                if srv in readable:
                    srv.handle_request()
        emit("expired")
    except (ImportError, OSError, ValueError):
        emit("error", "收件服务无法启动，请检查网络或端口 8892")
    finally:
        os.close(folder)


class _Session:
    def __init__(self, ip, notify, mode):
        token = secrets.token_urlsafe(24)
        self.url = f"http://{ip}:{PORT}/#{token}"
        self._stop = threading.Event()
        args = (ip, token, time.monotonic() + DURATION, notify, mode)
        threading.Thread(target=self._run, args=args, daemon=True, name="inbox").start()

    def close(self):
        self._stop.set()

    def _run(self, ip, token, deadline, notify, mode):
        proc = None
        try:
            import pwd
            account = pwd.getpwnam("mac")
            if not account.pw_uid or os.geteuid() not in (0, account.pw_uid):
                raise PermissionError()
            drop = dict(user=account.pw_uid, group=account.pw_gid, extra_groups=[]) if os.geteuid() == 0 else {}
            proc = subprocess.Popen(
                ["/usr/bin/python3", "-I", "-B", "-u", os.path.abspath(__file__), "--worker"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                cwd="/", env={"LANG": "C.UTF-8"}, umask=0o077, bufsize=0, **drop)
            proc.stdin.write((json.dumps([ip, token, deadline, mode]) + "\n").encode())
            while not self._stop.is_set():
                if not select.select([proc.stdout], [], [], .08)[0]:
                    continue
                line = proc.stdout.readline()
                if not line:
                    break
                kind, value = json.loads(line)
                if self._stop.is_set():
                    return
                if kind == "received" and value == DEST + "/" + os.path.basename(value):
                    notify(kind, value)
                elif kind in ("expired", "error"):
                    notify(kind, value)
                    return
        except (ImportError, KeyError, OSError, ValueError):
            pass
        finally:
            if proc is not None:
                proc.stdin.close()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                proc.stdout.close()
        if not self._stop.is_set():
            notify("error", "收件服务不可用，请检查 mac 用户及程序权限")


def start(ip, notify, *, mode="lan"):
    """Return a session immediately. notify(kind, value) runs on a background thread."""
    if mode not in ("lan", "wg"):
        raise ValueError("unknown network")
    return _Session(_address(ip), notify, mode)


_PAGE = r"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>收件箱 · SlintMac</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f3f5fa;color:#192744;font:15px/1.55 system-ui,sans-serif}
main{width:min(92%,520px);margin:clamp(20px,7vh,76px) auto;padding:4px}
header,.row{display:flex;align-items:center;justify-content:space-between;gap:12px}
header{padding:0 4px 19px;font-weight:650} #left{color:#3260bc;font-size:14px;font-variant-numeric:tabular-nums}
section{background:white;border-radius:30px;padding:28px 22px;box-shadow:0 10px 42px #1125500a}
h1{font-size:26px;margin:0 0 6px;letter-spacing:-.5px}p{margin:0;color:#626e87;font-size:14px}
button{width:100%;margin:23px 0 0;padding:32px 12px;border-radius:22px;border:1.5px dashed #93b7ff;
color:#185ce1;background:#eef4ff;font:inherit;cursor:pointer;transition:background .15s,transform .15s}
button:is(:hover,.over){background:#e0ebff}button:active{transform:scale(.98)}
button:disabled{opacity:.6;cursor:auto}svg{display:block;margin:0 auto 14px}
strong{display:block;font-size:18px}small{font-size:13px}footer{text-align:center;color:#68738d;font-size:12px;margin-top:18px}
.row{padding-top:18px;font-size:14px}.row span{overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.row small{flex:none;color:#266de2;max-width:62%}.row .ok{color:#13805d}.row .bad{color:#bb433e}
progress{accent-color:#2268ed;display:block;width:100%;height:6px;margin-top:6px}
</style>
<main>
<header>SlintMac <span id="left">正在连接…</span></header>
<section>
<h1>收件箱</h1>
<p id="hint">图片、音视频或 TXT，每个文件最多 200 MB。歌词和封面请与歌曲同名，LRC 需为 UTF-8，最多 128 KB。JS 音源脚本需为 UTF-8，最多 512 KiB。上传后请在「音乐」中手动导入。</p>
<input type="file" multiple hidden id="files" accept="image/*,audio/*,video/*,.txt,.lrc,.js">
<button id="drop" disabled>
<svg viewBox="0 0 60 60" width="56" height="56" fill="none" aria-hidden="true"><circle cx="30" cy="30" r="30" fill="#216df5"/>
<path d="M30 38V16m-9 9 9-9 9 9M16 36v4q0 4 4 4h20q4 0 4-4v-4" stroke="#fff" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/></svg>
<strong>选择文件</strong><small>也可以把文件拖到这里</small>
</button>
<div id="list" aria-live="polite"></div>
</section>
<footer>文件保存在盒子的 Downloads / Inbox<br>仅在可信网络中使用，局域网 HTTP 传输未加密。</footer>
</main>
<script>
const $ = id => document.getElementById(id);
const token = location.hash.slice(1), headers = {'X-Inbox-Token':token};
let until=0, busy=false, current=null, queue=[], closed=false;
function stop(message){
  closed=true; $('left').textContent='已断开'; $('hint').textContent=message; $('drop').disabled=true;
}
function tick(){
  if(closed || !until) return;
  const s=Math.max(0,Math.ceil((until-Date.now())/1000));
  if(!s) return stop('传送已结束，请重新扫描盒子上的二维码。');
  $('left').textContent='还剩 '+Math.floor(s/60)+':'+String(s%60).padStart(2,'0');
}
async function status(){
  if(closed || (until && !current)) return;
  const job=current;
  try{
    const res=await fetch('/progress',{method:'POST',headers});
    if(!res.ok) return stop('链接已失效，请重新扫码。');
    const data=await res.json();
    until=Date.now()+data.left*1000;
    if(!closed) $('drop').disabled=false;
    tick();
    if(job && current===job && data.total===job.file.size){
      job.bar.value=Math.min(data.done/data.total,.99);
      job.msg.textContent=Math.floor(job.bar.value*100)+'%';
    }
  }catch(e){if(!until) stop('暂时无法连接，请检查网络后刷新页面。')}
}
function add(files){
  if(closed || !until) return;
  for(const file of files){
    const row=document.createElement('div'), label=document.createElement('span'),
          msg=document.createElement('small'), bar=document.createElement('progress');
    label.textContent=file.name; msg.textContent='等待中'; row.className='row'; bar.value=0;
    row.append(label,msg); $('list').append(row,bar); queue.push({file,msg,bar});
  }
  send();
}
async function send(){
  if(busy) return;
  busy=true;
  while(queue.length){
    current=queue.shift();
    const {file,msg,bar}=current;
    try{
      if(closed) throw Error('已断开');
      if(!file.size || file.size>200*1024*1024) throw Error('文件为空或超过 200 MB');
      if(/\.lrc$/i.test(file.name) && file.size>128*1024) throw Error('LRC 歌词文件不能超过 128 KB');
      if(/\.js$/i.test(file.name) && file.size>512*1024) throw Error('JS 音源脚本不能超过 512 KiB');
      if(!/\.(__EXTENSIONS__)$/i.test(file.name)) throw Error('暂不支持此格式');
      msg.textContent='发送中';
      const res=await fetch('/upload',{method:'POST',headers:{...headers,'X-File-Name':encodeURIComponent(file.name)},body:file});
      const data=await res.json();
      if(!res.ok) throw Error(data.message || '请重试');
      msg.textContent='✓ 已送达';msg.className='ok';
    }catch(e){msg.textContent=e instanceof TypeError?'传送中断，请检查连接':e.message;msg.className='bad'}
    bar.remove();current=null;
  }
  busy=false;
}
$('drop').onclick=()=>$('files').click();
$('files').onchange=e=>{add(e.target.files);e.target.value=''};
window.ondragover=e=>{e.preventDefault();$('drop').classList.add('over')};
window.ondragleave=()=>$('drop').classList.remove('over');
window.ondrop=e=>{e.preventDefault();window.ondragleave();add(e.dataTransfer.files)};
status();setInterval(status,650);setInterval(tick,500);
</script></html>""".replace("__EXTENSIONS__", "|".join(sorted(_TYPES)))

if __name__ == "__main__" and sys.argv[1:] == ["--worker"]:
    _worker()
