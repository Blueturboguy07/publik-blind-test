#!/usr/bin/env python3
"""Screen bridge for one blind test session.

Runs on the test machine (a clean GitHub runner). A remote tester sees the screen and uses the mouse and
keyboard through it. Nothing else: the tester gets no shell and no files.

Two tokens, both HMAC-SHA256 of the session id with BRIDGE_SECRET:
  agent token    -> /info, /act, /finish          (screen, mouse, keyboard, voice)
  operator token -> /exec, /file, /frames, /shutdown  (harness only: evidence and clean-up)
"""
import base64
import re
import glob
import hashlib
import hmac
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import threading
import uuid
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SYS = platform.system()  # Darwin | Windows | Linux
SECRET = os.environ["BRIDGE_SECRET"].encode()
SESSION = os.environ["SESSION_ID"]
PORT = int(os.environ.get("BRIDGE_PORT", "8765"))
OUT = os.path.abspath(os.environ.get("BRIDGE_OUT", "out"))
MAXW = int(os.environ.get("BRIDGE_MAXW", "1280"))
PASSWORD = os.environ.get("MACHINE_PASSWORD", "")
FRAME_EVERY = float(os.environ.get("BRIDGE_FRAME_EVERY", "4"))
T0 = time.time()

os.makedirs(os.path.join(OUT, "frames"), exist_ok=True)


def tok(role):
    return hmac.new(SECRET, (role + ":" + SESSION).encode(), hashlib.sha256).hexdigest()


AGENT, OPERATOR = tok("agent"), tok("operator")

import pyautogui  # noqa: E402
from PIL import Image, ImageDraw, ImageGrab  # noqa: E402

pyautogui.FAILSAFE = False
pyautogui.PAUSE = 0.04

LOCK = threading.Lock()       # one action list at a time
GRAB_LOCK = threading.Lock()  # one screen grab at a time
STATE = {"finished": False, "shutdown": False, "acts": 0, "call": None, "last_scale": 1.0}


