#!/bin/bash
# Start the desktop (Linux), the screen bridge and the tunnel. Writes the tunnel address to out/url.txt.
# The address is public. It is useless without the session token, which is never printed.
set -u
OS="$(uname -s)"; ROOT="$PWD"; OUT="$ROOT/out"; mkdir -p "$OUT"
export BRIDGE_OUT="$OUT" BRIDGE_PORT=8765
[ -f "$OUT/env.sh" ] && . "$OUT/env.sh"

case "$OS" in
Linux)
  export DISPLAY=:99
  touch "$HOME/.Xauthority"
  nohup Xvfb :99 -screen 0 1280x800x24 -nolisten tcp >"$OUT/xvfb.log" 2>&1 &
  sleep 2
  export XDG_RUNTIME_DIR="/run/user/$(id -u)"; [ -d "$XDG_RUNTIME_DIR" ] || { export XDG_RUNTIME_DIR="/tmp/xdg-$(id -u)"; mkdir -p "$XDG_RUNTIME_DIR"; chmod 700 "$XDG_RUNTIME_DIR"; }
  eval "$(dbus-launch --sh-syntax)"; export DBUS_SESSION_BUS_ADDRESS
  export XDG_CURRENT_DESKTOP=XFCE XDG_SESSION_TYPE=x11
  if [ "${AUDIO:-yes}" = yes ]; then
    { pulseaudio --start --exit-idle-time=-1; sleep 1
      pactl load-module module-null-sink sink_name=speaker sink_properties=device.description=Speakers
      pactl load-module module-null-sink sink_name=micsink sink_properties=device.description=MicFeed
      pactl load-module module-remap-source master=micsink.monitor source_name=mic source_properties=device.description=Microphone
      pactl set-default-sink speaker; pactl set-default-source mic; pactl info | grep -E "Default (Sink|Source)"; } >"$OUT/audio.log" 2>&1
    echo "audio: $(grep -E 'Default' "$OUT/audio.log" | tr '\n' ' ')" >> "$OUT/facts.txt"
  fi
  nohup startxfce4 >"$OUT/xfce.log" 2>&1 &
  sleep 8
  { echo "export DISPLAY=$DISPLAY"; echo "export XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR"; echo "export DBUS_SESSION_BUS_ADDRESS='$DBUS_SESSION_BUS_ADDRESS'"; } >> "$OUT/env.sh"
  nohup python bridge/bridge.py >"$OUT/bridge.log" 2>&1 &
  ;;
Darwin)
  nohup python bridge/bridge.py >"$OUT/bridge.log" 2>&1 &
  # macOS asks if "Python" (the bridge) may find devices on the local network. That question is from the harness.
  ( for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do sleep 3
      osascript -e 'tell application "System Events" to tell process "UserNotificationCenter" to click button "Allow" of window 1' >/dev/null 2>&1
    done ) >/dev/null 2>&1 &
  ;;
*)
  powershell -NoProfile -Command "Start-Process python -ArgumentList 'bridge/bridge.py' -RedirectStandardOutput 'out/bridge.log' -RedirectStandardError 'out/bridge.err' -WindowStyle Hidden"
  ;;
esac

for i in $(seq 1 90); do curl -fsS http://127.0.0.1:8765/health >/dev/null 2>&1 && break; sleep 1; done
curl -fsS http://127.0.0.1:8765/health >/dev/null 2>&1 || { echo "bridge did not start"; cat "$OUT/bridge.log" "$OUT/bridge.err" 2>/dev/null | tail -40; exit 1; }
cat "$OUT/bridge.log" 2>/dev/null | head -5

# Tunnel
V=2026.12.0; B="https://github.com/cloudflare/cloudflared/releases/download/$V"
case "$OS-$(uname -m)" in
  Darwin-arm64)  curl -fsSL --retry 3 "$B/cloudflared-darwin-arm64.tgz" | tar xz -C "$OUT"; CF="$OUT/cloudflared" ;;
  Darwin-*)      curl -fsSL --retry 3 "$B/cloudflared-darwin-amd64.tgz" | tar xz -C "$OUT"; CF="$OUT/cloudflared" ;;
  Linux-aarch64) curl -fsSL --retry 3 -o "$OUT/cloudflared" "$B/cloudflared-linux-arm64"; CF="$OUT/cloudflared" ;;
  Linux-*)       curl -fsSL --retry 3 -o "$OUT/cloudflared" "$B/cloudflared-linux-amd64"; CF="$OUT/cloudflared" ;;
  *)             curl -fsSL --retry 3 -o "$OUT/cloudflared.exe" "$B/cloudflared-windows-amd64.exe"; CF="$OUT/cloudflared.exe" ;;
esac
chmod +x "$CF" 2>/dev/null
URL=""
for try in 1 2 3 4 5; do
  : > "$OUT/tunnel.log"
  case "$OS" in
    Darwin|Linux) nohup "$CF" tunnel --no-autoupdate --url http://127.0.0.1:8765 >"$OUT/tunnel.log" 2>&1 & ;;
    *) powershell -NoProfile -Command "Start-Process '$(cygpath -w "$CF")' -ArgumentList 'tunnel','--no-autoupdate','--url','http://127.0.0.1:8765' -RedirectStandardOutput 'out/tunnel.out' -RedirectStandardError 'out/tunnel.log' -WindowStyle Hidden" ;;
  esac
  for i in $(seq 1 60); do
    URL="$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$OUT/tunnel.log" 2>/dev/null | head -1)"
    # "Registered tunnel connection" = the tunnel is up. Do not look the new name up from this machine:
    # a lookup that is too early is remembered as "no such name" and every later check fails.
    [ -n "$URL" ] && grep -q "Registered tunnel connection" "$OUT/tunnel.log" 2>/dev/null && break
    URL=""; sleep 1
  done
  [ -n "$URL" ] && break
  echo "tunnel $try: not up"; tail -5 "$OUT/tunnel.log"
  case "$OS" in Darwin|Linux) pkill -f "cloudflared tunnel" ;; *) taskkill //F //IM cloudflared.exe >/dev/null 2>&1 ;; esac
  sleep $((try * 12))
done
[ -n "$URL" ] || { echo "no tunnel"; exit 1; }
echo "$URL" > "$OUT/url.txt"
echo "tunnel ready"

# The tester starts at the app's page, as after a click on the link under a video.
case "$OS" in
  Darwin) sleep 20   # let the harness question go away first
          if [ -n "${MAC_BROWSER:-}" ]; then open -a "$MAC_BROWSER" --args --no-first-run --no-default-browser-check "$START_URL"; else open "$START_URL"; fi ;;
  Linux)  BR="$(command -v firefox google-chrome chromium 2>/dev/null | head -1)"; [ -n "$BR" ] && nohup "$BR" "$START_URL" >"$OUT/browser.log" 2>&1 & ;;
  *)      powershell -NoProfile -Command "Start-Process '$START_URL'" ;;
esac
exit 0
