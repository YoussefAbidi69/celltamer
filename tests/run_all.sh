#!/usr/bin/env bash
# Run every Celltamer test against the fake TOZED router (no real router needed).
set -eo pipefail
cd "$(dirname "$0")"
echo "== decision logic";  python3 test_decide.py
echo "== TOZED driver";    python3 test_tozed.py | tail -1
echo "== monitor state";   python3 test_monitor_state.py
echo "== evening analysis"; python3 test_analysis.py | grep "^\["
for mode in laptop phone; do
  port=$(python3 -c "import socket,random
while True:
    p=random.randint(20000,40000)
    try:
        for q in (p,p+10000): s=socket.socket(); s.bind(('127.0.0.1',q)); s.close()
        print(p); break
    except OSError: pass")
  data=$(mktemp -d)
  FISH_AFTER=1 python3 run_server.py $mode $port "$data" > "$data/log" 2>&1 &
  pid=$!
  echo "== full system ($mode)"; python3 test_system.py $port | tail -2
  kill $pid; wait $pid 2>/dev/null || true
done
port=$((port + 7))
data=$(mktemp -d)
GUARD_NOW=1 FISH_AFTER=2 python3 run_server.py laptop $port "$data" > "$data/log" 2>&1 &
pid=$!
echo "== anchor guard (end to end)"; python3 test_guard_system.py $port | tail -3
kill $pid; wait $pid 2>/dev/null || true
echo "ALL TESTS PASSED"