def log(kind, **kw):
    kw.update(t=round(time.time() - T0, 2), kind=kind)
    with open(os.path.join(OUT, "bridge.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(kw, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- screen
def grab_full():
    """The whole screen at its real size, with the pointer drawn where the system does not draw it."""
    with GRAB_LOCK:
        if SYS == "Darwin":
            p = os.path.join(OUT, "_shot_%d.png" % threading.get_ident())
            subprocess.run(["screencapture", "-x", "-C", "-m", "-t", "png", p], timeout=40, check=True)
            im = Image.open(p).convert("RGB")
            im.load()
            os.remove(p)
            return im
        im = ImageGrab.grab().convert("RGB")
    try:
        lw, _ = pyautogui.size()
        f = im.width / float(lw)
        x, y = pyautogui.position()
        x, y = x * f, y * f
        d = ImageDraw.Draw(im)
        pts = [(x, y), (x, y + 17), (x + 4.5, y + 13), (x + 8, y + 20), (x + 10.5, y + 19), (x + 7, y + 12), (x + 12, y + 12)]
        d.polygon(pts, fill=(0, 0, 0), outline=(255, 255, 255))
    except Exception:
        pass
    return im


def shot_bytes(maxw=MAXW, quality=78, crop=None, track=True):
    """JPEG of the screen, at most maxw wide. Returns (bytes, width, height). crop = box in agent coordinates.
    track=True: this is the picture the tester sees, so its scale is the scale for the tester's next coordinates."""
    im = grab_full()
    lw, lh = pyautogui.size()
    if crop:
        s = STATE["last_scale"]  # agent pixel -> logical point
        f = im.width / float(lw)  # logical point -> real pixel
        x, y, w, h = [float(v) for v in crop]
        box = (int(x * s * f), int(y * s * f), int((x + w) * s * f), int((y + h) * s * f))
        box = (max(0, box[0]), max(0, box[1]), min(im.width, box[2]), min(im.height, box[3]))
        im = im.crop(box)
        if im.width > maxw:
            im = im.resize((maxw, int(im.height * maxw / im.width)), Image.LANCZOS)
    else:
        if im.width > maxw:
            im = im.resize((maxw, int(round(im.height * maxw / float(im.width)))), Image.LANCZOS)
        if track:
            STATE["last_scale"] = lw / float(im.width)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=quality, optimize=True)
    return b.getvalue(), im.width, im.height


def sampler():
    """A frame every few seconds, so a reviewer can see what happened between the tester's own looks."""
    n = 0
    while not STATE["shutdown"]:
        try:
            data, _, _ = shot_bytes(maxw=960, quality=45, track=False)
            n += 1
            with open(os.path.join(OUT, "frames", "%05d_%06d.jpg" % (n, int(time.time() - T0))), "wb") as f:
                f.write(data)
        except Exception as e:  # the session must not stop for a missed frame
            log("frame_error", error=str(e)[:200])
        try:
            unprotect_windows()
            if n % 10 == 1:
                collect_logs()
        except Exception as e:
            log("helper_error", error=str(e)[:200])
        time.sleep(FRAME_EVERY)


# ---------------------------------------------------------------- evidence: app logs
LOG_PATTERNS = {
    "Darwin": ["Library/Logs/*", "Library/Logs/*/*", "Library/Logs/*/*/*", "Library/Application Support/*/logs/*",
               "Library/Application Support/*/logs/*/*", "Library/Application Support/*/*.log"],
    "Linux": [".config/*/logs/*", ".config/*/logs/*/*", ".config/*/*.log", ".local/share/*/logs/*", ".local/share/*/logs/*/*",
              ".local/share/*/*.log", ".cache/*/logs/*", ".cache/*/*.log", ".xsession-errors"],
    "Windows": ["AppData/Roaming/*/logs/*", "AppData/Roaming/*/logs/*/*", "AppData/Roaming/*/*.log", "AppData/Local/*/logs/*",
                "AppData/Local/*/logs/*/*", "AppData/Local/*/*.log", "AppData/Local/CrashDumps/*"],
}
LOG_SKIP = re.compile(r"Microsoft|Packages|[/\\]Temp[/\\]|Homebrew|CoreSimulator|JetBrains|gvfs|actions-runner|hosted-compute|[/\\]pip[/\\]|npm-cache|Google[/\\]Chrome|Mozilla|Edge", re.I)


def collect_logs():
    """Copies the log files and crash reports that apps wrote during the session. It runs all through the session,
    because an uninstaller can delete them."""
    home = os.path.expanduser("~")
    dst = os.path.join(OUT, "applogs")
    n = 0
    for pat in LOG_PATTERNS.get(SYS, []):
        for f in glob.glob(os.path.join(home, pat)):
            try:
                if not os.path.isfile(f) or LOG_SKIP.search(f):
                    continue
                st = os.stat(f)
                if st.st_mtime < T0 - 5 or st.st_size == 0:
                    continue
                to = os.path.join(dst, os.path.relpath(f, home))
                if os.path.exists(to) and os.path.getmtime(to) >= st.st_mtime:
                    continue
                os.makedirs(os.path.dirname(to), exist_ok=True)
                with open(f, "rb") as src:
                    if st.st_size > 2000000:
                        src.seek(-2000000, 2)
                    data = src.read()
                with open(to, "wb") as o:
                    o.write(data)
                os.utime(to, (st.st_atime, st.st_mtime))
                n += 1
                if n >= 80:
                    return
            except Exception:
                pass


# ---------------------------------------------------------------- windows that hide from screen capture
UNPROTECTED = {}


def unprotect_windows():
    """Windows only. An app can keep its window out of every screenshot (display affinity). A person at the screen
    sees that window; the test camera does not. This sets the affinity of such a window back to normal, from inside
    the app's own process, so that the camera sees what a person sees. It changes nothing else in the app.
    Off while the file ~/.bridge-keep-protection exists (operator: a test of what a screen share sees)."""
    if os.path.exists(os.path.join(os.path.expanduser("~"), ".bridge-keep-protection")):
        return
    if SYS == "Darwin":
        return unprotect_windows_mac()
    if SYS != "Windows":
        return
    import ctypes
    import struct
    from ctypes import wintypes
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.VirtualAllocEx.restype = ctypes.c_void_p
    k32.VirtualAllocEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
    k32.WriteProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    k32.CreateRemoteThread.restype = wintypes.HANDLE
    k32.CreateRemoteThread.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.VirtualFreeEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.IsWow64Process.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    u32.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        aff = wintypes.DWORD(0)
        if u32.GetWindowDisplayAffinity(hwnd, ctypes.byref(aff)) and aff.value != 0:
            found.append(hwnd)
        return True

    u32.EnumWindows(each, 0)
    fn = ctypes.cast(u32.SetWindowDisplayAffinity, ctypes.c_void_p).value
    me = os.getpid()
    for hwnd in found:
        pid = wintypes.DWORD(0)
        u32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        if not pid.value or pid.value == me:
            continue
        key = (pid.value, int(hwnd or 0))
        UNPROTECTED[key] = UNPROTECTED.get(key, 0) + 1
        if UNPROTECTED[key] > 40:  # do not fight an app forever
            continue
        h = k32.OpenProcess(0x1F0FFF, False, pid.value)
        if not h:
            continue
        try:
            wow = wintypes.BOOL(0)
            k32.IsWow64Process(h, ctypes.byref(wow))
            if wow.value:
                continue  # a 32-bit app: leave it alone
            # sub rsp,28h; mov rcx,hwnd; xor edx,edx; mov rax,SetWindowDisplayAffinity; call rax; add rsp,28h; ret
            code = (b"\x48\x83\xEC\x28" + b"\x48\xB9" + struct.pack("<Q", int(hwnd)) + b"\x31\xD2" + b"\x48\xB8"
                    + struct.pack("<Q", fn) + b"\xFF\xD0" + b"\x48\x83\xC4\x28" + b"\xC3")
            mem = k32.VirtualAllocEx(h, None, len(code), 0x3000, 0x40)
            if not mem:
                continue
            wrote = ctypes.c_size_t(0)
            k32.WriteProcessMemory(h, mem, code, len(code), ctypes.byref(wrote))
            th = k32.CreateRemoteThread(h, None, 0, mem, None, 0, None)
            if th:
                k32.WaitForSingleObject(th, 3000)
                k32.CloseHandle(th)
            k32.VirtualFreeEx(h, mem, 0, 0x8000)
            if UNPROTECTED[key] == 1:
                log("unprotect", pid=pid.value, hwnd=int(hwnd))
                with open(os.path.join(OUT, "facts.txt"), "a") as f:
                    f.write("capture protection: a window of process %d keeps itself out of screenshots; the harness made it visible to the test camera\n" % pid.value)
        finally:
            k32.CloseHandle(h)


MAC_FIX = ('expr -l c -- (void)((void*(*)(void*,void*,void*,long))objc_msgSend)(((void*(*)(void*,void*))objc_msgSend)('
           '((void*(*)(void*,void*))objc_msgSend)((void*)objc_getClass("NSApplication"), (void*)sel_registerName("sharedApplication")), '
           '(void*)sel_registerName("windows")), (void*)sel_registerName("makeObjectsPerformSelector:withObject:"), '
           '(void*)sel_registerName("setSharingType:"), 1L)')


def unprotect_windows_mac():
    """macOS. A window with sharing type "none" is in no screenshot, but a person at the screen sees it. The window
    list tells which windows do this. For such an app, the debugger sets the sharing type of its windows back to
    normal, one call inside the app. The app stands still while the debugger is attached (10 to 60 s), so this runs
    a few times for one app at most, and facts.txt says when it ran. cue has its own switch (see setup.sh) and
    does not need this."""
    import Quartz
    now = time.time()
    todo = {}
    for w in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionAll, Quartz.kCGNullWindowID) or []:
        if int(w.get("kCGWindowSharingState", 1)) != 0:
            continue
        pid = int(w.get("kCGWindowOwnerPID", 0))
        if pid > 1 and pid != os.getpid():
            todo[pid] = str(w.get("kCGWindowOwnerName", ""))
    if todo and not MAC_BUSY.is_set():
        MAC_BUSY.set()  # the frames go on while the debugger works
        threading.Thread(target=mac_fix_worker, args=(todo, now), daemon=True).start()


