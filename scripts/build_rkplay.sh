#!/bin/bash
# Run on the box. Reuse rkstage's private, pinned FFmpeg ABI.
set -euo pipefail
src=$(CDPATH= cd -- "$(dirname -- "$0")/../native" && pwd -P)
tgz=$(realpath "$1")
lib=$(realpath "$2")
out=$(realpath -m "$3")
echo "f8fefe98e57cb02b884bc67b843712071b7c652822b86786fd64da7e015e4078  $tgz" | sha256sum -c -
inc=$(mktemp -d)
trap 'rm -rf -- "$inc"' EXIT
tar xzf "$tgz" --strip-components=1 -C "$inc" --wildcards '*/libavutil/*.h' '*/libavformat/*.h' '*/libavcodec/*.h' '*/libswresample/*.h'
printf '#define AV_HAVE_BIGENDIAN 0\n#define AV_HAVE_FAST_UNALIGNED 1\n' > "$inc/libavutil/avconfig.h"
gcc -O2 -Wall -Wextra -pthread -I"$inc" -I/usr/include/libdrm \
    "$src"/{rkplay,rkdisplay,rksound}.c -L"$lib" -Wl,-rpath-link,"$lib" \
    -l:libavformat.so.62 -l:libavcodec.so.62 -l:libavutil.so.60 \
    -l:libswresample.so.6 -l:libasound.so.2 -ldrm -o "$out"
