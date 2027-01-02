"""Bounded, disposable LX worker. No Python API or filesystem is exposed to JS."""
import base64
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import select
import subprocess
import threading
import time
from urllib.parse import urljoin

import music_library as lib
from lx_store import MAX_CODE, _label

ENGINE = Path("/opt/slint-lx-quickjs-0.18.0.2/_quickjs.abi3.so")
_LIMIT = threading.BoundedSemaphore(2)
_PLATFORMS = ("local", "kw", "kg", "tx", "wy", "mg")
_BAD = "脚本未通过验证，请检查 LX 接口和脚本版本"
_TIME = "脚本运行超时，已停止"
_LAUNCH = "脚本隔离环境不可用"
_cache_lock = threading.Lock()
_last = (None,{})
_NET_MAX = 1 << 20
_AES = re.compile(r"^aes-(?:128|192|256)-(?:cbc|ecb|ctr|cfb|ofb)$")
_SKIP_HEADERS = frozenset(("host","connection","content-length","transfer-encoding",
                           "accept-encoding","trailer","upgrade","te",
                           "proxy-authorization","proxy-connection"))


def _aes(spec):
    try:
        if not isinstance(spec,dict):
            raise ValueError
        mode, data, key, iv = spec.get("mode"), spec.get("data"), spec.get("key"), spec.get("iv")
        if (not isinstance(mode,str) or not _AES.match(mode) or not isinstance(data,str)
                or not isinstance(key,str) or not isinstance(iv,str)):
            raise ValueError
        if len(data) > 4 << 20 or len(key) > 4096 or len(iv) > 4096:
            raise ValueError
        block = base64.b64decode(data, validate=True)
        k = base64.b64decode(key, validate=True)
        v = base64.b64decode(iv, validate=True) if iv else b""
        if not mode.endswith("-ecb") and not v:
            raise ValueError
        args = ["/usr/bin/openssl","enc","-"+mode,"-K",k.hex()]
        if v:
            args += ["-iv", v.hex()]
        done = subprocess.run(args, input=block, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=3)
        if done.returncode:
            raise ValueError
        return {"ok":True,"data":base64.b64encode(done.stdout).decode("ascii")}
    except Exception:
        return {"ok":False}


