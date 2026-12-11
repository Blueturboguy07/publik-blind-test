#!/bin/bash
# Keep the machine alive until the session ends (out/finished) or the time limit passes.
OUT="$PWD/out"; END=$(( $(date +%s) + ${SESSION_MINUTES:-75} * 60 + 120 ))
while [ ! -f "$OUT/finished" ] && [ "$(date +%s)" -lt "$END" ]; do sleep 5; done
echo "session over: $( [ -f "$OUT/finished" ] && echo finished || echo time limit )"
echo "--- facts"; cat "$OUT/facts.txt" 2>/dev/null
echo "--- bridge"; tail -5 "$OUT/bridge.log" 2>/dev/null
exit 0
