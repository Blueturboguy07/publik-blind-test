#!/usr/bin/env python3
"""mk_session.py DIR SESSION_ID RUNNER START_URL [key=value ...]  -> writes DIR/session.json"""
import json, os, sys
d, sid, runner, url = sys.argv[1:5]
s = {"session_id": sid, "repo": "Blueturboguy07/publik-blind-test", "runner": runner, "start_url": url,
     "machine_minutes": 85, "minutes_budget": 70, "max_steps": 110, "audio": "yes", "video_url": ""}
for kv in sys.argv[5:]:
    k, v = kv.split("=", 1)
    s[k] = int(v) if v.isdigit() else v
os.makedirs(d, exist_ok=True)
json.dump(s, open(os.path.join(d, "session.json"), "w"), indent=1)
print(d)
