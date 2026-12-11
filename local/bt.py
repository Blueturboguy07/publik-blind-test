#!/usr/bin/env python3
"""bt: the tester's side of a blind test session.

  bt.py start  DIR                     start the test machine (run again while it says WAITING)
  bt.py look   DIR                     take a screenshot
  bt.py act    DIR <action> [then <action> ...]
  bt.py note   DIR <kind> <0-3> "text" write down a thought (kind: thought | confusion | blocker | bug | good)
  bt.py finish DIR "what happened"     end the session

Actions (coordinates are pixels in the last full screenshot):
  click X Y [right|double|triple]      move X Y            drag X1 Y1 X2 Y2
  scroll X Y DY (DY < 0 = down)        type "text"         key cmd+space
  hold KEYS [SECONDS] [say "text"]     say "text"          wait SECONDS
  password                             call_start          call_stop
  zoom X Y W H                         (a sharp close-up of one part of the screen; changes nothing)

Operator only (harness, not the tester):  bt.py op DIR exec "command" | bt.py op DIR file REMOTE LOCAL
"""
import base64
import hashlib
import hmac
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

SECRET_FILE = os.path.expanduser("~/.publik-blind-test/secret")
REPO_DEFAULT = "Blueturboguy07/publik-blind-test"


def load(d):
    with open(os.path.join(d, "session.json")) as f:
        return json.load(f)


def save(d, s):
    tmp = os.path.join(d, "session.json.tmp")
    with open(tmp, "w") as f:
        json.dump(s, f, indent=1)
    os.replace(tmp, os.path.join(d, "session.json"))


def token(s, role="agent"):
    secret = open(SECRET_FILE).read().strip().encode()
    return hmac.new(secret, (role + ":" + s["session_id"]).encode(), hashlib.sha256).hexdigest()


def http(s, method, path, body=None, role="agent", timeout=240, raw=False, tries=4):
    """One request to the test machine. Uses curl with DNS over HTTPS: a new tunnel name that was looked up
    too early stays "unknown" in the system resolver for a long time, and that must not lose a session."""
    data = json.dumps(body).encode() if body is not None else None
    last = None
    i, pending_until = 0, time.time() + 900
    while i < tries:
        i += 1
        for doh in (True, False):
            cmd = ["curl", "-sS", "-m", str(int(timeout)), "-X", method, "-H", "Authorization: Bearer " + token(s, role),
                   "-H", "User-Agent: blind-test/1", "-o", "-", "-w", "\n%{http_code}"]
            if doh:
                cmd += ["--doh-url", "https://cloudflare-dns.com/dns-query"]
            if data is not None:
                cmd += ["-H", "Content-Type: application/json", "--data-binary", "@-"]
            p = subprocess.run(cmd + [s["url"] + path], input=data, capture_output=True)
            if p.returncode != 0:
                last = "curl %d %s" % (p.returncode, p.stderr.decode("utf-8", "replace")[:160])
                continue
            out, _, code = p.stdout.rpartition(b"\n")
            code = int(code or 0)
            if code == 200:
                return out if raw else json.loads(out)
            if code == 202 and time.time() < pending_until:
                # The machine still runs this request (a long wait). Ask again with the same id: it runs only once.
                i -= 1
                last = "still running"
                break
            txt = out[:300].decode("utf-8", "replace")
            if code in (401, 403, 404, 409):
                raise SystemExit("machine answered %d: %s" % (code, txt))
            last = "%d %s" % (code, txt)
            break
        if last != "still running":
            time.sleep(3 + 4 * (i - 1))
    raise SystemExit("NO ANSWER from the test machine after %d tries (%s). If this repeats, the machine is gone: write your notes and stop." % (tries, last))


def gh(*a, check=True):
    p = subprocess.run(["gh", *a], capture_output=True, text=True)
    if check and p.returncode != 0:
        raise SystemExit("gh %s failed: %s" % (" ".join(a[:3]), p.stderr.strip()[:300]))
    return p.stdout


def steps_done(d):
    p = os.path.join(d, "actions.jsonl")
    return sum(1 for _ in open(p)) if os.path.exists(p) else 0


def save_shot(d, resp, label=None):
    os.makedirs(os.path.join(d, "shots"), exist_ok=True)
    n = steps_done(d)
    name = "%04d%s.jpg" % (n, "-" + label if label else "")
    p = os.path.abspath(os.path.join(d, "shots", name))
    with open(p, "wb") as f:
        f.write(base64.b64decode(resp["jpeg_b64"]))
    return p


