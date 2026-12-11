#!/usr/bin/env python3
"""Round totals from the evidence checks (judge.json), for the final report.
  python3 local/roundup.py r2            reach table, counts, top problems
  python3 local/roundup.py r2 --json     the same as one JSON object
Reads only files that the testers and the evidence checks wrote. It changes nothing."""
import glob, json, os, sys
from collections import Counter, defaultdict

GOALS = ["understood", "downloaded", "installed", "opened", "signed_in", "first_result", "looked_around", "limits_found", "reopened", "removed"]
SHORT = ["und", "dl", "inst", "open", "sign", "RESULT", "look", "limit", "reopen", "remove"]
REAL = ("confirmed", "human_plausible")


def load(rnd):
    rows = []
    for d in sorted(glob.glob("runs/%s/%s-*" % (rnd, rnd))):
        if d.endswith("-retry"):
            continue
        s = json.load(open(d + "/session.json"))
        row = {"dir": d, "app": s["app"], "os": s["os"], "persona": s["persona"], "account": s.get("account"), "judge": None, "report": None}
        for src in (d, d + "-retry"):
            for name in ("judge", "report"):
                p = "%s/%s.json" % (src, name)
                if row[name] is None and os.path.exists(p):
                    try:
                        row[name] = json.load(open(p))
                    except Exception:
                        pass
        rows.append(row)
    return rows


def main():
    rnd = sys.argv[1]
    rows = load(rnd)
    out = {"round": rnd, "sessions": len(rows), "judged": sum(1 for r in rows if r["judge"]), "reach": [], "by_app": {}, "top": []}
    by_app = defaultdict(lambda: {"sessions": 0, "judged": 0, "first_result": 0, "verdicts": Counter(), "sev": Counter(), "owner": Counter()})
    for r in rows:
        a = by_app[r["app"]]
        a["sessions"] += 1
        j = r["judge"]
        if not j:
            out["reach"].append({"app": r["app"], "os": r["os"], "persona": r["persona"], "judged": False})
            continue
        a["judged"] += 1
        reached = j.get("reached") or {}
        a["first_result"] += int(bool(reached.get("first_result")))
        out["reach"].append({"app": r["app"], "os": r["os"], "persona": r["persona"], "account": r["account"], "judged": True,
                             "reached": {g: bool(reached.get(g)) for g in GOALS}, "furthest_goal": j.get("furthest_goal"),
                             "stop": (r["report"] or {}).get("would_stop_at", ""), "summary": j.get("summary", "")})
        for f in j.get("findings") or []:
            v = f.get("verdict")
            a["verdicts"][v] += 1
            if v in REAL:
                a["sev"][f.get("severity")] += 1
                a["owner"][f.get("owner")] += 1
                out["top"].append({"app": r["app"], "os": r["os"], "persona": r["persona"], "severity": f.get("severity"), "verdict": v,
                                   "owner": f.get("owner"), "goal": f.get("goal"), "title": f.get("title"), "what": f.get("what_happens", ""),
                                   "words": f.get("exact_words", ""), "dir": r["dir"]})
    out["by_app"] = {k: {"sessions": v["sessions"], "judged": v["judged"], "first_result": v["first_result"],
                         "verdicts": dict(v["verdicts"]), "severity": {str(s): n for s, n in v["sev"].items()}, "owner": dict(v["owner"])} for k, v in by_app.items()}
    out["top"].sort(key=lambda f: (-(f["severity"] or 0), f["app"], f["os"]))
    if "--json" in sys.argv:
        print(json.dumps(out, indent=1))
        return
    print("round %s: %d sessions, %d with an evidence check" % (rnd, out["sessions"], out["judged"]))
    print("\n%-11s %-9s %-3s %s" % ("app", "os", "who", " ".join("%-6s" % s for s in SHORT)))
    for r in out["reach"]:
        if not r["judged"]:
            print("%-11s %-9s %-3s (no evidence check yet)" % (r["app"], r["os"], r["persona"]))
            continue
        print("%-11s %-9s %-3s %s" % (r["app"], r["os"], r["persona"], " ".join("%-6s" % ("yes" if r["reached"][g] else "-") for g in GOALS)))
    print("\n%-11s %4s %4s %7s | %-34s | real problems by severity 3/2/1/0" % ("app", "ses", "jdg", "result", "verdicts"))
    for app, a in sorted(out["by_app"].items()):
        sev = a["severity"]
        print("%-11s %4d %4d %7d | %-34s | %s/%s/%s/%s" % (app, a["sessions"], a["judged"], a["first_result"],
              " ".join("%s=%d" % (k[:5], n) for k, n in sorted(a["verdicts"].items(), key=lambda x: str(x[0]))),
              sev.get("3", 0), sev.get("2", 0), sev.get("1", 0), sev.get("0", 0)))
    print("\nseverity 3, real (confirmed or plausible for a person):")
    for f in out["top"]:
        if f["severity"] == 3:
            print("  %-11s %-9s %-3s [%s, %s] %s" % (f["app"], f["os"], f["persona"], f["verdict"][:4], f["owner"], f["title"]))


if __name__ == "__main__":
    main()
