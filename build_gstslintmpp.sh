#!/bin/bash
# On ARM64 Linux: bash build_gstslintmpp.sh OUT/libgstslintmpp.so
# Without system FFmpeg headers, prepend headers.tar.gz /opt/slint_os/rk-lib.
# Set GST_PLUGIN_PATH_1_0 only in the browser session. Do not export a
# process-wide LD_LIBRARY_PATH or replace the distribution's libav plugin.
set -euo pipefail
src=$(cd -- "$(dirname -- "$0")" && pwd)
case $# in
    1) out=$(realpath -m "$1");;
    3) out=$(realpath -m "$3");;
    *) echo "Usage: $0 [headers.tar.gz rk-lib] OUT/libgstslintmpp.so" >&2; exit 2;;
esac
test "$(basename -- "$out")" = libgstslintmpp.so
deps=(gstreamer-video-1.0 gstreamer-allocators-1.0)
extra=()
links=()
if pkg-config --exists libavcodec libavutil; then
    deps+=(libavcodec libavutil)
else
    test "$#" -eq 3 || { echo "Install libavcodec-dev libavutil-dev or provide the pinned archive and rk-lib" >&2; exit 2; }
    tgz=$(realpath "$1")
    lib=$(realpath "$2")
    test -f "$lib/libavcodec.so.62"
    test -f "$lib/libavutil.so.60"
    echo "f8fefe98e57cb02b884bc67b843712071b7c652822b86786fd64da7e015e4078  $tgz" | sha256sum -c -
    inc=$(mktemp -d)
    trap 'rm -rf -- "$inc"' EXIT
    tar xzf "$tgz" --strip-components=1 -C "$inc" --wildcards '*/libavutil/*.h' '*/libavcodec/*.h'
    printf '#define AV_HAVE_BIGENDIAN 0\n#define AV_HAVE_FAST_UNALIGNED 1\n' > "$inc/libavutil/avconfig.h"
    extra=(-I"$inc")
    links=(-Wl,--disable-new-dtags,-rpath,"$lib" -L"$lib" -Wl,-rpath-link,"$lib" -l:libavcodec.so.62 -l:libavutil.so.60)
fi
pkg-config --atleast-version=1.20 gstreamer-video-1.0
pkg-config --exists "${deps[@]}"
gcc -O3 -mcpu=cortex-a53 -shared -fPIC -fvisibility=hidden -Wall -Wextra \
    "${extra[@]}" $(pkg-config --cflags "${deps[@]}") "$src/gstslintmpp.c" \
    -Wl,-z,defs,-z,relro,-z,now "${links[@]}" \
    $(pkg-config --libs "${deps[@]}") -ldl -o "$out"
