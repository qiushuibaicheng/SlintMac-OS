#!/bin/bash
# ARM64 Linux. Supply the unpacked libdav1d-dev root (or include directory)
# if only the libdav1d.so.7 runtime is installed on the target.
set -euo pipefail
src=$(cd -- "$(dirname -- "$0")" && pwd)
deps=(gstreamer-video-1.0)
extra=()
links=()
case $# in
    1) deps+=(dav1d); out=$(realpath -m "$1");;
    2) inc=$(realpath "$1"); out=$(realpath -m "$2")
       if test -f "$inc/usr/include/dav1d/dav1d.h"; then inc="$inc/usr/include"; fi
       test -f "$inc/dav1d/dav1d.h"
       extra=(-I"$inc")
       links=(-l:libdav1d.so.7);;
    *) echo "Usage: $0 [INCLUDE_OR_SYSROOT] gst-tv/libgstslintdav1d.so" >&2; exit 2;;
esac
test "$(basename -- "$out")" = libgstslintdav1d.so
pkg-config --atleast-version=1.20 gstreamer-video-1.0
pkg-config --exists "${deps[@]}"
mkdir -p -- "$(dirname -- "$out")"
gcc -O3 -shared -fPIC -fvisibility=hidden -fstack-protector-strong \
    -D_FORTIFY_SOURCE=2 -Wall -Wextra "${extra[@]}" $(pkg-config --cflags "${deps[@]}") \
    "$src/gstslintdav1d.c" -Wl,-z,defs,-z,relro,-z,now "${links[@]}" \
    $(pkg-config --libs "${deps[@]}") -ldl -o "$out"