def budget_line(d, s):
    used = steps_done(d)
    t0 = s.get("first_act_at")
    mins = (time.time() - t0) / 60 if t0 else 0
    return "step %d of %d | minute %d of %d" % (used, s["max_steps"], mins, s["minutes_budget"])


def cmd_start(d):
    s = load(d)
    repo = s.get("repo", REPO_DEFAULT)
    if s.get("url"):
        try:
            http(s, "GET", "/info", tries=2, timeout=30)
            print("READY (already started).")
            return cmd_look(d)
        except SystemExit:
            if s.get("finished"):
                raise SystemExit("This session is finished.")
            raise SystemExit("The test machine of this session is gone. Stop and report that.")
    if not s.get("dispatched_at"):
        args = ["workflow", "run", "session.yml", "-R", repo, "-f", "session_id=" + s["session_id"], "-f", "runner=" + s["runner"],
                "-f", "start_url=" + s["start_url"], "-f", "minutes=" + str(s.get("machine_minutes", 80)), "-f", "audio=" + s.get("audio", "yes")]
        if s.get("video_url"):
            args += ["-f", "video_url=" + s["video_url"]]
        if s.get("tunnel"):
            args += ["-f", "tunnel=" + s["tunnel"]]
        if s.get("gh_api"):
            args += ["-f", "gh_api=" + s["gh_api"]]
        gh(*args)
        s["dispatched_at"] = time.time()
        save(d, s)
    end = time.time() + 520
    while time.time() < end:
        if not s.get("run_id"):
            out = gh("run", "list", "-R", repo, "--workflow", "session.yml", "--limit", "100", "--json", "databaseId,displayTitle,status,conclusion", check=False)
            try:
                for r in json.loads(out or "[]"):
                    if r["displayTitle"] == s["session_id"]:
                        s["run_id"] = r["databaseId"]
                        save(d, s)
                        break
            except ValueError:
                pass
        if s.get("run_id"):
            out = gh("api", "repos/%s/actions/runs/%s/artifacts" % (repo, s["run_id"]), check=False)
            try:
                arts = [a for a in json.loads(out or "{}").get("artifacts", []) if a["name"] == "url-" + s["session_id"]]
            except ValueError:
                arts = []
            if arts:
                tmp = os.path.join(d, "_url")
                subprocess.run(["rm", "-rf", tmp])
                gh("run", "download", str(s["run_id"]), "-R", repo, "-n", "url-" + s["session_id"], "-D", tmp)
                s["url"] = open(os.path.join(tmp, "url.txt")).read().strip()
                s["ready_at"] = time.time()
                save(d, s)
                if "pinggy" in s["url"]:
                    s["tunnel_deadline"] = time.time() + 47 * 60  # this provider ends a free tunnel after 60 minutes
                    save(d, s)
                time.sleep(8)
                info = http(s, "GET", "/info", tries=9)
                s["info"] = info
                save(d, s)
                print("READY. Computer: %s, screen %sx%s." % (info["system"], info["screen"][0], info["screen"][1]))
                return cmd_look(d)
            st = gh("run", "view", str(s["run_id"]), "-R", repo, "--json", "status,conclusion", check=False)
            try:
                j = json.loads(st)
                if j.get("status") == "completed":
                    raise SystemExit("The test machine failed to start (run %s: %s). Stop and report that." % (s["run_id"], j.get("conclusion")))
            except ValueError:
                pass
        time.sleep(12)
    print("WAITING: the test machine is not ready yet. Run the same start command again.")
    sys.exit(3)


def cmd_look(d):
    s = load(d)
    resp = http(s, "POST", "/act", {"actions": [], "settle": 0.1, "id": uuid.uuid4().hex})
    p = save_shot(d, resp, "look")
    print("%s\nscreen: %s (%dx%d)" % (budget_line(d, s), p, resp["w"], resp["h"]))


