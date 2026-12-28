#!/bin/bash
# Optional for both rkcomp and rkstage. Requires GBM, EGL and GLES2 headers.
set -euo pipefail
src=$(CDPATH= cd -- "$(dirname -- "$0")/../native" && pwd -P)
out=$(realpath -m "$1")
test ! -e "$out" || { echo "Use a fresh output file" >&2; exit 1; }
gcc -O3 -mcpu=cortex-a53 -fopenmp -DDISC_COMPACT "${src}/rkgpu_disc.c" \
    -l:libgbm.so.1 -l:libEGL.so.1 -l:libGLESv2.so.2 -lm -o "$out"
