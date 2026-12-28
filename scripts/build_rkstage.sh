#!/bin/bash
# Run on this board with the matching Jellyfin package and header archive.
# Build in an isolated directory. Do not replace the system's FFmpeg libraries.
set -euo pipefail
src=$(CDPATH= cd -- "$(dirname -- "$0")/../native" && pwd -P)
deb=$(realpath "$1")
tgz=$(realpath "$2")
out=$(realpath -m "$3")
test ! -e "$out" || { echo "Please use a new output directory" >&2; exit 1; }
echo "feaf81775079ce08fd6c07a478b16562454c61e5ed4fb15e3bff762543d6f337  $deb" | sha256sum -c -
echo "f8fefe98e57cb02b884bc67b843712071b7c652822b86786fd64da7e015e4078  $tgz" | sha256sum -c -
mkdir -m700 -p "$out"
cd "$out"
dpkg-deb -x "$deb" unpack
mkdir headers rk-lib
tar xzf "$tgz" --strip-components=1 -C headers --wildcards '*/libavutil/*.h' '*/libavformat/*.h' '*/libavcodec/*.h'
printf '#define AV_HAVE_BIGENDIAN 0\n#define AV_HAVE_FAST_UNALIGNED 1\n' > headers/libavutil/avconfig.h
lib="$PWD/unpack/usr/lib/jellyfin-ffmpeg/lib"
gcc -O3 -mcpu=cortex-a53 -fopenmp -pthread -DSLINT_GPU_DISC -DWINDOW_FX -Wall -Iheaders -I/usr/include/libdrm "$src/rkstage.c" "$src/rkdecode.c" \
    -L"$lib" -Wl,-rpath-link,"$lib" -lavformat -lavcodec -lavutil -ldrm -l:libzstd.so.1 -lm -o rkstage
gcc -O3 -mcpu=cortex-a53 -fPIC -shared -Wall "$src/music_tint.c" -lm -o music_tint.so
LD_LIBRARY_PATH="$lib" ldd ./rkstage > dependencies.txt
while read -r name arrow rest;do
    # Strip the address suffix while keeping spaces in the build directory.
    path=${rest% \(0x*\)}
    if [[ $arrow == "=>" && $path == "$lib/"* ]];then
        install -m644 -- "$path" "rk-lib/$name"
    fi
done < dependencies.txt
LD_LIBRARY_PATH="$PWD/rk-lib" ldd ./rkstage > resolved.txt
if grep -q 'not found' resolved.txt;then cat resolved.txt; exit 1; fi
test -r rk-lib/librockchip_mpp.so.1
echo "Built $out/rkstage, music_tint.so and its private rk-lib directory"
