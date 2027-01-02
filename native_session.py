"""One short-lived X11 desktop shared by the native apps. No GTK import here."""
from contextlib import contextmanager
from pathlib import Path
import configparser
import os
import secrets
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parent
HOME = Path("/home/mac")
PROFILE = HOME / ".slint-native"
INBOX = HOME / "Downloads" / "Inbox"
XAUTHORITY = Path("/run/slint-os/native.Xauthority")
SYSTEM_PATH = "/usr/bin:/bin:/usr/local/bin:/snap/bin"
APPLICATIONS = Path("/usr/share/applications")
# Only these installed programs may be started. Never run a desktop file's Exec
# string or pass an arbitrary command from the UI, HTTP endpoints or inbox.
PROGRAMS = {
    "browser": ("chromium", "chromium-browser"),
    "files": ("thunar",),
    "editor": ("mousepad",),
    "photos": ("ristretto",),
    "music": ("audacious",),
    "video": ("celluloid",),
}
APP_IDS = tuple(PROGRAMS)
DESKTOP_NAMES = {
    "browser": ("chromium", "chromium-browser"),
    "files": ("thunar", "org.xfce.Thunar"),
    "editor": ("org.xfce.mousepad", "mousepad"),
    "photos": ("org.xfce.ristretto", "ristretto"),
    "music": ("audacious",),
    "video": ("io.github.celluloid_player.Celluloid", "celluloid"),
}


def _program(app_id):
    if app_id not in APP_IDS:
        raise ValueError("不支持的应用")
    # Some minimal images have the binaries without desktop menus.
    for name in DESKTOP_NAMES[app_id]:
        entry = APPLICATIONS / (name + ".desktop")
        if not entry.is_file():
            continue
        data = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            data.read(entry, encoding="utf-8")
            check = data.get("Desktop Entry", "TryExec", fallback="")
            if check and not shutil.which(check, path=SYSTEM_PATH):
                return None
        except (configparser.Error, UnicodeError):
            pass
        break
    for name in PROGRAMS[app_id]:
        program = shutil.which(name, path=SYSTEM_PATH)
        if program:
            return program
    return None


def available_apps():
    return tuple(name for name in APP_IDS if _program(name))


def validate_path(app_id, path):
    if app_id not in APP_IDS:
        raise ValueError("不支持的应用")
    if path is None or path == "":
        return None
    file = Path(path)
    if app_id == "browser" or file.parent != INBOX or not file.is_absolute():
        raise ValueError("只允许打开收件箱中的文件")
    try:
        if file.resolve(strict=True) != file or not file.is_file():
            raise ValueError("文件无效")
    except (OSError, RuntimeError) as exc:
        raise ValueError("文件不可用") from exc
    return file


def app_command(app_id, path=None):
    file = validate_path(app_id, path)
    program = _program(app_id)
    if not program:
        raise FileNotFoundError(app_id)
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    use_alsa = runtime and os.environ.get("ALSA_CONFIG_PATH") == str(Path(runtime) / "asound.conf")
    if app_id == "browser":
        return [program, "--user-data-dir=" + str(PROFILE / "chromium"),
                "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--disable-sync", "--lang=zh-CN",
                "--force-device-scale-factor=1.7", "--touch-events=enabled",
                *(["--alsa-output-device=default"] if use_alsa else []),
                (ROOT / "start.html").as_uri()]
    if app_id == "files":
        return [program, str(INBOX)]
    cmd = [program]
    if app_id == "video" and use_alsa:
        cmd.append("--mpv-ao=alsa")
    if file is not None:
        cmd.append(str(file))
    return cmd


def identify_app(wm_class):
    for component in wm_class or ():
        name = str(component).lower()
        for app_id, programs in PROGRAMS.items():
            if any(program in name for program in programs):
                return app_id
    return None


def session_finished(now, empty_since, launches, seen_window):
    """Don't exit during cold starts or the gap between a dialog and a window."""
    if empty_since is None:
        return False
    if any(deadline > now for deadline in launches.values()):
        return False
    return not seen_window or now - empty_since >= 0.85