def parse_actions(argv):
    if argv and argv[0].lstrip().startswith("["):
        return json.loads(" ".join(argv))
    groups, cur = [], []
    for a in argv:
        if a == "then":
            groups.append(cur)
            cur = []
        else:
            cur.append(a)
    groups.append(cur)
    out = []
    for g in groups:
        if not g:
            continue
        v, r = g[0], g[1:]
        if v == "click":
            # the words right, double and triple can stand before or after the two numbers
            nums = [m for m in r if m.replace(".", "", 1).lstrip("-").isdigit()]
            if len(nums) != 2:
                raise SystemExit('a click is: click X Y [right|double|triple]')
            a = {"a": "click", "x": int(float(nums[0])), "y": int(float(nums[1]))}
            for m in r:
                if m == "right":
                    a["button"] = "right"
                elif m == "double":
                    a["count"] = 2
                elif m == "triple":
                    a["count"] = 3
            out.append(a)
        elif v == "move":
            out.append({"a": "move", "x": int(float(r[0])), "y": int(float(r[1]))})
        elif v == "drag":
            out.append({"a": "drag", "x": int(float(r[0])), "y": int(float(r[1])), "x2": int(float(r[2])), "y2": int(float(r[3]))})
        elif v == "scroll":
            out.append({"a": "scroll", "x": int(float(r[0])), "y": int(float(r[1])), "dy": int(float(r[2]))})
        elif v == "type":
            out.append({"a": "type", "text": " ".join(r)})
        elif v == "key":
            out.append({"a": "key", "keys": r[0]})
        elif v == "hold":
            a = {"a": "hold", "keys": r[0]}
            rest = r[1:]
            if rest and rest[0] != "say":
                a["seconds"] = float(rest[0])
                rest = rest[1:]
            if rest and rest[0] == "say":
                a["say"] = " ".join(rest[1:])
            out.append(a)
        elif v == "say":
            out.append({"a": "say", "text": " ".join(r)})
        elif v == "wait":
            out.append({"a": "wait", "seconds": float(r[0]) if r else 2})
        elif v in ("password", "call_start", "call_stop"):
            out.append({"a": v})
        elif v == "zoom":
            out.append({"a": "zoom", "x": int(float(r[0])), "y": int(float(r[1])), "w": int(float(r[2])), "h": int(float(r[3]))})
        elif v == "note":
            if len(r) < 3 or r[0] not in NOTE_KINDS or not r[1].isdigit():
                raise SystemExit('a note is: note <thought|confusion|blocker|bug|good> <0-3> "text"')
            out.append({"a": "note", "kind": r[0], "severity": int(r[1]), "text": " ".join(r[2:])})
        else:
            raise SystemExit("unknown action %r. Run bt.py with no arguments to see the list." % v)
    return out


def cmd_act(d, argv):
    s = load(d)
    if not s.get("url"):
        raise SystemExit("Not started. Run: bt.py start " + d)
    if s.get("finished"):
        raise SystemExit("This session is finished.")
    if not s.get("first_act_at"):
        s["first_act_at"] = time.time()
        save(d, s)
    used = steps_done(d)
    mins = (time.time() - s["first_act_at"]) / 60
    if s.get("tunnel_deadline") and time.time() > s["tunnel_deadline"]:
        mins = max(mins, s["minutes_budget"])
    if used >= s["max_steps"] or mins >= s["minutes_budget"]:
        raise SystemExit("BUDGET SPENT (%s). Write your last notes, then run: bt.py finish %s \"...\"" % (budget_line(d, s), d))
    actions = parse_actions(argv)
    # Notes in the command are about the screen that the tester saw last: save them first, with the current step.
    notes = [a for a in actions if a["a"] == "note"]
    actions = [a for a in actions if a["a"] != "note"]
    for n in notes:
        write_note(d, s, n["kind"], n["severity"], n["text"])
    if not actions:
        if notes:
            print("noted (%d). No action given, so the screen is the same." % len(notes))
            return
        raise SystemExit("no action given")
    resp = http(s, "POST", "/act", {"actions": actions, "id": uuid.uuid4().hex})
    with open(os.path.join(d, "actions.jsonl"), "a") as f:
        f.write(json.dumps({"n": used + 1, "t": round(time.time() - s["first_act_at"], 1), "frame_clock": resp.get("elapsed"),
                            "actions": actions, "results": resp["results"], "heard": resp.get("heard") or []}) + "\n")
    p = save_shot(d, resp, "zoom" if resp.get("zoomed") else None)
    if resp.get("heard"):
        print("YOU HEAR (the other person on the call): " + " ... ".join(resp["heard"]))
    left = s["max_steps"] - used - 1
    warn = ""
    if left in (20, 10, 5) or (s["minutes_budget"] - mins) < 6:
        warn = "\nNOTE: the budget is almost spent. Write your notes now."
    print("%s | did: %s\nscreen: %s (%dx%d)%s%s" % (budget_line(d, s), "; ".join(resp["results"]), p, resp["w"], resp["h"],
                                                   " [close-up, not the full screen]" if resp.get("zoomed") else "", warn))


