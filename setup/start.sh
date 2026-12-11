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
  # Start the desktop from the home folder: a terminal then opens in ~, as on a home PC, not in the harness folder.
  (cd "$HOME" && nohup startxfce4 >"$OUT/xfce.log" 2>&1 &)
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
URL=""; PROVIDER=""
kill_tunnel() {
  case "$OS" in
    Darwin|Linux) pkill -f "cloudflared tunnel" 2>/dev/null; pkill -f "ssh .*-R" 2>/dev/null ;;
    *) taskkill //F //IM cloudflared.exe >/dev/null 2>&1; taskkill //F //IM ssh.exe >/dev/null 2>&1 ;;
  esac
  return 0
}

# Provider 1: Cloudflare quick tunnel. It answers 429 on some runner addresses (seen on the Mac runners), so: two tries only.
tunnel_cf() {
  local try
  for try in 1 2; do
    : > "$OUT/tunnel.log"
    case "$OS" in
      Darwin|Linux) nohup "$CF" tunnel --no-autoupdate --url http://127.0.0.1:8765 >"$OUT/tunnel.log" 2>&1 & ;;
      *) powershell -NoProfile -Command "Start-Process '$(cygpath -w "$CF")' -ArgumentList 'tunnel','--no-autoupdate','--url','http://127.0.0.1:8765' -RedirectStandardOutput 'out/tunnel.out' -RedirectStandardError 'out/tunnel.log' -WindowStyle Hidden" ;;
    esac
    for i in $(seq 1 45); do
      URL="$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$OUT/tunnel.log" 2>/dev/null | head -1)"
      # "Registered tunnel connection" = the tunnel is up. Do not look the new name up from this machine:
      # a lookup that is too early is remembered as "no such name" and every later check fails.
      [ -n "$URL" ] && grep -q "Registered tunnel connection" "$OUT/tunnel.log" 2>/dev/null && return 0
      URL=""
      grep -q "failed with status 429" "$OUT/tunnel.log" 2>/dev/null && break
      sleep 1
    done
    echo "cloudflare $try: not up"; tail -3 "$OUT/tunnel.log"; kill_tunnel
    sleep 6
  done
  return 1
}

# Providers 2 and 3: a reverse tunnel over ssh. The address comes on the ssh output.
tunnel_ssh() {  # tunnel_ssh NAME ADDRESS-PATTERN SSH-ARGUMENTS...
  local name="$1" re="$2" try; shift 2
  for try in 1 2; do
    : > "$OUT/tunnel.log"; : > "$OUT/tunnel.out"
    case "$OS" in
      Darwin|Linux) nohup sh -c 'tail -f /dev/null | ssh "$@"' sh "$@" >"$OUT/tunnel.log" 2>&1 & ;;
      *) local list="" a; for a in "$@"; do list="$list,'$a'"; done
         powershell -NoProfile -Command "Start-Process ssh -ArgumentList ${list#,} -RedirectStandardOutput 'out/tunnel.out' -RedirectStandardError 'out/tunnel.log' -WindowStyle Hidden" ;;
    esac
    for i in $(seq 1 40); do
      URL="$(cat "$OUT/tunnel.log" "$OUT/tunnel.out" 2>/dev/null | tr -d '\r' | grep -Eo "$re" | head -1)"
      [ -n "$URL" ] && { URL="https://${URL#https://}"; break; }
      sleep 1
    done
    if [ -n "$URL" ]; then
      for i in $(seq 1 10); do curl -fsS -m 8 "$URL/health" >/dev/null 2>&1 && return 0; sleep 3; done
      echo "$name $try: the address came but it does not answer ($URL)"
    else
      echo "$name $try: no address"; cat "$OUT/tunnel.log" "$OUT/tunnel.out" 2>/dev/null | tail -4
    fi
    URL=""; kill_tunnel; sleep 5
  done
  return 1
}
SSHO="-o StrictHostKeyChecking=no -o ServerAliveInterval=30 -o ServerAliveCountMax=4 -o ExitOnForwardFailure=yes -o ConnectTimeout=20"
for PROVIDER in ${TUNNEL_ORDER:-cloudflare pinggy localhostrun}; do
  case "$PROVIDER" in
    cloudflare)   tunnel_cf && break ;;
    localhostrun) tunnel_ssh localhostrun '[a-z0-9]+(\.app)?\.lhr\.life' $SSHO -R 80:127.0.0.1:8765 nokey@localhost.run && break ;;
    pinggy)       tunnel_ssh pinggy 'https://[a-z0-9]+-[0-9]+-[0-9]+-[0-9]+-[0-9]+\.[a-z0-9.-]*pinggy[a-z0-9.-]*' $SSHO -p 443 -R0:127.0.0.1:8765 free.pinggy.io && break ;;
  esac
  URL=""
done
[ -n "$URL" ] || { echo "no tunnel"; exit 1; }
echo "$URL" > "$OUT/url.txt"
echo "tunnel: $PROVIDER" >> "$OUT/facts.txt"
echo "tunnel ready ($PROVIDER)"

# The tester starts at the app's page, as after a click on the link under a video.
case "$OS" in
  Darwin) sleep 20   # let the harness question go away first
          if [ -n "${MAC_BROWSER:-}" ]; then open -a "$MAC_BROWSER" --args --no-first-run --no-default-browser-check "$START_URL"; else open "$START_URL"; fi ;;
  Linux)  BR="$(command -v firefox google-chrome chromium 2>/dev/null | head -1)"; [ -n "$BR" ] && nohup "$BR" "$START_URL" >"$OUT/browser.log" 2>&1 & ;;
  *)      powershell -NoProfile -Command "Start-Process '$START_URL'" ;;
esac
exit 0
