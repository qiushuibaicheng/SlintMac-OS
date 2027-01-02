"""Temporary visible rectangle for CD1000's oversized fbcon scanout."""
from contextlib import ExitStack, contextmanager
from pathlib import Path
import struct

try:
    from fcntl import ioctl
except ImportError:  # Offline tests on Windows
    ioctl = None


DRI = Path("/sys/kernel/debug/dri/0")
FB = Path("/sys/class/graphics/fb0")
GET_VAR, PUT_VAR = 0x4600, 0x4601
ACTIVATE_TEST = 2
GEOMETRY = struct.Struct("=8I")


def _read(device):
    var = bytearray(160)  # Linux fb_var_screeninfo, 40 u32
    ioctl(device, GET_VAR, var)
    return var


def _owns_scanout(mode, stride):
    """An accessible fb0 alone does not mean that it is being scanned out."""
    summary = (DRI / "summary").read_text("ascii", errors="replace")
    state = (DRI / "state").read_text("ascii", errors="replace")
    plane = next((p for p in state.split("plane[") if "]: Esmart0-win0\n" in p), "")
    return (f"Display mode: {mode}p60\n" in summary and summary.count("-win0: ACTIVE") == 1
            and "Esmart0-win0: ACTIVE" in summary and "allocated by = [fbcon]" in plane
            and "format=XR24 " in plane and f"pitch[0]={stride}\n" in plane
            and f"crtc-pos={mode}+0+0\n" in plane and "offset[0]=0\n" in plane
            and f"src-pos={mode.replace('x', '.000000x')}.000000+0.000000+0.000000" in plane)


def panel_visible():
    """A killed TV session can leave a small viewport inside a 2K allocation."""
    if not ioctl:
        return False
    try:
        with open("/dev/fb0", "rb", buffering=0) as device:
            return GEOMETRY.unpack_from(_read(device)) == (2048, 1536, 2048, 1536, 0, 0, 32, 0)
    except OSError:
        return False


def _restore(device, var, target):
    try:
        current = _read(device)
        if GEOMETRY.unpack_from(current) != target:
            return  # A hotplug or another owner already changed the viewport.
        current[:8] = var[:8]  # Don't replay the old connector's timings.
        struct.pack_into("=I", current, 84, 0)
        ioctl(device, PUT_VAR, current)
        if _read(device)[:32] != var[:32]:
            print("TV: framebuffer geometry was not restored", flush=True)
    except OSError:
        print("TV: framebuffer restore failed", flush=True)


def _attach(stack, mode):
    if not ioctl or mode not in ("1360x768", "1280x720", "1920x1080"):
        return False
    width, height = map(int, mode.split("x"))
    stride = int((FB / "stride").read_text("ascii"))
    if (FB / "name").read_text("ascii").strip() != "rockchipdrmfb" or not _owns_scanout(mode, stride):
        return False
    device = stack.enter_context(open("/dev/fb0", "r+b", buffering=0))
    var = _read(device)
    w, h, vw, vh, x, y, bpp, gray = GEOMETRY.unpack_from(var)
    if (x or y or gray or bpp != 32 or not width <= vw <= 4096
            or not height <= vh <= 2160 or not vw * 4 <= stride <= 32768):
        return False
    if (w, h) == (width, height):
        return True
    if (w, h, vw, vh) != (2048, 1536, 2048, 1536):
        return False

    # Only xres/yres change. Keep the virtual dimensions, offsets, pixel
    # format, pitch and timings. Ask fbdev to validate before committing.
    target = (width, height, vw, vh, 0, 0, 32, 0)
    request = var.copy()
    GEOMETRY.pack_into(request, 0, *target)
    struct.pack_into("=I", request, 84, 0)  # fb_var_screeninfo.activate
    test = request.copy()
    struct.pack_into("=I", test, 84, ACTIVATE_TEST)
    ioctl(device, PUT_VAR, test)
    if GEOMETRY.unpack_from(test) != target:
        return False
    stack.callback(_restore, device, var, target)
    ioctl(device, PUT_VAR, request)
    return GEOMETRY.unpack_from(_read(device)) == target and _owns_scanout(mode, stride)


@contextmanager
def visible_tv(mode):
    """Keep fb0 aligned only during the desktop. Undo before DRM handoff."""
    with ExitStack() as stack:
        try:
            ready = _attach(stack, mode)
        except (OSError, ValueError):
            ready = False
        if not ready:
            stack.close()
        yield ready
