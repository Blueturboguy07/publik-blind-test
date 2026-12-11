#!/usr/bin/env python3
"""mk_round.py ROUND [only=app,app] [cells=app:os:persona,...]
Creates runs/ROUND/<session>/session.json + card.md (and a spare "-retry" folder) for each session of the round.
Prints the session list as JSON (the Workflow args)."""
import json, os, sys, time

ROOT = os.path.expanduser("~/publik-blind-test")
ACC = json.load(open(os.path.expanduser("~/.publik-blind-test/accounts.json")))
VIDEO = "https://archive.org/download/mission-status-briefing--day-13-9MWJi9BBznU/mission-status-briefing--day-13-9MWJi9BBznU.mp4"

OS = {
    "mac":      {"runner": "macos-26",         "computer": "a Mac laptop (Apple Silicon, macOS 26)", "files": "Documents and Movies",
                 "extra": "Use Chrome on this Mac. Safari is broken on this computer (a set-up effect)."},
    "macintel": {"runner": "macos-15-intel",   "computer": "an older Mac (Intel, macOS 15)", "files": "Documents and Movies", "extra": ""},
    "win":      {"runner": "windows-2025",     "computer": "a Windows PC", "files": "Documents and Videos", "extra": ""},
    "linux":    {"runner": "ubuntu-24.04",     "computer": "a Linux PC (Ubuntu 24.04 with the Xfce desktop)", "files": "Documents and Videos",
                 "extra": "The Applications menu is at the top left. It has a terminal and a file manager."},
    "linuxarm": {"runner": "ubuntu-24.04-arm", "computer": "a Linux PC with an ARM processor (Ubuntu 24.04 with the Xfce desktop)", "files": "Documents and Videos",
                 "extra": "The Applications menu is at the top left. It has a terminal and a file manager."},
}

PERSONA = {
    "p1": {"account": "A", "tries": "three",
           "who": "You are 27 and you work as an operations coordinator. You use a computer all day for email, documents and video calls. "
                  "You install a new app a few times a year. You read what the screen says before you click."},
    "p2": {"account": "B", "tries": "two",
           "who": "You are 20 and you are a college student. You are fast with a computer, but you do not read. You click the biggest button. "
                  "You skip every tutorial. You do not pay for an app before it has shown you a result."},
    "p3": {"account": "A", "tries": "two",
           "who": "You are 52 and you work as an office manager. You use email, a browser and Word. You do not know technical words. "
                  "A warning from the computer worries you. You follow the instructions on the screen word for word."},
}
LINUX_NOTE = " Your computer runs Ubuntu because a family member set it up. You can type a command in a terminal when a page gives you the exact command."

APPS = {
    "cue": {"name": "cue", "os": ["mac", "win", "linux"], "extra_os": ["macintel", "linuxarm"],
            "saw": "an app that floats over your screen during a meeting or an interview. It listens to the call and tells you what to say next. After the call it gives you a summary.",
            "want": "You have a practice job interview on a video call in a few minutes. You want the app to listen to the interviewer and help you answer. After the call you want the summary.",
            "have": "Your call: when you are ready, the action `call_start` starts the call. The interviewer then talks through your computer, as on a real call. "
                    "You answer aloud with `say \"...\"`. `call_stop` ends the call."},
    "whimprflow": {"name": "WhimprFlow", "os": ["mac", "win"], "extra_os": [],
                   "saw": "an app for people who are tired of typing. You hold a key, you talk, and your words appear as clean text in any app.",
                   "want": "You want to write two things by voice: a short email to your landlord about a broken heater (in the browser or an email window) and a to-do list for tomorrow (in a notes or text app).",
                   "have": "Your voice: `hold KEYS say \"...\"` holds the keys down while you talk, then lets go. `say \"...\"` talks with no key held."},
    "nitroai": {"name": "NitroAI", "os": ["mac", "win", "linux"], "extra_os": ["macintel"],
                "saw": "an app for students. It turns a lecture, a PDF or a video into notes, flashcards and quizzes, and you can chat with your material.",
                "want": "You have an exam on Friday. You want notes, flashcards and a quiz from your lecture PDF, and you want to ask it one question about the material.",
                "have": "Your lecture is in the Documents folder: \"BIOL 111 Lecture 9 - Cellular Respiration.pdf\"."},
    "jobleft": {"name": "jobleft", "os": ["mac", "win"], "extra_os": [],
                "saw": "an app for people who look for a job. It finds jobs, writes a separate resume for each job from your real experience, and tracks your applications.",
                "want": "You look for a customer success or customer onboarding job. You want a resume made for one specific job, and you want to see how it tracks an application.",
                "have": "Your resume is in the Documents folder: \"Jordan Reyes Resume.pdf\". Jordan Reyes is you."},
    "gspot": {"name": "GSpot", "os": ["mac", "win"], "extra_os": [],
              "saw": "a free app like Grammarly. It underlines spelling and grammar mistakes in every app where you type and it suggests the fix.",
              "want": "You make spelling mistakes when you type fast. You want it to catch them in a notes or text app and in the browser. "
                      "Type this, with the mistakes, as your test: \"I recieved you're email yesterday and I definately want to dicuss it farther. Their is two things we need too fix.\" "
                      "You also want to try any rewrite or tone help that it has.",
              "have": "Nothing special. You type."},
    "publikclip": {"name": "publikclip", "os": ["mac", "win"], "extra_os": [], "video": True,
                   "saw": "an app for creators. You give it a long video and it gives you short vertical clips with captions, ready for TikTok or Reels.",
                   "want": "You have a 20-minute talk and you want short clips with captions from it. You want to save one clip as a file.",
                   "have": "Your video is in the {vid} folder: \"town-hall-talk.mp4\" (20 minutes, one speaker at a time)."},
}

