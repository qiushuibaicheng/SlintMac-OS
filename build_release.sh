#!/usr/bin/env bash
# Compile the redistributable core from this tree, never copy a live install.
set -euo pipefail
src=$(cd -- "$(dirname -- "$0")" && pwd)
out=$(realpath -m "${1:?Pass a fresh build directory}")
test "$(uname -m)" = aarch64 || { echo "Build on Linux ARM64" >&2; exit 1; }
test ! -e "$out" || { echo "Choose a new output directory" >&2; exit 1; }
mkdir -p "$out"
cd "$src"
bash build_rkcomp.sh "$out/rkcomp"
gcc -O3 -mcpu=cortex-a53 -fPIC -shared -Wall music_tint.c -lm -o "$out/music_tint.so"
gcc -O2 -Wall -Wextra -Werror rime_query.c -lrime -o "$out/rime_query"
for file in rkcomp music_tint.so rime_query; do
    strip --strip-unneeded "$out/$file"
    if ldd "$out/$file" | grep -q 'not found'; then
        echo "Missing libraries for $file" >&2
        exit 1
    fi
done