MAC_BUSY = threading.Event()


def mac_fix_worker(todo, now):
    try:
        mac_fix(todo, now)
    except Exception as e:
        log("helper_error", error=str(e)[:200])
    finally:
        MAC_BUSY.clear()


def mac_fix(todo, now):
    for pid, owner in todo.items():
        st = UNPROTECTED.setdefault(pid, {"tries": 0, "last": 0.0})
        if st["tries"] >= 4 or now - st["last"] < 45:
            continue
        exe = subprocess.run(["ps", "-o", "comm=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        if not exe or exe.startswith(("/System/", "/usr/", "/sbin/", "/bin/", "/Library/Apple/")):
            st["tries"] = 99  # a part of macOS itself: leave it alone
            continue
        st["tries"] += 1
        st["last"] = now
        t0 = time.time()
        try:
            p = subprocess.run(["sudo", "-n", "lldb", "--no-lldbinit", "--batch", "-p", str(pid), "-o", MAC_FIX, "-o", "detach", "-o", "quit"],
                               capture_output=True, text=True, timeout=150)
            out = (p.stdout + p.stderr)[-300:]
        except Exception as e:
            out = "failed: %s" % str(e)[:200]
        st["last"] = time.time()
        log("unprotect", pid=pid, owner=owner, seconds=round(time.time() - t0, 1), out=out)
        with open(os.path.join(OUT, "facts.txt"), "a") as f:
            f.write("capture protection: a window of %s (process %d) keeps itself out of screenshots; the harness made it visible to the "
                    "test camera at %d s. The app stood still for %d s while the harness did this (a set-up effect, not an app fault).\n"
                    % (owner, pid, int(t0 - T0), int(time.time() - t0)))


# ---------------------------------------------------------------- input
KEYS = {
    "cmd": "command", "command": "command", "ctrl": "ctrl", "control": "ctrl", "alt": "alt", "option": "option",
    "opt": "option", "shift": "shift", "win": "win", "windows": "win", "super": "win", "meta": "win",
    "enter": "enter", "return": "enter", "esc": "esc", "escape": "esc", "del": "delete", "delete": "delete",
    "backspace": "backspace", "space": "space", "tab": "tab", "pgdn": "pagedown", "pgup": "pageup",
    "pagedown": "pagedown", "pageup": "pageup", "fn": "fn", "capslock": "capslock",
}


def keyname(k):
    k = k.strip().lower()
    k = KEYS.get(k, k)
    if SYS != "Darwin" and k == "command":
        k = "win"
    if SYS != "Darwin" and k == "option":
        k = "alt"
    return k


MAC_MODS = {"command": (0x37, 1 << 20), "shift": (0x38, 1 << 17), "option": (0x3A, 1 << 19), "alt": (0x3A, 1 << 19),
            "ctrl": (0x3B, 1 << 18)}


def mac_keys(keys, during=None):
    """Presses keys together on the Mac, then lets go in reverse order. Each event carries exactly the modifier
    keys that are down. pyautogui lets the system guess them, and macOS then sees a Globe (fn) press now and then:
    the Emoji picker or Dictation opens, and Spotlight and Force Quit do not."""
    import Quartz
    from pyautogui import _pyautogui_osx as osx
    src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
    flags, down = 0, []

    def post(code, is_down):
        e = Quartz.CGEventCreateKeyboardEvent(src, code, is_down)
        Quartz.CGEventSetFlags(e, flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, e)
        time.sleep(0.05)

    try:
        for k in keys:
            k = "command" if k == "win" else k
            if k in MAC_MODS:
                code, mask = MAC_MODS[k]
                flags |= mask
            else:
                # The Delete key of a Mac keyboard deletes to the left (Cmd+Delete = Move to Trash).
                k2 = {"delete": "backspace", "forwarddelete": "delete"}.get(k, k)
                code = osx.keyboardMapping.get(k2)
                if code is None:
                    code = osx.keyboardMapping.get(k2.lower())
                if code is None:
                    raise ValueError("unknown key %r" % k)
            down.append((k, code))
            post(code, True)
        if during:
            during()
    finally:
        for k, code in reversed(down):
            if k in MAC_MODS:
                flags &= ~MAC_MODS[k][1]
            post(code, False)


def to_screen(x, y):
    s = STATE["last_scale"]
    return int(round(float(x) * s)), int(round(float(y) * s))


def type_text(text):
    if all(32 <= ord(c) < 127 or c in "\n\t" for c in text):
        pyautogui.write(text, interval=0.012)
        return
    import pyperclip
    pyperclip.copy(text)
    time.sleep(0.15)
    if SYS == "Darwin":
        mac_keys(["command", "v"])
    else:
        pyautogui.hotkey("ctrl", "v")


SPEECH = []  # what was said aloud: (who, words)


def speech_log(who, text, result):
    SPEECH.append((who, text))
    try:
        with open(os.path.join(OUT, "speech.log"), "a", encoding="utf-8") as f:
            f.write("%6.0fs  %-12s %s  [%s]\n" % (time.time() - T0, who, text, result))
    except Exception:
        pass


def speak(text, voice=None, who="tester", room=False):
    """Somebody says something aloud. The machine's microphone hears it. room=True: it also comes out of the
    machine's speakers (the other person on a call)."""
    r = _speak(text, voice, room)
    speech_log(who, str(text)[:1200], r)
    return r


def _speak(text, voice=None, room=False):
    text = str(text)[:1200]
    try:
        if SYS == "Darwin":
            cmd = ["say"]
            if voice:
                cmd += ["-v", voice]
            dev = os.environ.get("MIC_PLAY_DEVICE")
            if dev:
                cmd += ["-a", dev]
            subprocess.run(cmd + [text], timeout=180)
        elif SYS == "Linux":
            wav = os.path.join(OUT, "_say_%d.wav" % threading.get_ident())
            subprocess.run(["espeak-ng", "-s", "150", "-v", voice or "en-us", "-w", wav, text], timeout=60)
            # On the Mac and on Windows the virtual cable is speaker and microphone in one. Here they are two
            # devices, so the other person's voice goes to both, as from loudspeakers in a room.
            extra = subprocess.Popen(["paplay", "--device=speaker", wav]) if room else None
            subprocess.run(["paplay", "--device=micsink", wav], timeout=180)
            if extra:
                extra.wait(timeout=30)
        else:
            ps = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                  + ("try { $s.SelectVoice('%s') } catch {}; " % voice if voice else "")
                  + "$s.Rate = 0; $s.Speak([Console]::In.ReadToEnd())")
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], input=text.encode("utf-8"), timeout=180)
        return "said"
    except Exception as e:
        return "speech failed: %s" % str(e)[:160]


