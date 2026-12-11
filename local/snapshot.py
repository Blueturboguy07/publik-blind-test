#!/usr/bin/env python3
"""snapshot.py ROUND - a short status of every session in a round."""
import json, os, sys, glob, time

root = os.path.expanduser("~/publik-blind-test/runs/" + sys.argv[1])
dirs = sorted(d for d in glob.glob(root + "/*") if os.path.isdir(d) and not d.endswith("-retry"))
print("=== %s snapshot %s UTC" % (sys.argv[1], time.strftime("%H:%M", time.gmtime())))
head = "%-24s %4s %4s %5s %4s %4s %3s %s"
print(head % ("session", "disp", "rdy", "acts", "note", "fin", "jdg", "last note"))
n_disp = n_rdy = n_fin = n_jdg = 0
for d in dirs:
    try:
        s = json.load(open(os.path.join(d, "session.json")))
    except Exception:
        continue
    disp = bool(s.get("dispatched_at")); rdy = bool(s.get("url")); fin = bool(s.get("finished"))
    name = os.path.basename(d).replace(sys.argv[1] + "-", "")
    name = name.rsplit("-", 1)[0] if name[-1].isdigit() and len(name.rsplit("-", 1)[-1]) >= 6 else name
    acts = sum(1 for _ in open(os.path.join(d, "actions.jsonl"))) if os.path.exists(os.path.join(d, "actions.jsonl")) else 0
    notes = [json.loads(l) for l in open(os.path.join(d, "notes.jsonl"))] if os.path.exists(os.path.join(d, "notes.jsonl")) else []
    jdg = os.path.exists(os.path.join(d, "judge.json"))
    rdir = d + "-retry"
    retry = "+R" if os.path.exists(os.path.join(rdir, "actions.jsonl")) else ""
    n_disp += disp; n_rdy += rdy; n_fin += fin; n_jdg += jdg
    if not disp:
        continue
    last = ""
    if notes:
        ln = notes[-1]
        last = "[%s%d] %s" % (ln["kind"][:4], ln["severity"], ln["text"][:70])
    print(head % (name[:24] + retry, int(disp), int(rdy), acts, len(notes), int(fin), "Y" if jdg else "", last))
reports = len(glob.glob(os.path.join(os.path.dirname(root), sys.argv[1], "reports", "*.md")))
print("--- dispatched=%d ready=%d finished=%d judged=%d reports=%d of %d sessions" % (n_disp, n_rdy, n_fin, n_jdg, reports, len(dirs)))
