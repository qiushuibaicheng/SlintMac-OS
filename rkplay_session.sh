#!/bin/bash
# Entered only via unshare --mount --propagation private by launcher.py.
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
config=()
if [[ -n ${ALSA_CONFIG_PATH:-} ]]; then
    config=("ALSA_CONFIG_PATH=$ALSA_CONFIG_PATH")
fi
case ${SLINT_BRIGHTNESS:-} in
    [2-9][0-9]|100) brightness="$SLINT_BRIGHTNESS" ;;
    *) brightness=100 ;;
esac
exec /usr/bin/setpriv --reuid=mac --regid=mac --groups=audio,video,render \
    --no-new-privs --bounding-set=-all /usr/bin/env -i \
    PATH=/usr/bin:/bin HOME=/nonexistent LANG=C SLINT_BRIGHTNESS="$brightness" \
    LD_LIBRARY_PATH=/opt/slint_os/rk-lib "${config[@]}" \
    /opt/slint_os/rkplay "$@"
