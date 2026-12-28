"""Read-only Inbox previews. The privileged caller never opens the supplied path."""
import codecs
import os
from pathlib import Path
import stat
import subprocess
import sys
import unicodedata


WIDTH, HEIGHT = 1280, 800
SIZE = WIDTH * HEIGHT * 4
IMAGE_LIMIT = 16 * 1024 * 1024
TEXT_LIMIT = 32768
TYPES = {"photos": (".jpg", ".jpeg", ".png"), "editor": (".txt",)}
ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": "/nonexistent", "OPENBLAS_NUM_THREADS": "1"}


def _name(kind, path, inbox):
    raw = os.fspath(path)
    file = Path(raw)
    name = file.name
    if (not file.is_absolute() or file.parent != inbox or raw != str(file)
            or name.startswith(".") or ".." in name or len(name.encode()) > 240
            or any(c in "/\\:" or unicodedata.category(c).startswith("C") for c in name)
            or file.suffix.lower() not in TYPES.get(kind, ())):
        raise ValueError
    return name


def preview(kind, path):
    import native_session
    try:
        name = _name(kind, path, native_session.INBOX)
    except (TypeError, ValueError, OSError):
        return "仅支持收件箱内的 JPG、PNG 图片和 TXT 文本", None
    command = ["/usr/bin/setpriv", "--reuid=mac", "--regid=mac", "--clear-groups",
               "--no-new-privs", "--bounding-set=-all", "--pdeathsig", "KILL",
               "/usr/bin/python3", "-I", "-S", str(Path(__file__).resolve()), "--worker", kind]
    try:
        result = subprocess.run(command, cwd="/", env=ENV, input=name.encode("utf-8"),
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=7)
        if result.returncode == 0:
            if kind == "photos" and len(result.stdout) == SIZE:
                return "", memoryview(result.stdout).cast("B", shape=(HEIGHT, WIDTH, 4))
            if kind == "editor" and 0 < len(result.stdout) <= TEXT_LIMIT:
                return result.stdout.decode("utf-8"), None
    except subprocess.TimeoutExpired:
        return "预览超时，请换一个较小的文件", None
    except (OSError, UnicodeError, subprocess.SubprocessError):
        pass
    return ("无法预览，请检查图片格式与大小（最大 16 MB）" if kind == "photos"
            else "无法预览，请使用 UTF-8 编码的 TXT 文件"), None


def _read(inbox, name, uid, kind):
    # Pin every directory with openat. Replacing the filename or an ancestor
    # cannot redirect an already-open descriptor, even during concurrent writes.
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    folder = os.open("/", flags)
    try:
        for component in inbox.parts[1:]:
            child = os.open(component, flags, dir_fd=folder)
            os.close(folder)
            folder = child
            info = os.fstat(folder)
            if info.st_uid not in (0, uid) or info.st_mode & 0o022:
                raise PermissionError
        if info.st_uid != uid:
            raise PermissionError
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY, dir_fd=folder)
    finally:
        os.close(folder)
    with os.fdopen(fd, "rb", buffering=0) as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != uid
                or info.st_mode & 0o022 or info.st_size > (IMAGE_LIMIT if kind == "photos" else 200 << 20)):
            raise PermissionError
        data = stream.read((IMAGE_LIMIT if kind == "photos" else TEXT_LIMIT) + 1)
        after = os.fstat(fd)
        if (info.st_ctime_ns, info.st_size) != (after.st_ctime_ns, after.st_size):
            raise ValueError
        return data


def _text(data):
    more = len(data) > TEXT_LIMIT
    text = codecs.getincrementaldecoder("utf-8-sig")().decode(data[:TEXT_LIMIT], final=not more)
    if "\0" in text:
        raise ValueError
    lines = text.splitlines()
    body = "\n".join(lines[:120])[:5000]
    body = "".join(c for c in body if c in "\n\t" or not unicodedata.category(c).startswith("C"))
    if more or len(lines) > 120 or len(text) > 5000:
        body += "\n…（仅显示部分内容）"
    return (body or "空白文本").encode("utf-8")


def _image(name, data):
    png = name.lower().endswith(".png")
    signature = b"\x89PNG\r\n\x1a\n" if png else b"\xff\xd8\xff"
    if len(data) > IMAGE_LIMIT or not data.startswith(signature):
        raise ValueError
    command = [
        "/usr/bin/ffmpeg", "-nostdin", "-loglevel", "error", "-max_alloc", "134217728",
        "-max_pixels", "25000000", "-threads", "1", "-protocol_whitelist", "pipe",
        "-f", "image2pipe", "-c:v", "png" if png else "mjpeg", "-i", "pipe:0",
        "-an", "-sn", "-dn", "-filter_threads", "1", "-frames:v", "1",
        "-vf", f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease:flags=fast_bilinear,"
               f"format=rgba,pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2:color=black@0",
        "-threads", "1", "-pix_fmt", "rgba", "-f", "rawvideo", "pipe:1",
    ]
    pixels = subprocess.run(command, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=5, check=True, env=ENV).stdout
    if len(pixels) != SIZE:
        raise ValueError
    return pixels


def _worker(kind):
    import pwd
    import resource
    user = pwd.getpwnam("mac")
    if (not user.pw_uid or not user.pw_gid or os.getresuid() != (user.pw_uid,) * 3
            or os.getresgid() != (user.pw_gid,) * 3 or os.getgroups()):
        raise PermissionError
    for key, limit in ((resource.RLIMIT_AS, 1024 << 20), (resource.RLIMIT_CPU, 4),
                       (resource.RLIMIT_CORE, 0), (resource.RLIMIT_NOFILE, 64)):
        resource.setrlimit(key, (limit, limit))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import native_session
    inbox = native_session.INBOX
    name = sys.stdin.buffer.read(241).decode("utf-8")
    if _name(kind, inbox / name, inbox) != name:
        raise ValueError
    data = _read(inbox, name, user.pw_uid, kind)
    sys.stdout.buffer.write(_image(name, data) if kind == "photos" else _text(data))


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--worker" or sys.argv[2] not in TYPES:
        sys.exit(2)
    try:
        _worker(sys.argv[2])
    except Exception:
        sys.exit(1)
