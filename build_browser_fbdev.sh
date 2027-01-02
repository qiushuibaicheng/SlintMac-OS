#!/bin/bash
# Build a private Xorg video module, never install it in the system module path.
# Use the source archive from the signed Ubuntu xserver-xorg-video-fbdev package.
set -euo pipefail
src=$(realpath "$1")
out=$(realpath -m "$2")
inc=${3:-/usr/include}
echo "a31f62db237a5c25bb087713a22a867a9b7680833ce3b644ecd712887b7b1d62  $src" | sha256sum -c -
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
tar xzf "$src" --no-same-owner -C "$tmp" --strip-components=2 \
    xf86-video-fbdev-0.5.0/src/{fbdev.c,compat-api.h}
python3 - "$tmp/fbdev.c" <<'PY'
from pathlib import Path
import sys
file = Path(sys.argv[1])
code = file.read_bytes()

def edit(old, new):
    global code
    if code.count(old.encode()) != 1:
        raise SystemExit("Unsupported fbdev source")
    code = code.replace(old.encode(), new.encode())

edit("typedef enum {\n\tOPTION_SHADOW_FB,", "typedef enum {\n\tOPTION_KEEP_TV_SCANOUT,\n\tOPTION_SHADOW_FB,")
edit("FBDevOptions[] = {", """FBDevOptions[] = {
    { OPTION_KEEP_TV_SCANOUT, "KeepTVScanout", OPTV_BOOLEAN, {0}, FALSE },""")
edit("""fbdevHWSaveScreen(pScreen, SCREEN_SAVER_ON);
\tfbdevHWAdjustFrame(ADJUST_FRAME_ARGS(pScrn, 0, 0));""", """
    /* visible_tv has verified an active, origin-aligned XR24 scanout.
     * Blanking before panning it to (0,0) retrains HDMI on the RK3528. */
    Bool keepTV = xf86ReturnOptValBool(fPtr->Options, OPTION_KEEP_TV_SCANOUT, FALSE)
        && pScrn->bitsPerPixel == 32 && pScrn->depth == 24
        && pScrn->defaultVisual == TrueColor && fPtr->fboff == 0
        && fbdevHWGetName(pScrn) && !strcmp(fbdevHWGetName(pScrn), "rockchipdrmfb")
        && ((pScrn->virtualX == 1360 && pScrn->virtualY == 768)
         || (pScrn->virtualX == 1280 && pScrn->virtualY == 720)
         || (pScrn->virtualX == 1920 && pScrn->virtualY == 1080));
    if (keepTV) {
        xf86DrvMsg(pScrn->scrnIndex, X_INFO, "Keeping active TV scanout\\n");
    } else {
        fbdevHWSaveScreen(pScreen, SCREEN_SAVER_ON);
        fbdevHWAdjustFrame(ADJUST_FRAME_ARGS(pScrn, 0, 0));
    }""")
edit("flags = CMAP_PALETTED_TRUECOLOR;", "flags = keepTV ? 0 : CMAP_PALETTED_TRUECOLOR;")
file.write_bytes(code)
PY
# Xorg loads the fbdevhw submodule during Probe. Bind its symbols lazily.
cc -O2 -fPIC -shared -fvisibility=hidden -fstack-protector-strong -D_FORTIFY_SOURCE=2 \
    -I"$inc/xorg" -I"$inc/pixman-1" -I"$inc" -include xorg-server.h \
    -DPACKAGE_VERSION_MAJOR=0 -DPACKAGE_VERSION_MINOR=5 -DPACKAGE_VERSION_PATCHLEVEL=0 \
    -Wl,-z,lazy,-z,relro "$tmp/fbdev.c" -o "$out"
