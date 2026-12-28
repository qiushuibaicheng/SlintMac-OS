#!/bin/bash
# Linux AArch64. The baseline directory only needs rkfx.h and rkdock.h.
# Usage: bash scripts/check_fx_offscreen.sh ../baseline/native [timing-repetitions]
set -euo pipefail
if [[ $# -lt 1 || $# -gt 2 ]]; then
    echo "usage: bash $0 baseline-dir [1..20]" >&2
    exit 2
fi
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
src="$root/native"
old=$(cd -- "$1" && pwd)
work=$(mktemp -d)
trap 'rm -f -- "$work"/*; rmdir -- "$work"' EXIT
cp -- "$root/benchmarks/bench_fx_offscreen.c" "$src"/{rkcomp.c,rkstage.c,rkdecode.h,rkpanel.h,rkrecord.h,rkmusic.h,rklyrics.h,rkmovie.h,lyric_paths.h} "$work/"
for mode in static video; do
    flags=()
    if [[ $mode == video ]]; then flags=(-DFX_VIDEO); fi
    for variant in old new; do
        dir=$src
        if [[ $variant == old ]]; then dir=$old; fi
        cp -- "$dir"/{rkfx.h,rkdock.h} "$work/"
        gcc -O3 -mcpu=cortex-a53 -pthread -fopenmp -Wall -Wextra \
            -ffunction-sections -fdata-sections -I/usr/include/libdrm "${flags[@]}" \
            "$work/bench_fx_offscreen.c" -Wl,--gc-sections -ldrm -lm -o "$work/fx"
        echo "CPU $mode $variant"
        "$work/fx" "${2:-3}" | tee "$work/$variant.out"
        cut -d' ' -f1-2 "$work/$variant.out" > "$work/$variant.hash"
    done
    diff -u "$work/old.hash" "$work/new.hash"
    echo "PASS $mode: dirty == full, old == new"
done
