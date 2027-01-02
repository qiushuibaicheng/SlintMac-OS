#!/bin/bash
# xinit runs this client under unshare --mount --propagation private.
set -euo pipefail
umask 077
export PATH=/usr/bin:/bin
[[ $EUID == 0 && $# == 0 && "$BROWSER_RUN" == /run/slint-browser-client-* ]]
[[ "$(readlink /proc/self/ns/mnt)" != "$(readlink /proc/1/ns/mnt)" ]]
cd /opt/slint_os

# As in rkplay_session.sh, never chown the host's device nodes. Keep
# software browsing available on boards without a decoder or DMA heaps.
options=()
# A launcher still in memory during a rolling update lacks BROWSER_DECODER.
# Keep its old device check. New launchers explicitly pass system on unknown boards.
if [[ ${BROWSER_DECODER-rkmpp} == rkmpp && -c /dev/mpp_service && ! -L /dev/mpp_service ]]; then
    declare -A numbers
    heap=
    for node in /dev/dma_heap/* /dev/rk_dma_heap/*; do
        [[ -c "$node" && ! -L "$node" && ! -L "${node%/*}" ]] || continue
        numbers[$node]=$(stat -c '%t %T' "$node")
        heap=${node%/*}
    done
    if [[ -n "$heap" ]]; then
        for dir in /dev/dma_heap /dev/rk_dma_heap; do
            if [[ -d "$dir" && ! -L "$dir" ]]; then
                mount -t tmpfs -o mode=0755,size=64k,nosuid,noexec tmpfs "$dir"
            fi
        done
        numbers[$heap/mpp-private]=$(stat -c '%t %T' /dev/mpp_service)
        for path in "${!numbers[@]}"; do
            read -r major minor <<< "${numbers[$path]}"
            mknod -m 0600 "$path" c "0x$major" "0x$minor"
            chown mac "$path"
        done
        mount --bind "$heap/mpp-private" /dev/mpp_service
        options+=(SLINT_BROWSER_MPP=1)
    fi
fi
if [[ -f "$BROWSER_RUN/asound.conf" ]]; then
    options+=("ALSA_CONFIG_PATH=$BROWSER_RUN/asound.conf")
fi

# Only the X server touches evdev. Keep the browser, its IME and the
# window manager out of the input group and the user's desktop session.
profile=/home/mac/.slint-browser
exec /usr/bin/setpriv --reuid=mac --regid=mac --groups=audio,video,render \
    --no-new-privs --bounding-set=-all /usr/bin/env -i \
    PATH=/usr/bin:/bin HOME="$profile" USER=mac LOGNAME=mac LANG=zh_CN.UTF-8 LANGUAGE=zh_CN:zh \
    DISPLAY=:0 XAUTHORITY="$BROWSER_RUN/Xauthority" XDG_SESSION_TYPE=x11 \
    XDG_RUNTIME_DIR="$BROWSER_RUN" XDG_CONFIG_HOME="$BROWSER_RUN/config" \
    XDG_CACHE_HOME="$profile/.cache" XDG_DATA_HOME="$profile/.local/share" \
    XDG_STATE_HOME="$profile/.local/state" GDK_BACKEND=x11 \
    GTK_IM_MODULE=fcitx XMODIFIERS=@im=fcitx QT_IM_MODULE=fcitx \
    BROWSER_MODE="$BROWSER_MODE" BROWSER_BRIGHTNESS="$BROWSER_BRIGHTNESS" \
    SLINT_BROWSER_VOP="${SLINT_BROWSER_VOP:-0}" \
    SLINT_BROWSER_VOLUME="$SLINT_BROWSER_VOLUME" "${options[@]}" \
    /usr/bin/dbus-run-session -- /usr/bin/python3 -Es /opt/slint_os/browser_session.py --client
