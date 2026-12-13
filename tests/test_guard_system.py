"""End-to-end: anchor guard starts by itself on B20 and gets B3 (server started with GUARD_NOW=1, FISH_AFTER=2)."""
import json, sys, time, urllib.request
port = int(sys.argv[1]); H = f"http://127.0.0.1:{port}"
J = lambda p: json.loads(urllib.request.urlopen(H + p, timeout=60).read())
def post(p, b): return json.loads(urllib.request.urlopen(urllib.request.Request(H + p, data=json.dumps(b).encode(), method="POST", headers={"Content-Type": "application/json"}), timeout=60).read())
for _ in range(30):  # wait for the server to start
    try: J("/api/state"); break
    except Exception: time.sleep(1)
t0 = time.time()
while time.time() - t0 < 240:
    st = J("/api/state"); g = st["guard"]; job = J("/api/aim")["job"]
    if job and job.get("done") and job.get("origin"): break
    time.sleep(5)
print("guard:", g["enabled"], "| reason:", (g.get("last") or {}).get("reason"), "| result:", job["result"]["headline"])
assert job["origin"] == "pre-evening check" and job["result"]["verdict"] == "better", job["result"]
time.sleep(6)
st = J("/api/state"); print("anchor now:", st["router"].get("anchor_band"), "| pre_done_today:", st["guard"]["pre_done_today"], "| tries today:", st["guard"]["runs_today"])
assert st["router"].get("anchor_band") == "3" and st["guard"]["pre_done_today"] and st["guard"]["runs_today"] == 1
assert not J("/api/outages?days=1"), "planned reconnects were recorded as outages"
ev = [e["msg"] for e in J("/api/events?limit=30")]; print("events:", [m for m in ev if "guard" in m.lower()][:2])
# settings round-trip
cfg = post("/api/settings", {"anchor_guard": {"enabled": False, "max_per_day": 3}})["config"]["anchor_guard"]
assert cfg["enabled"] is False and cfg["max_per_day"] == 3 and cfg["avoid_band"] == "20"
print("GUARD SYSTEM OK")
