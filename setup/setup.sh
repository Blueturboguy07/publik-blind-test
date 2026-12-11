#!/bin/bash
# Machine setup for one blind test session.
# A clean GitHub runner is not a home computer. Where it can, this script puts the home behaviour back
# (Gatekeeper on, quarantine flag on downloads, a login password, a microphone) and writes what it found to out/facts.txt.
set -u
OS="$(uname -s)"; ROOT="$PWD"; OUT="$ROOT/out"; mkdir -p "$OUT"
FACTS="$OUT/facts.txt"; : > "$FACTS"
note() { echo "$*" | tee -a "$FACTS"; }

python -m pip install --quiet --disable-pip-version-check pyautogui pillow pyperclip || { echo "pip failed"; exit 1; }

case "$OS" in
Darwin)
  note "os: macOS $(sw_vers -productVersion) $(uname -m)"
  note "gatekeeper before: $(spctl --status 2>&1 | tr '\n' ' ')"
  note "quarantine default before: $(defaults read com.apple.LaunchServices LSQuarantine 2>&1 | tail -1)"
  sudo spctl --global-enable >/dev/null 2>&1 || sudo spctl --master-enable >/dev/null 2>&1
  defaults delete com.apple.LaunchServices LSQuarantine >/dev/null 2>&1
  note "gatekeeper after: $(spctl --status 2>&1 | tr '\n' ' ')"
  note "quarantine default after: $(defaults read com.apple.LaunchServices LSQuarantine 2>&1 | tail -1)"
  note "sip: $(csrutil status 2>&1)"
  note "display: $(system_profiler SPDisplaysDataType 2>/dev/null | grep -E 'Resolution' | head -1 | xargs)"
  if [ "${AUDIO:-yes}" = yes ]; then
    export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_CLEANUP=1 HOMEBREW_NO_ENV_HINTS=1
    { brew install --cask blackhole-2ch; brew install switchaudio-osx
      sudo launchctl kickstart -kp system/com.apple.audio.coreaudiod || sudo killall coreaudiod; sleep 4
      SwitchAudioSource -t input -s "BlackHole 2ch"; SwitchAudioSource -t output -s "BlackHole 2ch"; } >"$OUT/audio.log" 2>&1
    note "audio devices: $(SwitchAudioSource -a 2>&1 | tr '\n' ';')"
    note "audio input: $(SwitchAudioSource -c -t input 2>&1)"
    if SwitchAudioSource -a 2>/dev/null | grep -q "BlackHole 2ch"; then echo 'export MIC_PLAY_DEVICE="BlackHole 2ch"' >> "$OUT/env.sh"; fi
  fi
  # Screen: the runner starts at 1024x768. A laptop has more room.
  export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_CLEANUP=1 HOMEBREW_NO_ENV_HINTS=1
  brew install displayplacer >>"$OUT/audio.log" 2>&1
  DID="$(displayplacer list 2>/dev/null | grep -E '^Persistent screen id:' | head -1 | sed 's/.*: //')"
  [ -n "$DID" ] && displayplacer "id:$DID res:1600x900 hz:60 color_depth:7 scaling:off" >>"$OUT/audio.log" 2>&1
  note "display: $(displayplacer list 2>/dev/null | grep -E '^Resolution:' | head -1)"
  # A 1920 wide screen sent at 1280 makes small text hard to read: send it at 1440.
  displayplacer list 2>/dev/null | grep -E '^Resolution:' | head -1 | grep -q 1920 && echo 'export BRIDGE_MAXW=1440' >> "$OUT/env.sh"
  # The runner user's password is not known and cannot be changed (no secure token unlock). A home user types the
  # password in each "enter your password" dialog; here the same rights are given with no dialog.
  # The last two names are the ones that the Privacy & Security pane checks before it changes a switch
  # (found in the authd log: without them the pane shows "Enter your password to allow this").
  for r in system.preferences system.preferences.security system.preferences.privacy system.preferences.accessibility system.privilege.admin system.install.software system.install.apple-software com.apple.tcc.util.admin com.apple.DiskManagement.reserveKEK system.services.directory.configure; do
    sudo security authorizationdb write "$r" allow >/dev/null 2>&1
  done
  note "password dialogs: off (rights set to allow; the runner password is unknown)"
  # The Globe (fn) key does nothing here. A synthetic key event can look like a Globe press to macOS, and the
  # Emoji picker or Dictation then opens with no request from the tester.
  defaults write com.apple.HIToolbox AppleFnUsageType -int 0 >/dev/null 2>&1
  # cue keeps its window out of every screenshot on purpose. A person at the screen sees the window; the test
  # camera does not. cue's own switch turns that off for apps that start from now on.
  launchctl setenv CUE_NO_PROTECT 1 && note "capture protection: cue runs with its own switch CUE_NO_PROTECT=1, so the test camera sees cue's window as a person at the screen sees it. 'Hidden from screen shares' is not tested."
  if [ -n "${GH_API_TOKEN:-}" ]; then
    launchctl setenv GITHUB_TOKEN "$GH_API_TOKEN" && note "github api: apps get this run's read-only GitHub token (GITHUB_TOKEN), so the shared network address of the cloud machine does not hit GitHub's limit for calls with no token. An 'HTTP Error 403: rate limit exceeded' from GitHub is NOT tested in this session."
  fi
  # A home user's browser was opened before: no first-open question for the browser itself.
  xattr -dr com.apple.quarantine "/Applications/Google Chrome.app" 2>/dev/null
  # Safari paints nothing on the Apple Silicon runner (a limit of the virtual machine), so Chrome is the default
  # browser there. Apps that use the system web view paint correctly. The Intel runner keeps Safari.
  if [ "$(uname -m)" = arm64 ]; then
    brew install defaultbrowser >>"$OUT/audio.log" 2>&1
    ( defaultbrowser chrome >/dev/null 2>&1 & )
    for i in 1 2 3 4 5; do sleep 2
      osascript -e 'tell application "System Events" to tell process "CoreServicesUIAgent" to click (first button of window 1 whose name contains "Chrome")' >/dev/null 2>&1 && break
    done
    note "default browser: $(defaultbrowser 2>/dev/null | grep '\*' | xargs) (Safari is blank on this runner)"
    echo 'export MAC_BROWSER="Google Chrome"' >> "$OUT/env.sh"
  else
    note "default browser: Safari"
  fi
  mkdir -p "$HOME/Documents" "$HOME/Movies"
  cp fixtures/documents/* "$HOME/Documents/" 2>/dev/null
  DOCS="$HOME/Documents"; VID="$HOME/Movies"
  note "browsers: $(ls -d /Applications/Safari.app '/Applications/Google Chrome.app' /Applications/Firefox.app '/Applications/Microsoft Edge.app' 2>/dev/null | xargs -n1 basename | tr '\n' ' ')"
  ;;
Linux)
  note "os: $(. /etc/os-release; echo "$PRETTY_NAME") $(uname -m)"
  sudo apt-get update -qq >/dev/null 2>&1
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq xvfb xfce4 xfce4-terminal dbus-x11 pulseaudio pulseaudio-utils \
    espeak-ng xclip x11-utils x11-xserver-utils python3-tk mousepad >"$OUT/apt.log" 2>&1 || note "apt: FAILED (see apt.log)"
  note "libfuse2: $(dpkg -l 2>/dev/null | grep -E '^ii +libfuse2' | awk '{print $2}' | tr '\n' ' ')"
  note "userns restriction: $(sysctl -n kernel.apparmor_restrict_unprivileged_userns 2>&1)"
  note "browsers: $(command -v firefox google-chrome chromium chromium-browser 2>/dev/null | tr '\n' ' ')"
  mkdir -p "$HOME/Documents" "$HOME/Videos" "$HOME/Downloads" "$HOME/Desktop"
  cp fixtures/documents/* "$HOME/Documents/" 2>/dev/null
  DOCS="$HOME/Documents"; VID="$HOME/Videos"
  ;;
*)
  powershell -NoProfile -ExecutionPolicy Bypass -File setup/windows.ps1 "$FACTS"
  DOCS="$USERPROFILE/Documents"; VID="$USERPROFILE/Videos"
  mkdir -p "$DOCS" "$VID"
  cp fixtures/documents/* "$DOCS/" 2>/dev/null
  ;;
esac

# A long video with a speaker (public domain), for the video app only. Too large for the repository.
if [ -n "${VIDEO_URL:-}" ]; then
  if curl -fsSL --retry 3 --max-time 600 -o "$VID/town-hall-talk.mp4" "$VIDEO_URL"; then note "video: $(du -h "$VID/town-hall-talk.mp4" | cut -f1)"; else note "video: DOWNLOAD FAILED"; fi
fi
note "documents: $(ls "$DOCS" 2>/dev/null | tr '\n' ';')"
exit 0