NOTE_KINDS = ("thought", "confusion", "blocker", "bug", "good")


def write_note(d, s, kind, sev, text):
    t0 = s.get("first_act_at")
    with open(os.path.join(d, "notes.jsonl"), "a") as f:
        f.write(json.dumps({"step": steps_done(d), "t": round(time.time() - t0, 1) if t0 else 0, "kind": kind, "severity": sev, "text": text}, ensure_ascii=False) + "\n")


def cmd_note(d, argv):
    s = load(d)
    kind, sev, text = argv[0], int(argv[1]), " ".join(argv[2:])
    if kind not in NOTE_KINDS:
        raise SystemExit("kind must be thought, confusion, blocker, bug or good")
    write_note(d, s, kind, sev, text)
    print("noted")


def cmd_finish(d, argv):
    s = load(d)
    status = " ".join(argv)[:500]
    try:
        http(s, "POST", "/finish", {"status": status}, tries=2)
    except SystemExit as e:
        print("finish: %s" % e)
    ev = os.path.join(d, "evidence")
    os.makedirs(ev, exist_ok=True)

    def pull(what, fn):
        try:
            fn()
        except (SystemExit, Exception) as e:  # one missing piece must not lose the others
            print("evidence (%s): %s" % (what, str(e)[:200]))

    def facts():
        r = http(s, "POST", "/exec", {"cmd": "cat \"$GITHUB_WORKSPACE/out/facts.txt\"", "bash": True}, role="operator", tries=2)
        open(os.path.join(ev, "facts.txt"), "w").write(r.get("out", ""))

    def speech():
        r = http(s, "POST", "/exec", {"cmd": "cat \"$GITHUB_WORKSPACE/out/speech.log\" 2>/dev/null", "bash": True}, role="operator", tries=2)
        open(os.path.join(ev, "speech.txt"), "w").write(r.get("out", ""))

    def applogs():
        b = http(s, "GET", "/applogs", role="operator", raw=True, tries=2, timeout=300)
        open(os.path.join(ev, "app-logs.tgz"), "wb").write(b)

    def frames():
        b = http(s, "GET", "/frames", role="operator", raw=True, tries=2, timeout=600)
        open(os.path.join(ev, "frames.tar"), "wb").write(b)

    for what, fn in (("facts", facts), ("speech", speech), ("app logs", applogs), ("frames", frames)):
        pull(what, fn)
    try:
        http(s, "POST", "/shutdown", {}, role="operator", tries=2)
    except SystemExit:
        pass
    s["finished"] = time.time()
    s["status"] = status
    save(d, s)
    print("finished. steps: %d" % steps_done(d))


def cmd_op(d, argv):
    s = load(d)
    if argv[0] == "exec":
        r = http(s, "POST", "/exec", {"cmd": argv[1], "bash": True, "timeout": float(argv[2]) if len(argv) > 2 else 120}, role="operator")
        sys.stdout.write(r.get("out", ""))
        if r.get("err"):
            sys.stderr.write(r["err"])
        sys.exit(0 if r.get("rc") == 0 else 1)
    if argv[0] == "file":
        from urllib.parse import quote
        b = http(s, "GET", "/file?path=" + quote(argv[1]), role="operator", raw=True)
        open(argv[2], "wb").write(b)
        print("%d bytes" % len(b))
        return
    if argv[0] == "shutdown":
        print(http(s, "POST", "/shutdown", {}, role="operator"))
        return
    raise SystemExit("op: exec | file | shutdown")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(2)
    c, d, rest = sys.argv[1], os.path.abspath(sys.argv[2]), sys.argv[3:]
    {"start": lambda: cmd_start(d), "look": lambda: cmd_look(d), "act": lambda: cmd_act(d, rest), "note": lambda: cmd_note(d, rest),
     "finish": lambda: cmd_finish(d, rest), "op": lambda: cmd_op(d, rest)}.get(c, lambda: (print(__doc__), sys.exit(2)))()