CARD = """# Session card

- Session folder (DIR): `{dir}`
- Your computer: {computer}. Your files are in {files}.
{extra}
## Who you are

{who}

## What you saw

In a short video on your phone you saw **{name}**: {saw}
The link under the video opened the page that is on your screen now.

## What you want today

{want}

## What you have

- {have}
- A publik account. You made it on your phone last week: email `{email}`, password `{password}`.
  {account_note}

## How long you try

You try {tries} times when something fails. Then you would stop (see "When you are stuck" in the rules).

## Budget

{steps} steps and {minutes} minutes. `bt` tells you where you are.
"""


SHORT_VIDEO = "https://github.com/Blueturboguy07/publik-blind-test/releases/download/fixtures-1/talk-6min.mp4"
OPT = {"video": None}


def make(round_, app, os_key, persona, stamp):
    a, o, p = dict(APPS[app]), OS[os_key], PERSONA[persona]
    if OPT["video"] == "short" and a.get("video"):
        # A cloud machine has no graphics chip: a 20-minute video needs more time than one session has.
        a["have"] = a["have"].replace("(20 minutes,", "(6 minutes,")
        a["want"] = a["want"].replace("a 20-minute talk", "a 6-minute piece of a talk")
    acc = ACC[p["account"]]
    out = []
    for suffix in ("", "-retry"):
        sid = "%s-%s-%s-%s-%s%s" % (round_, app, os_key, persona, stamp, suffix)
        d = os.path.join(ROOT, "runs", round_, sid)
        os.makedirs(d, exist_ok=True)
        s = {"session_id": sid, "repo": "Blueturboguy07/publik-blind-test", "runner": o["runner"], "start_url": "https://publikhq.com/" + app,
             "machine_minutes": 88, "minutes_budget": 70, "max_steps": 110, "audio": "yes", "video_url": (SHORT_VIDEO if OPT["video"] == "short" else VIDEO) if a.get("video") else "",
             "app": app, "os": os_key, "persona": persona, "account": p["account"]}
        if a.get("video") and os_key.startswith("mac") and OPT["video"] == "short":
            s["gh_api"] = "yes"  # see setup.sh: the shared address of a cloud Mac is always over GitHub's no-token limit
        if not os.path.exists(os.path.join(d, "session.json")):
            json.dump(s, open(os.path.join(d, "session.json"), "w"), indent=1)
        who = p["who"] + (LINUX_NOTE if os_key.startswith("linux") else "")
        note = ("It has some credit on it." if p["account"] == "A" else "You have never paid for anything on it.")
        open(os.path.join(d, "card.md"), "w").write(CARD.format(
            dir=d, computer=o["computer"], files=o["files"], extra=("- " + o["extra"] + "\n") if o["extra"] else "", who=who, name=a["name"], saw=a["saw"],
            want=a["want"], have=a["have"].format(vid="Movies" if os_key.startswith("mac") else "Videos"), email=acc["email"], password=acc["password"],
            account_note=note, tries=p["tries"], steps=s["max_steps"], minutes=s["minutes_budget"]))
        out.append(d)
    return {"id": "%s-%s-%s" % (app, os_key, persona), "app": app, "os": os_key, "persona": persona, "dir": out[0], "retry_dir": out[1]}


if __name__ == "__main__":
    round_ = sys.argv[1]
    only, cells = None, None
    for kv in sys.argv[2:]:
        k, v = kv.split("=", 1)
        if k == "only": only = v.split(",")
        if k == "cells": cells = [tuple(c.split(":")) for c in v.split(",")]
        if k == "video": OPT["video"] = v
    stamp = time.strftime("%m%d%H%M")
    plan = []
    if cells:
        plan = cells
    else:
        for app, a in APPS.items():
            if only and app not in only: continue
            for o in a["os"]:
                for p in ("p1", "p2", "p3"):
                    plan.append((app, o, p))
            for o in a["extra_os"]:
                plan.append((app, o, "p1"))
    # Mix the operating systems so that the Mac machines (5 at a time on GitHub) do not all start together.
    order = {"mac": 0, "win": 1, "linux": 2, "macintel": 3, "linuxarm": 4}
    buckets = {}
    for c in plan: buckets.setdefault(c[1], []).append(c)
    mixed = []
    while any(buckets.values()):
        for k in sorted(buckets, key=lambda k: order[k]):
            if buckets[k]: mixed.append(buckets[k].pop(0))
    sessions = [make(round_, *c, stamp) for c in mixed]
    json.dump(sessions, open(os.path.join(ROOT, "runs", round_, "sessions-%s.json" % stamp), "w"), indent=1)
    print(json.dumps(sessions))
