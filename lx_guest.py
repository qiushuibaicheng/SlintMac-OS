"""Run via lx_host only. All input, including the script, arrives after lockdown."""
import base64
import ctypes as c
import hashlib
import json
import os
import sys
import time
import zlib


def lockdown():
    if os.getuid() == 0 or os.getgid() == 0 or os.getgroups():
        raise RuntimeError
    sec = c.CDLL("libseccomp.so.2")
    ptr, arg = c.c_void_p, c.c_uint32
    sec.seccomp_init.argtypes, sec.seccomp_init.restype = [arg], ptr
    sec.seccomp_rule_add.argtypes = [ptr, arg, c.c_int, arg]
    sec.seccomp_syscall_resolve_name.argtypes = [c.c_char_p]
    sec.seccomp_load.argtypes = [ptr]
    sec.seccomp_release.argtypes = [ptr]
    ctx = sec.seccomp_init(0x00050001)  # default EPERM, no open, socket, exec, clone or ptrace
    if not ctx:
        raise RuntimeError
    try:
        for name in ("read write close fstat lseek brk mmap munmap mremap madvise "
                     "clock_gettime clock_nanosleep nanosleep getrusage getrandom "
                     "rt_sigaction rt_sigprocmask rt_sigreturn sigaltstack futex "
                     "getpid gettid exit exit_group restart_syscall").split():
            nr = sec.seccomp_syscall_resolve_name(name.encode())
            if nr >= 0 and sec.seccomp_rule_add(ctx, 0x7fff0000, nr, 0):
                raise RuntimeError
        if sec.seccomp_load(ctx):
            raise RuntimeError
    finally:
        sec.seccomp_release(ctx)
    try:
        fd = os.open("/dev/null", os.O_RDONLY)
    except PermissionError:
        return
    os.close(fd)
    raise RuntimeError


def emit(**msg):
    sys.stdout.write(json.dumps(msg, ensure_ascii=True, separators=(',', ':')) + "\n")
    sys.stdout.flush()


def read(limit):
    line = sys.stdin.buffer.readline(limit+1)
    if not line or len(line) > limit:
        raise ValueError
    return json.loads(line)


def raw(value):
    if len(value) > 350000:
        raise ValueError
    return base64.b64decode(value, validate=True)


def b64(value):
    if len(value) > 262144:
        raise ValueError
    return base64.b64encode(value).decode("ascii")


def convert(value, encode):
    return b64(value.encode("utf8")) if encode else raw(value).decode("utf8", "replace")


def compress(value, encode):
    data = raw(value)
    if encode:
        return b64(zlib.compress(data))
    dec = zlib.decompressobj()
    data = dec.decompress(data, 262145)
    if not dec.eof:
        raise ValueError
    return b64(data)


def random(size):
    if type(size) is not int or not 0 <= size <= 1024:
        raise ValueError
    return b64(os.urandom(size))


def exchange(url, spec='{}'):
    if not isinstance(url,str) or len(url) > 4096:
        return '{"ok":false}'
    try:
        opts = json.loads(spec) if isinstance(spec,str) else {}
        if not isinstance(opts,dict):
            raise ValueError
    except ValueError:
        return '{"ok":false}'
    if len(spec) > 16384:
        return '{"ok":false}'
    request = {k:opts[k] for k in ("method","headers","body","body64","timeout") if k in opts}
    emit(get=url,req=request)
    return json.dumps(read(4 << 20), ensure_ascii=True)


def aes_call(spec):
    if not isinstance(spec,str) or len(spec) > 16384:
        return '{"ok":false}'
    try:
        opts = json.loads(spec)
        if not isinstance(opts,dict):
            raise ValueError
    except ValueError:
        return '{"ok":false}'
    emit(aes=opts)
    return json.dumps(read(65536), ensure_ascii=True)


def run():
    sys.path.insert(0, "/opt/slint-lx-quickjs-0.18.0.2")
    import _quickjs
    ctx = _quickjs.Context()
    ctx.set_memory_limit(24 << 20)
    ctx.set_max_stack_size(512 << 10)
    callbacks = (exchange, convert, compress,
                 lambda s: hashlib.md5(raw(s),usedforsecurity=False).hexdigest(), random, aes_call)
    for i, fn in enumerate(callbacks):
        ctx.add_callable("_cb"+str(i), fn)
    # Fail closed before any untrusted input is read.
    lockdown()
    args = read(4 << 20)
    meta = args["meta"]
    meta["rawScript"] = args["code"]
    ctx.set("_meta", json.dumps(meta, ensure_ascii=True))
    poll = ctx.eval(args["api"] + "(JSON.parse(_meta),_cb0,_cb1,_cb2,_cb3,_cb4,_cb5)")
    ctx.eval("delete globalThis._meta;for(let i=0;i<6;i++)delete globalThis['_cb'+i]")
    ctx.eval(args["code"])
    pending = None
    request = args["request"]
    interfaces = None
    for _ in range(200):
        for i in range(256):
            if not ctx.execute_pending_job():
                break
        else:
            raise ValueError
        result = poll(pending)
        pending = None
        if not isinstance(result, str) or len(result) > 150000:
            raise ValueError
        obj = json.loads(result)
        if "wait" in obj:
            time.sleep(min(max(0,float(obj["wait"])), 1500)/1000)
        elif request and "sources" in obj:
            interfaces = obj["sources"]
            if request.pop("autoQuality",False):
                entry = interfaces.get(request["source"],{})
                offered = entry.get("qualitys",[])
                song = request["info"]["musicInfo"]
                available = song.get("meta",{}).get("_qualitys",{})
                if not isinstance(offered,list):
                    raise ValueError
                best = next((q for q in ("flac24bit","flac","320k","128k")
                    if q in available and q in offered), None)
                if best is None:
                    best = next((q for q in ("320k","128k","flac","flac24bit") if q in offered), None)
                request["info"]["type"] = best or "128k"
            pending = json.dumps(request, ensure_ascii=True)
            request = None
        else:
            if interfaces is not None:
                obj["sources"] = interfaces
            emit(reply=obj)
            return
    raise ValueError


if __name__ == "__main__":
    try:
        run()
    except BaseException:
        emit(reply={"error":"runtime"})