def prepare_profile():
    """Run only *after* dropping privileges. Leave mac's normal desktop alone."""
    if os.geteuid() == 0:
        raise PermissionError("Native apps must run as a normal user")
    config = PROFILE / ".config"
    gtk = config / "gtk-3.0"
    gtk.mkdir(mode=0o700, parents=True, exist_ok=True)
    INBOX.mkdir(parents=True, exist_ok=True)
    locations = (("DOWNLOAD", "Downloads"), ("DOCUMENTS", "Documents"),
                 ("PICTURES", "Pictures"), ("MUSIC", "Music"), ("VIDEOS", "Videos"))
    for _, name in locations:
        (HOME / name).mkdir(exist_ok=True)
    dirs = config / "user-dirs.dirs"
    if not dirs.exists():
        dirs.write_text("".join(f'XDG_{key}_DIR="{HOME / name}"\n'
                                for key, name in locations), encoding="utf-8")
    bookmarks = gtk / "bookmarks"
    if not bookmarks.exists():
        names = ("下载", "文档", "图片", "音乐", "视频")
        bookmarks.write_text(f"{INBOX.as_uri()} 收件箱\n" + "".join(
            f"{(HOME / name).as_uri()} {title}\n" for (_, name), title in zip(locations, names)
        ), encoding="utf-8")


def _prepare_audio(runtime, uid, gid):
    # The launcher still owns the private directory. Never put the device
    # address in argv, a shell fragment, or a persistent desktop profile.
    from bt_audio import alsa_config
    config = alsa_config()
    if not config:
        return
    path = runtime / "asound.conf"
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(config)
    os.chown(path, uid, gid)


@contextmanager
def _credentials(uid, gid):
    # /run/slint-os is root-only. Xorg and the phone service use this file,
    # while X clients get a separate copy in a short-lived 0700 directory.
    if (XAUTHORITY.parent.stat().st_uid != 0
            or XAUTHORITY.parent.stat().st_mode & 0o077):
        raise PermissionError("Unsafe session directory")
    with tempfile.TemporaryDirectory(dir="/run", prefix="slint-native-") as temp:
        runtime = Path(temp)
        XAUTHORITY.unlink(missing_ok=True)
        try:
            XAUTHORITY.touch(mode=0o600, exist_ok=False)
            subprocess.run(["/usr/bin/xauth", "-f", str(XAUTHORITY), "-q"],
                           input=f"add :0 MIT-MAGIC-COOKIE-1 {secrets.token_hex(16)}\n",
                           text=True, check=True, timeout=4,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if not XAUTHORITY.stat().st_size:
                raise RuntimeError("X11 授权初始化失败")
            auth = runtime / "Xauthority"
            shutil.copyfile(XAUTHORITY, auth)
            auth.chmod(0o600)
            os.chown(auth, uid, gid)
            _prepare_audio(runtime, uid, gid)
            os.chown(runtime, uid, gid)
            yield runtime
        finally:
            XAUTHORITY.unlink(missing_ok=True)


def run_app(app_id, path=None):
    """Blocking entry point for the Slint launcher, called after Slint exits."""
    file = validate_path(app_id, path)
    if not _program(app_id):
        raise FileNotFoundError(app_id)
    import grp
    import pwd
    user = pwd.getpwnam("mac")
    if user.pw_uid == 0 or user.pw_gid == 0:
        raise PermissionError("Invalid desktop account")
    # Grant the DRM render nodes only to this setpriv session. No group
    # membership is written to the account, and sudo is never inherited.
    groups = [str(g.gr_gid) for g in grp.getgrall() if g.gr_gid > 0 and (
        g.gr_name == "render" or (g.gr_name in {"audio", "video"} and user.pw_name in g.gr_mem))]
    with _credentials(user.pw_uid, user.pw_gid) as runtime:
        env = {"PATH": "/usr/sbin:/sbin:" + SYSTEM_PATH, "HOME": "/root",
               "LANG": "zh_CN.UTF-8", "XAUTHORITY": str(XAUTHORITY), "NATIVE_RUN": str(runtime),
               "NATIVE_UID": str(user.pw_uid), "NATIVE_GID": str(user.pw_gid),
               "NATIVE_GROUPS": ",".join(groups)}
        argv = ["/usr/bin/xinit", str(ROOT / "native_xsession.sh"), app_id]
        if file:
            argv.append(str(file))
        argv += ["--", ":0", "vt1", "-nocursor", "-config",
                 str(ROOT / "native-xorg.conf"), "-nolisten", "tcp",
                 "-auth", str(XAUTHORITY)]
        return subprocess.run(argv, env=env, cwd=ROOT, check=False).returncode