CALL_SCRIPT = [
    ("a", "Hi, thanks for joining. Can you hear me okay?"),
    ("b", "Yes, I can hear you. Thanks for making the time today."),
    ("a", "Great. So, we are looking for someone to lead our customer onboarding. Can you tell me about a time you improved an onboarding process?"),
    ("b", "Sure. Give me one second to think about the best example."),
    ("a", "Take your time. I would also like to hear which numbers you used to measure the result."),
    ("a", "While you think, here is some context. Our new customers take fourteen days to finish setup, and thirty percent of them stop before the end."),
    ("a", "We want to cut that time in half by the end of March. What would you do in your first thirty days?"),
    ("b", "That is a good question."),
    ("a", "One more thing. The budget for tools is five thousand dollars a quarter, and the team is three people. How would you spend it?"),
    ("a", "And finally, what questions do you have for me about the role or the team?"),
]
VOICES = {
    "Darwin": {"a": "Samantha", "b": "Daniel"},
    "Linux": {"a": "en-us+f3", "b": "en-gb+m3"},
    "Windows": {"a": "Microsoft Zira Desktop", "b": "Microsoft David Desktop"},
}


CALL_FOLLOW = [
    ("a", "Thanks. Can you tell me more about how you did that?"),
    ("a", "Okay. Which part of that work was the hardest, and why?"),
    ("b", "Let me think about that for a moment."),
    ("a", "How did you know that the change worked? Which number moved?"),
    ("a", "If you could do that project again, what would you change?"),
    ("a", "How do you decide what to do first when three customers need help at the same time?"),
    ("b", "Good question."),
    ("a", "Tell me about a time you did not agree with your manager. What did you do?"),
]


