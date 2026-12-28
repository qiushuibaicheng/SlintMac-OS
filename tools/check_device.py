"""Read-only checks for the RK3528 reference installation. No device opens or network calls."""
from importlib import metadata
from pathlib import Path
import platform
import shutil
import stat
import sys

INSTALL = Path("/opt/slint_os")
FRAMEBUFFER = Path("/sys/class/graphics/fb0")
ABI = ("libavcodec.so.62", "libavformat.so.62", "libavutil.so.60",
       "librockchip_mpp.so.1", "libswresample.so.6")


def read(path):
    try:
        return path.read_bytes().strip()
    except OSError:
        return b""


def packaged(path, *, executable=False):
    """Check file metadata only. Do not load binaries just to inspect them."""
    try:
        info = path.lstat()
    except OSError:
        return False
    return (stat.S_ISREG(info.st_mode) and info.st_size > 0 and info.st_uid == 0
            and not info.st_mode & 0o022 and (not executable or bool(info.st_mode & 0o111)))


def reference_display(directory):
    return (read(directory / "virtual_size") == b"2048,1536"
            and read(directory / "bits_per_pixel") == b"32")


def dependencies():
    pins = Path(__file__).resolve().with_name("requirements.txt")
    if pins.parent.name == "tools" and not pins.is_file():
        pins = pins.parent.parent / pins.name
    for line in pins.read_text("utf8").splitlines():
        line = line.partition("#")[0].strip()
        if not line:
            continue
        package, wanted = line.split("==")
        try:
            installed = metadata.version(package)
        except metadata.PackageNotFoundError:
            installed = "缺失"
        if wanted != installed:
            yield f"{package}=={wanted}（当前解释器 {installed}）"


def main():
    if sys.platform != "linux":
        print("请在目标 Linux 设备运行。电脑端源码检查可用 python -B source_check.py --test")
        return 2

    def report(label, problems):
        missing = list(problems)
        print(f"[{'待核对' if missing else '符合'}] {label}", "、".join(missing))
        return not missing

    compatible = read(Path("/proc/device-tree/compatible")).split(b"\0")
    checks = {
        "ARM64": platform.machine().lower() in {"aarch64", "arm64"},
        "RK3528": b"rockchip,rk3528" in compatible,
        "2048×1536 32bpp": reference_display(FRAMEBUFFER),
        "/dev/fb0": Path("/dev/fb0").is_char_device(),
        "/dev/dri/card0": Path("/dev/dri/card0").is_char_device(),
        "mac 本地账户": any(line.startswith(b"mac:") for line in read(Path("/etc/passwd")).splitlines()),
    }
    print("仅核对参考配置和文件元数据。未打开设备，未测试播放或刷新率。")
    board = report("硬件与账户", (name for name, ok in checks.items() if not ok))
    runtime = report("Python 依赖", dependencies())
    for label, commands in (("视频与隔离", "ffmpeg ffprobe mpv unshare setpriv"),
                            ("网络与二维码", "ip nmcli ping qrencode"),
                            ("蓝牙工具", "rfkill bluetoothctl")):
        report(label, (name for name in commands.split() if not shutil.which(name)))
    mixer = shutil.which("amixer") or shutil.which("pactl")
    report("音量工具", [] if mixer else ["amixer 或 pactl"])
    heaps = any(p.is_char_device() for name in ("dma_heap", "rk_dma_heap")
                for p in (Path("/dev") / name).glob("*"))
    report("硬解节点", [name for name, ok in (("DMA heap", heaps),
           ("/dev/mpp_service", Path("/dev/mpp_service").is_char_device())) if not ok])
    report("已安装的播放器和私有库", [
        name for name in ("rkplay", "rkplay_session.sh", "rkstage")
        if not packaged(INSTALL / name, executable=True)
    ] + [name for name in ABI if not packaged(INSTALL / "rk-lib" / name)])
    report("独立合成器", [] if packaged(INSTALL / "rkcomp", executable=True) else ["rkcomp"])
    report("可选 GPU 唱片", [
        name for name, ok in (
            ("rkgpu_disc", packaged(INSTALL / "rkgpu_disc", executable=True)),
            ("/dev/dri/renderD129", Path("/dev/dri/renderD129").is_char_device()),
            ("/dev/dma_heap/system", Path("/dev/dma_heap/system").is_char_device()),
            ("setpriv", shutil.which("setpriv")),
        ) if not ok
    ])
    report("远岬壁纸", (name for name in ("assets/horizon.png", "assets/horizon.svg")
                      if not packaged(INSTALL / name)))
    report("可选离线拼音", (p.name for p in (INSTALL / "rime_engine.py", INSTALL / "rime_query",
                      Path("/usr/share/rime-data/build/luna_pinyin_simp.schema.yaml"))
                      if not packaged(p, executable=p.name == "rime_query")))
    report("已安装的动画资源", (name for name in ("music_tint.so", "assets/dock.rgba", "lyric-scenes.zst")
                         if not packaged(INSTALL / name)))
    print("动态壁纸素材", "已配置" if packaged(INSTALL / "assets/anna30.mp4") else "可选，保留静态壁纸")
    return 0 if board and runtime else 1


if __name__ == "__main__":
    raise SystemExit(main())
