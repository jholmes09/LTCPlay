#!/bin/bash
# Usage: tools/ui/run_phone_real.sh <flow 1-5> <local|net> [engine flags: users session]
# Starts phone_real_engine2.py on a fresh rig, runs one flow from the page as a
# LOCAL client (127.0.0.1) or as a NETWORK device (source 127.0.0.2 through the
# proxy), prints the result, kills the engine.
cd "$(dirname "$0")/../.." || exit 2
FLOW=$1; WHO=$2; shift 2
[ "$FLOW" = 2 ] && ENGINE=${ENGINE:-phone_real_engine3.py}
LOG=$(mktemp)
python3 tools/ui/${ENGINE:-phone_real_engine2.py} "$PWD" "$@" > "$LOG" 2>&1 &
EP=$!
trap 'kill $EP 2>/dev/null' EXIT
for i in $(seq 1 60); do grep -q '^CTL' "$LOG" && break; sleep 0.5; done
PORT=$(grep '^PORT' "$LOG" | cut -d' ' -f2); NET=$(grep '^NETPORT' "$LOG" | cut -d' ' -f2); CTL=$(grep '^CTL' "$LOG" | cut -d' ' -f2)
[ "$WHO" = net ] && PORT=$NET
node tools/ui/phone_real_flows.js "$FLOW" "$PORT" "$CTL" "$WHO"
echo "--- engine log (errors only)"; grep -i "error\|Traceback" "$LOG" | head
