#!/bin/bash
# xinit starts this client as root. Drop privileges before reading any user data.
set -eu
umask 077
cd /opt/slint_os
groups_arg=--clear-groups
if [[ -n "${NATIVE_GROUPS:-}" ]]; then
    groups_arg="--groups=$NATIVE_GROUPS"
fi
profile=/home/mac/.slint-native
audio_env=()
if [[ -f "$NATIVE_RUN/asound.conf" ]]; then
    audio_env=("ALSA_CONFIG_PATH=$NATIVE_RUN/asound.conf")
fi
exec /usr/bin/setpriv --reuid="$NATIVE_UID" --regid="$NATIVE_GID" "$groups_arg" \
    --no-new-privs /usr/bin/env -i \
    "${audio_env[@]}" \
    PATH=/usr/bin:/bin:/usr/local/bin:/snap/bin \
    DISPLAY=:0 XAUTHORITY="$NATIVE_RUN/Xauthority" \
    XDG_RUNTIME_DIR="$NATIVE_RUN" XDG_SESSION_TYPE=x11 \
    XDG_CONFIG_HOME="$profile/.config" XDG_CACHE_HOME="$profile/.cache" \
    XDG_DATA_HOME="$profile/.local/share" XDG_STATE_HOME="$profile/.local/state" \
    HOME="$profile" USER=mac LOGNAME=mac LANG=zh_CN.UTF-8 LANGUAGE=zh_CN:zh \
    LIBGL_ALWAYS_SOFTWARE=1 GSK_RENDERER=cairo GDK_BACKEND=x11 GDK_SCALE=2 QT_SCALE_FACTOR=2 \
    /usr/bin/dbus-run-session -- /usr/bin/python3 -Es /opt/slint_os/native_panel.py "$@"
