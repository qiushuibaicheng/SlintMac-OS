#!/bin/bash
URL="$1"
if [ -z "$URL" ]; then
    exit 1
fi

# Switch to crisp 4:3 1280x960 for smooth Chromium WebRTC software decoding
xrandr --output HDMI-1 --mode 1280x960 2>/dev/null || xrandr -s 1280x960 2>/dev/null || true
xset s off 2>/dev/null || true
xset -dpms 2>/dev/null || true
xset s noblank 2>/dev/null || true

# Keep the profile writable long enough for Chromium to flush its state.
# jobs -pr only lists jobs launched by this particular xinit client.
cleanup() {
  trap - EXIT
  trap '' HUP INT TERM
  local -a clients
  mapfile -t clients < <(jobs -pr)
  if (( ${#clients[@]} )); then
    kill -TERM "${clients[@]}" 2>/dev/null || true
    for _ in {1..16}; do
      mapfile -t clients < <(jobs -pr)
      (( ${#clients[@]} )) || return 0
      sleep 0.05
    done
    mapfile -t clients < <(jobs -pr)
    if (( ${#clients[@]} )); then
      kill -KILL "${clients[@]}" 2>/dev/null || true
    fi
  fi
}
trap cleanup EXIT
trap 'exit 0' HUP INT TERM

# Initialise Openbox and the non-focusing GTK bar in parallel.
openbox &
OB_PID=$!
python3 /opt/slint_os/exit_overlay.py &
OV_PID=$!
if command -v xprop >/dev/null; then
  for _ in {1..10}; do
    if [[ $(xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null) == *0x* ]]; then
      break
    fi
    sleep 0.04
  done
else
  sleep 0.2
fi
for pid in "$OB_PID" "$OV_PID"; do
  kill -0 "$pid" 2>/dev/null || exit 1
done

# Launch Chromium in --app mode (NOT --kiosk, so our 48px top bar is NEVER covered!)
chromium \
  --no-sandbox \
  --app="$URL" \
  --window-position=0,48 \
  --window-size=1280,912 \
  --ignore-certificate-errors \
  --allow-insecure-localhost \
  --autoplay-policy=no-user-gesture-required \
  --disable-gpu \
  --disable-gpu-compositing \
  --enable-low-end-device-mode \
  --disable-background-networking \
  --disable-sync \
  --disable-translate \
  --no-first-run \
  --no-default-browser-check \
  --check-for-update-interval=31536000 \
  --force-device-scale-factor=1.0 \
  --user-data-dir=/opt/slint_os/chrome_profile &
CH_PID=$!

# Also reserve the bar's space in Openbox if a saved window opens maximized.
(
  BAR_ID=
  WID=
  for _ in {1..30}; do
    sleep 0.2
    if [ -z "$BAR_ID" ]; then
      BAR_ID=$(xdotool search --onlyvisible --name '^SlintMac LinkPad Controls$' 2>/dev/null | head -n 1)
      if [ -n "$BAR_ID" ]; then
        xprop -id "$BAR_ID" -f _NET_WM_STRUT 32c -set _NET_WM_STRUT '0, 0, 48, 0' 2>/dev/null || true
      fi
    fi
    if [ -z "$WID" ]; then
      WID=$(xdotool search --onlyvisible --class chromium 2>/dev/null | head -n 1)
      if [ -n "$WID" ]; then
        xdotool windowmove "$WID" 0 48 2>/dev/null || true
        xdotool windowsize "$WID" 1280 912 2>/dev/null || true
      fi
    fi
    [ -n "$WID" ] && [ -n "$BAR_ID" ] && break
  done
) &

# A missing/crashed bar must also return control to Slint, even on nonzero exit.
for pid in "$CH_PID" "$OV_PID" "$OB_PID"; do
  kill -0 "$pid" 2>/dev/null || exit 1
done
wait -n "$CH_PID" "$OV_PID" "$OB_PID"
