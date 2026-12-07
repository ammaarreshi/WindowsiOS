#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
UDID="${1:-00008160-000E05D036C0000A}"
BUNDLE_ID="${2:-me.ammaar.windowsios}"
LAUNCH_JSON="$ROOT/work/duo_launch.json"

mkdir -p "$ROOT/work"
rm -f "$LAUNCH_JSON"

echo "[duo] Launching $BUNDLE_ID (--start-stopped) on $UDID..."
for attempt in 1 2 3 4 5; do
    if xcrun devicectl device process launch \
        --start-stopped \
        --terminate-existing \
        --device "$UDID" \
        --json-output "$LAUNCH_JSON" \
        "$BUNDLE_ID" || \
       xcrun devicectl device process launch \
        --no-activate \
        --start-stopped \
        --terminate-existing \
        --device "$UDID" \
        --json-output "$LAUNCH_JSON" \
        "$BUNDLE_ID"; then
        break
    fi
    echo "[duo] Attempt $attempt failed; retrying in 2s..."
    sleep 2
done

read -r PID CORE_ID < <(/opt/homebrew/bin/python3 -c "
import json
d = json.load(open('$LAUNCH_JSON'))
pid = d['result']['process']['processIdentifier']
# Newer devicectl reports result.deviceIdentifier; the old fallback was the author's
# own CoreDevice UUID, which can't exist on another Mac.
r = d.get('result', {})
cid = r.get('deviceIdentifier') or r.get('device', {}).get('identifier')
if not cid:
    raise SystemExit('could not find the CoreDevice identifier in ' + '$LAUNCH_JSON')
print(pid, cid)
")

echo "[duo] Attaching LLDB to PID=$PID on CoreDevice=$CORE_ID..."
sleep 1
PYTHONPATH="$ROOT/scripts" xcrun lldb -b \
    -o "script lldb.debugger.SetAsync(False)" \
    -o "device select $CORE_ID" \
    -o "device process attach -p $PID" \
    -o "command script import $ROOT/scripts/_lldb_txm_jit.py" \
    -o "txm_jit_run"