def _net_call(url, spec, cancelled, until):
    """One script-initiated HTTP request. Public HTTP(S) and LAN only; no loopback."""
    try:
        if not isinstance(url,str) or len(url) > 8192 or not isinstance(spec,dict):
            raise ValueError
        method = str(spec.get("method") or "GET").upper()
        if method not in ("GET","POST"):
            raise ValueError
        headers = {}
        raw = spec.get("headers")
        if isinstance(raw,dict):
            if len(raw) > 32:
                raise ValueError
            for name, value in raw.items():
                if not isinstance(name,str) or not isinstance(value,(str,int,float)):
                    continue
                if not re.fullmatch(r"[A-Za-z0-9!#$&'*+.^_`|~-]{1,64}", name):
                    raise ValueError
                value = str(value)
                if len(value) > 4096 or any(c in value for c in "\r\n\0"):
                    raise ValueError
                if name.lower() not in _SKIP_HEADERS:
                    headers[name] = value
        body = None
        if "body64" in spec:
            if not isinstance(spec["body64"],str) or len(spec["body64"]) > 3_000_000:
                raise ValueError
            body = base64.b64decode(spec["body64"], validate=True)
        elif "body" in spec:
            if not isinstance(spec["body"],str) or len(spec["body"]) > 2_000_000:
                raise ValueError
            body = spec["body"].encode("utf-8")
        if body is not None and len(body) > 1 << 20:
            raise ValueError
        timeout = spec.get("timeout",60000)
        if type(timeout) is not int or not 1 <= timeout <= 60000:
            raise ValueError
        request_until = min(until, time.monotonic() + timeout/1000)
        p = lib.web_url(url)
        for _ in range(4):
            left = request_until - time.monotonic()
            if left <= 0:
                raise ValueError
            with lib._response(p, "", cancelled, request_until, allow_http_public=True,
                    method=method, headers=headers, body=body,
                    timeout=min(6.0, max(.2, left))) as (r, _ip):
                if r.status in (301,302,303,307,308):
                    location = r.getheader("Location","")
                    if not location or len(location) > 4096:
                        raise ValueError
                    p = lib.web_url(urljoin(p.geturl(), location))
                    if r.status == 303:
                        method, body = "GET", None
                    continue
                status, reason = r.status, r.reason or ""
                response_headers = {}
                for k,v in r.getheaders():
                    if isinstance(k,str) and len(response_headers) < 64:
                        response_headers[k.lower()] = str(v)[:4096]
                encoding = (r.getheader("Content-Encoding") or "").strip().lower()
                data = bytearray()
                while True:
                    lib._check(cancelled, request_until)
                    chunk = r.read1(min(65536, _NET_MAX + 1 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data) > _NET_MAX:
                        raise ValueError
                data = bytes(data)
                if encoding in ("gzip","x-gzip","deflate"):
                    import zlib
                    try:
                        if encoding == "deflate":
                            try:
                                data = zlib.decompress(data)
                            except zlib.error:
                                data = zlib.decompress(data, -zlib.MAX_WBITS)
                        else:
                            data = zlib.decompress(data, 47)
                    except zlib.error:
                        raise ValueError from None
                    if len(data) > _NET_MAX:
                        raise ValueError
                ct = response_headers.get("content-type","")
                charset = "utf-8"
                m = re.search(r"(?i)charset=([\w.-]{1,24})", ct)
                if m:
                    try:
                        "".encode(m[1])
                        charset = m[1]
                    except LookupError:
                        pass
                text = data.decode(charset, "replace")
                body_value = text
                try:
                    body_value = json.loads(text)
                except ValueError:
                    pass
                return {"ok":True,"status":status,"statusText":reason,"headers":response_headers,
                        "bytes":len(data),"raw":base64.b64encode(data).decode("ascii"),
                        "body":body_value}
        raise ValueError
    except Exception:
        return {"ok":False,"error":"request failed"}


def _remember(code,sources):
    global _last
    if not isinstance(sources,dict):
        return {}
    actions = {}
    for key in _PLATFORMS:
        entry = sources.get(key)
        if not isinstance(entry,dict) or not isinstance(entry.get("actions"),list):
            continue
        allowed = ("musicUrl","lyric","pic") if key=="local" else ("musicUrl",)
        supported = tuple(a for a in allowed if a in entry["actions"])
        if supported:
            actions[key] = supported
    if actions:
        with _cache_lock:
            _last = (hashlib.sha256(code.encode()).digest(),actions)
    return actions


def actions_for(code,platform):
    """None means not initialized here. An empty tuple means unsupported."""
    with _cache_lock:
        digest,actions = _last
    if digest and hashlib.sha256(code.encode()).digest()==digest:
        return actions.get(platform,())


class ScriptError(ValueError):
    pass


def header(code):
    if (not isinstance(code, str) or not code or len(code) > MAX_CODE
            or len(code.encode()) > MAX_CODE or "\0" in code):
        raise ScriptError("请使用 512 KiB 以内的 UTF-8 脚本")
    # Both JSDoc and preservation comments carry LX metadata. Leave the
    # original script intact for currentScriptInfo.rawScript.
    found = re.match(r"\s*/\*[*!](.*?)\*/", code.lstrip("\ufeff")[:16384], re.S)
    if not found:
        raise ScriptError("缺少 LX 脚本头部说明")
    values = dict(re.findall(r"(?m)^[ \t*]*@(name|description|author|version|homepage)[ \t]+([^\r\n]+)",
                             found[1]))
    info = {k: values.get(k,"").strip()[:1024] for k in
            ("name","description","author","version","homepage")}
    if not _label(info["name"],64):
        raise ScriptError("脚本缺少 @name")
    return info


@lru_cache(1)
def _runtime():
    return (Path(__file__).with_name("lx_guest.py").read_text("utf8"),
            Path(__file__).with_name("lx_api.js").read_text("utf8"))


def _message(data):
    return (json.dumps(data, separators=(",",":"), ensure_ascii=False)+"\n").encode()


def _exchange(proc, packet, library, cancelled, network=False):
    # LX desktop allows 20 s for one musicUrl callback. Library metadata keeps
    # its shorter bound because it never leaves the connected server.
    deadline = time.monotonic() + (20.0 if network else 5.5 if library else 2.8)
    rd, wr = proc.stdout.fileno(), proc.stdin.fileno()
    os.set_blocking(wr,False)
    outgoing = memoryview(_message(packet))
    incoming = bytearray()
    requests = 0
    denied = False
    net_failed = False
    while True:
        if cancelled():
            raise ScriptError("已取消")
        if time.monotonic() > deadline:
            raise ScriptError(_TIME)
        reading, writing, _ = select.select([rd], [wr] if outgoing else [], [], .06)
        if writing:
            outgoing = outgoing[os.write(wr, outgoing[:16384]):]
        if not reading:
            continue
        data = os.read(rd,65536)
        if not data:
            raise ScriptError(_BAD)
        incoming.extend(data)
        if len(incoming) > 4500000:
            raise ScriptError(_BAD)
        if not incoming.endswith(b"\n"):
            continue
        msg = json.loads(incoming)
        incoming.clear()
        if not isinstance(msg,dict):
            raise ScriptError(_BAD)
        if isinstance(msg.get("reply"),dict):
            return dict(msg["reply"],blocked=denied,net_failed=net_failed)
        if "aes" in msg:
            if outgoing:
                raise ScriptError(_BAD)
            outgoing = memoryview(_message(_aes(msg["aes"])))
            continue
        url = msg.get("get")
        requests += 1
        limit = 12 if network else 4
        if requests > limit or not isinstance(url,str) or len(url)>8192 or outgoing:
            raise ScriptError(_BAD)
        options = msg.get("req") if isinstance(msg.get("req"),dict) else {}
        timeout = options.get("timeout",msg.get("timeout",60000))
        if type(timeout) is not int or not 1<=timeout<=60000:
            raise ScriptError(_BAD)
        until = min(deadline,time.monotonic()+timeout/1000)
        if network:
            response = _net_call(url, options, cancelled, until)
            if not response.get("ok"):
                net_failed = True
        else:
            response = {"ok":False}
            if library is not None and requests <= 2:
                # This binding is supplied by the trusted playlist loader. Scripts
                # cannot set the origin, resolved address, method, headers or cookies.
                try:
                    def stale():
                        return cancelled() or time.monotonic() > until
                    reader = getattr(library, "metadata", None)
                    if reader is None:
                        body = lib.metadata(url, library_url=library.url,
                                            pinned=library._ip, cancelled=stale)
                    else:
                        # A bound directory has a narrower policy than a standalone
                        # playlist. Only the trusted host supplies this callback.
                        body = reader(url, stale)
                    if not stale():
                        response = {"ok":True,"body":body}
                except lib.LibraryError:
                    pass
            denied |= not response["ok"]
        outgoing = memoryview(_message(response))


def run(code, request=None, library=None, cancelled=lambda:False, network=False):
    if cancelled():
        raise ScriptError("已取消")
    meta = header(code)
    original = code
    if not ENGINE.is_file() or not hasattr(os,"getuid") or os.getuid()!=0:
        raise ScriptError(_LAUNCH)
    if not _LIMIT.acquire(blocking=False):
        raise ScriptError("脚本繁忙，请稍后重试")
    try:
        worker, api = _runtime()
        cmd = ["/usr/bin/unshare","--net","--",
               "/usr/bin/setpriv","--reuid=nobody","--regid=nogroup","--clear-groups",
               "--bounding-set=-all","--no-new-privs","--pdeathsig","KILL",
               "/usr/bin/prlimit","--as=134217728","--cpu=2","--core=0","--nofile=32",
               "--fsize=0","--","/usr/bin/python3","-I","-S","-B","-c",worker]
        # @library is a host-side declaration. Avoid exposing its private
        # address to JS through currentScriptInfo.rawScript or source text.
        if "@library" in code:
            heading, marker, script = code.partition("*/")
            heading = re.sub(r"(?m)^([ \t*]*@library[ \t]+)\S+", r"\1[private]", heading)
            code = heading + marker + script
        packet = {"code":code,"api":api,"meta":meta,"request":request}
        with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,bufsize=0,close_fds=True,cwd="/",
                env={"LANG":"C.UTF-8","PATH":"/usr/bin:/bin","HOME":"/nonexistent"}) as proc:
            try:
                obj = _exchange(proc, packet, library if request and not network else None,
                                cancelled, network and bool(request))
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=.6)
        if obj.get("error") == "incomplete":
            raise ScriptError("脚本未注册完整的 LX 初始化和请求事件")
        platforms = list(_remember(original,obj.get("sources")))
        if request:
            if "result" not in obj:
                if obj.get("blocked"):
                    raise ScriptError("音源请求超出已连接曲库的访问范围")
                if obj.get("error")=="action":
                    raise ScriptError("音源没有注册此平台的处理方法")
                if obj.get("net_failed"):
                    raise ScriptError("无法连接音源服务，请检查网络后重试")
                if obj.get("error")=="rejected":
                    raise ScriptError("音源解析失败，可能暂无可用地址")
                raise ScriptError("此脚本不能处理当前曲目")
            return obj["result"]
        sources = obj.get("sources")
        if not isinstance(sources,dict):
            raise ScriptError(_BAD)
        if not platforms:
            raise ScriptError("脚本未声明支持的 LX 音乐平台")
        return dict(name=_label(meta["name"],64), author=_label(meta["author"],64),
                    version=_label(meta["version"],32), description=_label(meta["description"],240),
                    platforms=platforms)
    except ScriptError:
        raise
    except (OSError,RuntimeError,ValueError,TypeError,OverflowError,subprocess.SubprocessError):
        raise ScriptError(_BAD) from None
    finally:
        _LIMIT.release()

