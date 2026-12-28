#!/usr/bin/env bash
# Offscreen ARM64 regression. Run as an ordinary user, no display or audio needed.
set -euo pipefail
src=$(cd -- "$(dirname -- "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
work=$(realpath "$work")
gcc -O3 -DWINDOW_FX -fopenmp -pthread -ffunction-sections -fdata-sections \
    -I/usr/include/libdrm "$src/bench_mv.c" -Wl,--gc-sections -l:libzstd.so.1 -lm -o "$work/clip"
install -m 0644 "$src/lyric-scenes.zst" "$work/"
cd "$work"
python3 -B "$src/make_mv.py"
export CHECK_ONLY=1
./clip --no-pet <stress.dat
./clip --no-pet 132 <motion.dat
