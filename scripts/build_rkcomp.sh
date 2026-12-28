#!/bin/bash
# No MPP, FFmpeg package, playback libraries or video assets required.
set -euo pipefail
src=$(CDPATH= cd -- "$(dirname -- "$0")/../native" && pwd -P)
out=$(realpath -m "$1")
test ! -e "$out" || { echo "Use a fresh output file" >&2; exit 1; }
gcc -O3 -mcpu=cortex-a53 -fopenmp -pthread -DSLINT_GPU_DISC -Wall -Wextra -I/usr/include/libdrm \
    "$src/rkcomp.c" -ldrm -l:libzstd.so.1 -l:libgdk_pixbuf-2.0.so.0 \
    -l:libgobject-2.0.so.0 -lm -o "$out"
