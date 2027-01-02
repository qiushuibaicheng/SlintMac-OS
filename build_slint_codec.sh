#!/bin/bash
# The decoder is separate from WebKit. Give only this binary the private FFmpeg ABI.
set -euo pipefail
src=$(cd -- "$(dirname -- "$0")" && pwd)
tgz=$(realpath "$1")
lib=$(realpath "$2")
out=$(realpath -m "$3")
echo "f8fefe98e57cb02b884bc67b843712071b7c652822b86786fd64da7e015e4078  $tgz" | sha256sum -c -
inc=$(mktemp -d)
trap 'rm -rf -- "$inc"' EXIT
tar xzf "$tgz" --strip-components=1 -C "$inc" --wildcards '*/libavutil/*.h' '*/libavcodec/*.h'
printf '#define AV_HAVE_BIGENDIAN 0\n#define AV_HAVE_FAST_UNALIGNED 1\n' > "$inc/libavutil/avconfig.h"
gcc -O2 -fstack-protector-strong -D_FORTIFY_SOURCE=2 -Wall -Wextra -I"$inc" \
    -I/usr/include/libdrm "$src/slint_codec.c" "$src/webscan.c" "$src/webplane.c" -ldrm \
    -L"$lib" -Wl,-rpath-link,"$lib" -Wl,--disable-new-dtags,-rpath,"$lib" \
    -Wl,-z,now,-z,relro -l:libavcodec.so.62 -l:libavutil.so.60 -o "$out"
