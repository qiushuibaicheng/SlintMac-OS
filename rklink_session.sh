#!/bin/bash
# Slint launches this in a private mount namespace, with the panel fd already open.
# Expose decoder nodes inside this mount namespace, never chmod the host nodes.
set -euo pipefail
export PATH=/usr/bin:/bin
[[ "$(readlink /proc/self/ns/mnt)" != "$(readlink /proc/1/ns/mnt)" ]]
cd /opt/slint_os
declare -A numbers
for node in /dev/mpp_service /dev/dma_heap/* /dev/rk_dma_heap/*; do
    [[ -c "$node" ]] || continue
    numbers[$node]=$(stat -c '%t %T' "$node")
done
for dir in /dev/dma_heap /dev/rk_dma_heap; do
    if [[ -d "$dir" ]]; then
        mount -t tmpfs -o mode=0755,size=64k,nosuid,noexec tmpfs "$dir"
    fi
done
for node in "${!numbers[@]}"; do
    path=$node
    [[ $node != /dev/mpp_service ]] || path=/dev/dma_heap/mpp-private
    read -r major minor <<< "${numbers[$node]}"
    mknod -m 0600 "$path" c "0x$major" "0x$minor"
    chown mac "$path"
    if [[ $path != "$node" ]]; then
        mount --bind "$path" "$node"
    fi
done
here=/opt/slint_os
rt="$here/linkpad-runtime"
exec /usr/bin/setpriv --reuid=mac --regid=mac --groups=video,render \
    --no-new-privs --bounding-set=-all /usr/bin/env -i \
    PATH=/usr/bin:/bin HOME=/nonexistent LANG=C.UTF-8 \
    LD_LIBRARY_PATH="$rt/lib:$here/rk-lib" PYTHONPATH="$rt/python" \
    GST_PLUGIN_SYSTEM_PATH_1_0="$rt/plugins" GST_REGISTRY=/var/lib/slint-linkpad/plugins.bin \
    /usr/bin/python3 -B "$here/linkpad_session.py" "$@"