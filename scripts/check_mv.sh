#!/usr/bin/env bash
# Offscreen ARM64 regression. Run as an ordinary user, no display or audio needed.
set -euo pipefail
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
work=$(realpath "$work")
python3 -B "$root/source_check.py" --stage "$work/runtime" --dev
gcc -O3 -DWINDOW_FX -fopenmp -pthread -ffunction-sections -fdata-sections \
    -I"$root/native" -I/usr/include/libdrm "$root/benchmarks/bench_mv.c" \
    -Wl,--gc-sections -l:libzstd.so.1 -lm -o "$work/clip"
install -m 0644 "$work/runtime/lyric-scenes.zst" "$work/"
cd "$work"
python3 -B "$work/runtime/make_mv.py"
export CHECK_ONLY=1
./clip --no-pet <stress.dat
./clip --no-pet 132 <motion.dat
