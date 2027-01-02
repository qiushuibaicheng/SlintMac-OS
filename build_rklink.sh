#!/bin/bash
# Build on the RK3528 (Ubuntu Noble arm64). Reuse build_rkstage.sh's rk-lib
# and jellyfin-ffmpeg v8.1.3-2 header tarball. Pinned Rockchip MPP headers:
# https://codeload.github.com/rockchip-linux/mpp/tar.gz/9b56348cc61393c84662e6d6dd78feae67773a36
# The optional last argument is a trusted directory of apt-get download .debs.
# No package installs, global loader changes, device access or desktop restart.
set -euo pipefail
export LC_ALL=C
usage="Usage: bash $0 RK_LIB FFMPEG_TGZ MPP_TGZ EMPTY_OUTPUT [DEB_DIRECTORY]"
die() { printf '%s\n' "$*" >&2; exit 1; }
(( $# == 4 || $# == 5 )) || die "$usage"
src=$(cd -- "$(dirname -- "$0")" && pwd)
rk=$(realpath -e -- "$1")
ff=$(realpath -e -- "$2")
mpp=$(realpath -e -- "$3")
out=$(realpath -m -- "$4")
if (( $# == 5 )); then
    debs=$(realpath -e -- "$5")
    [[ -d "$debs" ]] || die "Expected a directory of .deb files"
fi
[[ -r "$rk/libavutil.so.60" && -r "$rk/librockchip_mpp.so.1" ]] ||
    die "Use the rk-lib directory produced by build_rkstage.sh"
[[ $(dpkg --print-architecture) == arm64 ]] || die "Run this on the arm64 box"
[[ -r /usr/include/libdrm/drm_fourcc.h ]] || die "libdrm-dev is required"
[[ $(sha256sum < "$ff") == 'f8fefe98e57cb02b884bc67b843712071b7c652822b86786fd64da7e015e4078  -' ]] ||
    die "Wrong jellyfin-ffmpeg header tarball"
# Both archives contain commit 9b56348c. The pinned URL and the original
# 'develop' archive have different top-level directory names and hashes.
case $(sha256sum < "$mpp") in
    'a606079e982cca6d25a00fb3f6684f925b5944f30d88921bb9ab9f8482ee8c68  -'|\
    '793703a4240c6586ff830543a4eea5153388f4754322bb2c2ee1e72d2b71caf4  -') ;;
    *) die "Wrong MPP header tarball. Use the pinned URL in this script." ;;
esac

umask 022
mkdir -p -- "$out"
[[ -z "$(ls -A -- "$out")" ]] || die "Use an empty output directory"
work=$(mktemp -d "$out/.rklink-build.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
rt="$work/linkpad-runtime"
mkdir -p "$work"/{sys,ff,mpp} "$rt"/{lib,plugins,python}
tar xzf "$ff" --strip-components=1 -C "$work/ff" --wildcards '*/libavutil/*.h'
printf '#define AV_HAVE_BIGENDIAN 0\n#define AV_HAVE_FAST_UNALIGNED 1\n' > "$work/ff/libavutil/avconfig.h"
tar xzf "$mpp" --strip-components=1 -C "$work/mpp" --wildcards '*/inc/*.h'

packages=(
    libgstreamer1.0-dev libgstreamer-plugins-base1.0-dev libgstreamer-plugins-bad1.0-dev
    libjson-glib-dev libjson-glib-1.0-0 gstreamer1.0-plugins-base
    gstreamer1.0-plugins-good gstreamer1.0-plugins-bad libgstreamer-plugins-bad1.0-0
    gstreamer1.0-nice gstreamer1.0-tools libnice10 libsrtp2-1 libusrsctp2
    libvo-aacenc0 libgstreamer-gl1.0-0 liborc-0.4-dev libgupnp-igd-1.6-0
    libgupnp-1.6-0 libgssdp-1.6-0 libsoup-3.0-0 libglib2.0-dev
    python3-pil libwebpdemux2 libwebpmux3 libopenjp2-7 libtiff6 libjbig0
    liblerc4 libdeflate0 libxcb1 liblcms2-2 libjpeg-turbo8 libsharpyuv0 libwebp7
    libffi-dev libpcre2-dev libimagequant0 libraqm0
)
if (( $# == 4 )); then
    debs="$work/debs"
    mkdir "$debs"
    (cd "$debs" && apt-get download "${packages[@]}")
fi
shopt -s nullglob
for pkg in "${packages[@]}"; do
    files=("$debs/${pkg}_"*_{arm64,all}.deb)
    (( ${#files[@]} == 1 )) || die "Expected one arm64/all .deb for $pkg in $debs"
    [[ $(dpkg-deb -f "${files[0]}" Package) == "$pkg" ]] || die "Wrong package for $pkg"
    dpkg-deb -x "${files[0]}" "$work/sys"
done

u="$work/sys/usr"
l="$u/lib/aarch64-linux-gnu"
i="$u/include"
system=/usr/lib/aarch64-linux-gnu
gcc -DRKLINK -O3 -mcpu=cortex-a53 -Wall -Wextra -pthread \
    -I"$work/ff" -I"$work/mpp/inc" -I/usr/include/libdrm \
    -I"$i/gstreamer-1.0" -I"$i/glib-2.0" -I"$l/glib-2.0/include" -I"$i/json-glib-1.0" \
    "$src/rklink.c" "$src/rkdisplay.c" -L"$rk" -L"$l" \
    -Wl,-rpath-link,"$rk" -Wl,-rpath-link,"$l" \
    -l:librockchip_mpp.so.1 -l:libavutil.so.60 -ldrm -l:libgstreamer-1.0.so.0 \
    -l:libgstwebrtc-1.0.so.0 -l:libgstsdp-1.0.so.0 -l:libgstapp-1.0.so.0 -l:libgstvideo-1.0.so.0 \
    -l:libjson-glib-1.0.so.0 -l:libgobject-2.0.so.0 -l:libglib-2.0.so.0 \
    -lm -o "$work/rklink"

# Keep private modules small. Preserve relative soname links without
# overriding libraries already provided by this board's base system.
cp -a "$u/lib/python3/dist-packages/PIL" "$rt/python/"
for so in "$l"/*.so.*; do
    if [[ ! -e "$system/${so##*/}" ]]; then cp -a -- "$so" "$rt/lib/"; fi
done
for plugin in app dtls nice rtp rtpmanager sctp srtp videoparsersbad webrtc playback typefindfunctions; do
    install -m644 "$l/gstreamer-1.0/libgst$plugin.so" "$rt/plugins/"
done
install -m644 "$system/gstreamer-1.0/libgstcoreelements.so" "$rt/plugins/"

# Check only the final runtime paths, with the same isolated registry and
# plugin search path used by rklink_session.sh. No temporary headers or
# extracted library paths should be necessary after this point.
(
    export LD_LIBRARY_PATH="$rt/lib:$rk" PYTHONPATH="$rt/python"
    export GST_PLUGIN_SYSTEM_PATH_1_0="$rt/plugins" GST_REGISTRY="$work/plugins.bin"
    unset GST_PLUGIN_PATH GST_PLUGIN_PATH_1_0 GST_REGISTRY_1_0
    ldd "$work/rklink" "$rt/plugins"/*.so > "$work/resolved.txt"
    if grep -F 'not found' "$work/resolved.txt"; then die "Missing runtime libraries"; fi
    for element in webrtcbin rtpbin rtph264depay h264parse appsink nicesrc nicesink \
                   dtlssrtpdec srtpdec sctpdec sctpenc; do
        "$u/bin/gst-inspect-1.0" --exists "$element" || die "Missing GStreamer element $element"
    done
    /usr/bin/python3 -sB -c 'from PIL import Image, ImageDraw, ImageFont, _imagingft; from cryptography.hazmat.primitives.asymmetric import ec'
)
mv -- "$work/rklink" "$rt" "$out/"
printf 'Built %s/rklink and %s/linkpad-runtime\n' "$out" "$out"