def call_loop(stop):
    """A recorded meeting: two people talk, with pauses, until the tester ends the call."""
    i = 0
    while not stop.is_set() and not STATE["shutdown"]:
        if i < len(CALL_SCRIPT):
            who, line = CALL_SCRIPT[i]
        else:  # the script is over and the call still runs: follow-up questions, with time to answer
            who, line = CALL_FOLLOW[(i - len(CALL_SCRIPT)) % len(CALL_FOLLOW)]
            if stop.wait(14):
                break
        # "a" is the other person (heard from the speakers and by the microphone). "b" is the tester's own person
        # with short filler lines (microphone only).
        speak(line, VOICES.get(SYS, {}).get(who), who="call:other" if who == "a" else "call:you", room=(who == "a"))
        i += 1
        stop.wait(2.5 if who == "a" else 4.0)


def do_action(a):
    kind = a.get("a")
    if kind == "click":
        x, y = to_screen(a["x"], a["y"])
        n = int(a.get("count", 1))
        pyautogui.moveTo(x, y, duration=0.15)
        if SYS == "Darwin" and n > 1 and a.get("button", "left") == "left":
            # pyautogui sends two single clicks on macOS. The Finder opens a file only when the second click
            # carries click count 2.
            import Quartz
            for i in range(1, n + 1):
                for kind_ in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
                    e = Quartz.CGEventCreateMouseEvent(None, kind_, (x, y), Quartz.kCGMouseButtonLeft)
                    Quartz.CGEventSetIntegerValueField(e, Quartz.kCGMouseEventClickState, i)
                    Quartz.CGEventPost(Quartz.kCGHIDEventTap, e)
                    time.sleep(0.03)
                time.sleep(0.08)
        else:
            pyautogui.click(x=x, y=y, clicks=n, interval=0.09, button=a.get("button", "left"))
        return "%sclicked %s %d,%d" % ({2: "double-", 3: "triple-"}.get(n, ""), a.get("button", "left"), a["x"], a["y"])
    if kind == "move":
        x, y = to_screen(a["x"], a["y"])
        pyautogui.moveTo(x, y, duration=0.2)
        return "moved"
    if kind == "drag":
        x, y = to_screen(a["x"], a["y"])
        x2, y2 = to_screen(a["x2"], a["y2"])
        dur = min(float(a.get("seconds", 1.2)), 10)
        if SYS == "Darwin":
            # macOS needs "dragged" events between down and up. Plain "moved" events with the button down do not drag.
            import Quartz

            def post(kind_, px, py):
                e = Quartz.CGEventCreateMouseEvent(None, kind_, (px, py), Quartz.kCGMouseButtonLeft)
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, e)

            post(Quartz.kCGEventMouseMoved, x, y)
            time.sleep(0.2)
            post(Quartz.kCGEventLeftMouseDown, x, y)
            time.sleep(0.4)  # the Finder starts a drag only after a short hold
            n = 40
            for i in range(1, n + 1):
                post(Quartz.kCGEventLeftMouseDragged, x + (x2 - x) * i / n, y + (y2 - y) * i / n)
                time.sleep(dur / n)
            time.sleep(0.6)  # rest on the target so that it takes the drop
            post(Quartz.kCGEventLeftMouseDragged, x2, y2)
            time.sleep(0.1)
            post(Quartz.kCGEventLeftMouseUp, x2, y2)
        else:
            pyautogui.moveTo(x, y, duration=0.15)
            pyautogui.mouseDown()
            time.sleep(0.3)
            pyautogui.moveTo((x + x2) // 2, (y + y2) // 2, duration=dur / 2)
            pyautogui.moveTo(x2, y2, duration=dur / 2)
            time.sleep(0.4)
            pyautogui.mouseUp()
        return "dragged"
    if kind == "scroll":
        if "x" in a:
            x, y = to_screen(a["x"], a["y"])
            pyautogui.moveTo(x, y, duration=0.1)
        dy = int(a.get("dy", -5))
        step = 1 if dy > 0 else -1
        for _ in range(abs(dy)):
            pyautogui.scroll(step * (120 if SYS == "Windows" else 3 if SYS == "Linux" else 4))
            time.sleep(0.03)
        return "scrolled %d" % dy
    if kind == "type":
        type_text(str(a["text"]))
        return "typed %d characters" % len(str(a["text"]))
    if kind == "key":
        keys = [keyname(k) for k in str(a["keys"]).split("+")]
        if SYS == "Darwin":
            mac_keys(keys)
        else:
            pyautogui.hotkey(*keys, interval=0.05)
        return "pressed " + "+".join(keys)
    if kind == "hold":
        keys = [keyname(k) for k in str(a["keys"]).split("+")]
        said = []

        def during():
            time.sleep(0.35)
            if a.get("say"):
                said.append(speak(a["say"]))
            time.sleep(min(float(a.get("seconds", 0.4 if a.get("say") else 2)), 60))

        if SYS == "Darwin":
            mac_keys(keys, during)
        else:
            for k in keys:
                pyautogui.keyDown(k)
            try:
                during()
            finally:
                for k in reversed(keys):
                    pyautogui.keyUp(k)
        r = said[0] if said else None
        return "held " + "+".join(keys) + (" and " + r if r else "")
    if kind == "say":
        return speak(a["text"])
    if kind == "wait":
        time.sleep(min(float(a.get("seconds", 2)), 60))
        return "waited"
    if kind == "password":
        if not PASSWORD:
            return "this computer has no password"
        type_text(PASSWORD)
        return "typed the computer's password"
    if kind == "call_start":
        if STATE["call"] is None:
            stop = threading.Event()
            threading.Thread(target=call_loop, args=(stop,), daemon=True).start()
            STATE["call"] = stop
        return "the call is running: the other person talks now"
    if kind == "call_stop":
        if STATE["call"] is not None:
            STATE["call"].set()
            STATE["call"] = None
        return "the call ended"
    if kind == "zoom":
        return "zoom"
    raise ValueError("unknown action %r" % kind)


def run_actions(actions, settle=0.9):
    results, crop = [], None
    with LOCK:
        for a in actions[:12]:
            try:
                r = do_action(a)
                if a.get("a") == "zoom":
                    crop = (a["x"], a["y"], a["w"], a["h"])
                results.append(r)
            except Exception as e:
                results.append("FAILED %s: %s" % (a.get("a"), str(e)[:200]))
                break
        STATE["acts"] += 1
        time.sleep(settle)
        if crop:
            data, w, h = shot_bytes(crop=crop, quality=88)
        else:
            data, w, h = shot_bytes()
    log("act", n=STATE["acts"], actions=[{k: (v if k != "text" or len(str(v)) < 300 else str(v)[:300] + "...") for k, v in a.items()} for a in actions], results=results)
    heard = [t for who, t in SPEECH[STATE.get("heard", 0):] if who == "call:other"]
    STATE["heard"] = len(SPEECH)
    return {"ok": True, "n": STATE["acts"], "results": results, "w": w, "h": h, "zoomed": bool(crop), "heard": heard,
            "elapsed": int(time.time() - T0), "jpeg_b64": base64.b64encode(data).decode()}


# ---------------------------------------------------------------- one run per request id
ID_LOCK = threading.Lock()
INFLIGHT = {}  # request id -> Event, while its actions run
DONE = {}      # request id -> answer (the last few)


def act_worker(rid, actions, settle):
    try:
        resp = run_actions(actions, settle)
    except Exception as e:
        log("act_error", error=str(e)[:400])
        resp = {"error": str(e)[:400]}
    with ID_LOCK:
        DONE[rid] = resp
        while len(DONE) > 4:
            DONE.pop(next(iter(DONE)))
        ev = INFLIGHT.pop(rid, None)
    if ev:
        ev.set()


# ---------------------------------------------------------------- http
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def role(self):
        got = (self.headers.get("Authorization") or "").replace("Bearer ", "").strip()
        if hmac.compare_digest(got, OPERATOR):
            return "operator"
        if hmac.compare_digest(got, AGENT):
            return "agent"
        return None

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/health":
            return self.send(200, "ok", "text/plain")
        role = self.role()
        if not role:
            return self.send(401, {"error": "no"})
        if u.path == "/info":
            lw, lh = pyautogui.size()
            return self.send(200, {"session": SESSION, "system": SYS, "release": platform.platform(), "machine": platform.machine(),
                                   "screen": [lw, lh], "elapsed": int(time.time() - T0), "acts": STATE["acts"],
                                   "finished": STATE["finished"]})
        if role != "operator":
            return self.send(403, {"error": "operator only"})
        if u.path == "/frames":
            b = io.BytesIO()
            with tarfile.open(fileobj=b, mode="w") as t:
                t.add(os.path.join(OUT, "frames"), arcname="frames")
                if os.path.exists(os.path.join(OUT, "bridge.jsonl")):
                    t.add(os.path.join(OUT, "bridge.jsonl"), arcname="bridge.jsonl")
            return self.send(200, b.getvalue(), "application/x-tar")
        if u.path == "/applogs":
            try:
                collect_logs()
            except Exception:
                pass
            b = io.BytesIO()
            with tarfile.open(fileobj=b, mode="w:gz") as t:
                for name in ("applogs", "speech.log", "facts.txt", "bridge.log", "tunnel.log"):
                    if os.path.exists(os.path.join(OUT, name)):
                        t.add(os.path.join(OUT, name), arcname=name)
            return self.send(200, b.getvalue(), "application/gzip")
        if u.path == "/file":
            p = parse_qs(u.query).get("path", [""])[0]
            if not os.path.isfile(p):
                return self.send(404, {"error": "no file"})
            with open(p, "rb") as f:
                return self.send(200, f.read(60 * 1024 * 1024), "application/octet-stream")
        return self.send(404, {"error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        role = self.role()
        if not role:
            return self.send(401, {"error": "no"})
        try:
            req = self.body()
        except Exception:
            return self.send(400, {"error": "bad json"})
        if u.path == "/act":
            if STATE["finished"] and role != "operator":
                return self.send(409, {"error": "the session is finished"})
            rid = str(req.get("id") or uuid.uuid4().hex)
            with ID_LOCK:
                resp = DONE.get(rid)
                ev = None
                if resp is None:
                    ev = INFLIGHT.get(rid)
                    if ev is None:  # first time: run it on its own thread, so a cut connection cannot run it again
                        ev = INFLIGHT[rid] = threading.Event()
                        threading.Thread(target=act_worker, args=(rid, req.get("actions") or [], float(req.get("settle", 0.9))), daemon=True).start()
            if resp is None:
                ev.wait(35)  # shorter than every tunnel's request limit
                with ID_LOCK:
                    resp = DONE.get(rid)
            if resp is None:
                return self.send(202, {"pending": True})
            if "results" not in resp:
                return self.send(500, resp)
            return self.send(200, resp)
        if u.path == "/finish":
            STATE["finished"] = True
            if STATE["call"] is not None:
                STATE["call"].set()
            log("finish", status=str(req.get("status", ""))[:500])
            return self.send(200, {"ok": True})
        if role != "operator":
            return self.send(403, {"error": "operator only"})
        if u.path == "/exec":
            try:
                bash = shutil.which("bash")
                if SYS == "Windows" and not req.get("bash"):
                    p = subprocess.run(req["cmd"], shell=True, capture_output=True, timeout=float(req.get("timeout", 120)))
                else:
                    p = subprocess.run([bash, "-lc", req["cmd"]], capture_output=True, timeout=float(req.get("timeout", 120)))
                return self.send(200, {"rc": p.returncode, "out": p.stdout.decode("utf-8", "replace")[-200000:],
                                       "err": p.stderr.decode("utf-8", "replace")[-20000:]})
            except Exception as e:
                return self.send(200, {"rc": -1, "out": "", "err": str(e)[:2000]})
        if u.path == "/shutdown":
            STATE["finished"] = STATE["shutdown"] = True
            open(os.path.join(OUT, "finished"), "w").write("done\n")
            return self.send(200, {"ok": True})
        return self.send(404, {"error": "not found"})


if __name__ == "__main__":
    try:
        data, w, h = shot_bytes()
        log("start", system=SYS, screen=list(pyautogui.size()), shot=[w, h], bytes=len(data))
        print("bridge: first screenshot %dx%d, %d bytes" % (w, h, len(data)), flush=True)
    except Exception as e:
        print("bridge: FIRST SCREENSHOT FAILED: %s" % e, flush=True)
        log("start_error", error=str(e)[:500])
    threading.Thread(target=sampler, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print("bridge: listening on 127.0.0.1:%d" % PORT, flush=True)
    limit = float(os.environ.get("SESSION_MINUTES", "75")) * 60
    while not STATE["shutdown"] and time.time() - T0 < limit:
        time.sleep(1)
    open(os.path.join(OUT, "finished"), "w").write("done\n")
    print("bridge: stop after %d s, %d action lists" % (time.time() - T0, STATE["acts"]), flush=True)
