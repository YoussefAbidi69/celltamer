import sys, os; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from decide import summarize, decide, good_anchor
B20 = dict(anchor_band="20", cell="1A2B01", lte_rsrq=-19, lte_sinr=-1, sinr=24, score=28, ping=60)
B3  = dict(anchor_band="3",  cell="3E0277", lte_rsrq=-10, lte_sinr=8,  sinr=25, score=75, ping=45)
b, a = summarize([B20]*5), summarize([B3]*5)
r = decide(b, a); print("B20->B3:", r["verdict"], "|", r["reasons"][:2]); assert r["verdict"] == "better"
r = decide(a, b); print("B3->B20:", r["verdict"]); assert r["verdict"] == "worse"
noise = summarize([dict(B20, lte_sinr=0, lte_rsrq=-18)]*5)
r = decide(b, noise); print("noise  :", r["verdict"], r["reasons"]); assert r["verdict"] == "same"
r = decide(b, None); assert r["verdict"] == "failed"
assert good_anchor(a) and not good_anchor(b) and not good_anchor(summarize([dict(B3, lte_sinr=-4)]))
print("decide OK")

# ---- anchor guard policy
from decide import anchor_guard_due as due
G = dict(enabled=True, avoid_band="20", pre_evening="18:30", evening=[19, 23], after_recovery=True,
         evening_guard=True, max_per_hour=2, max_per_day=6)
now = 1_000_000.0
base = dict(online=True, busy=False, runs=[], pre_done=None, avoid_since=None, last_recovery=None)
assert due(now, (18, 31), "d", "20", G, base) == "pre-evening check"
assert due(now, (18, 29), "d", "20", G, base) is None                      # too early
assert due(now, (18, 31), "d", "3", G, base) is None                       # already on B3
assert due(now, (18, 31), "d", "20", G, dict(base, pre_done="d")) is None  # done today
assert due(now, (18, 31), "d", "20", G, dict(base, online=False)) is None  # never during an outage
assert due(now, (18, 31), "d", "20", G, dict(base, busy=True)) is None
assert due(now, (18, 31), "d", "20", dict(G, enabled=False), base) is None
assert due(now, (14, 0), "d", "20", G, dict(base, last_recovery=now - 120)) == "after an automatic recovery"
assert due(now, (14, 0), "d", "20", G, dict(base, last_recovery=now - 30)) is None    # let it settle first
assert due(now, (14, 0), "d", "20", G, dict(base, last_recovery=now - 120, runs=[now - 60])) is None
assert due(now, (20, 15), "d", "20", G, dict(base, pre_done="d", avoid_since=now - 400)) == "fell back during the evening"
assert due(now, (20, 15), "d", "20", G, dict(base, pre_done="d", avoid_since=now - 100)) is None
assert due(now, (20, 15), "d", "20", G, dict(base, pre_done="d", avoid_since=now - 400, runs=[now - 600])) is None  # 30-min gap
assert due(now, (20, 15), "d", "20", G, dict(base, runs=[now - 100, now - 200])) is None   # hourly budget
assert due(now, (20, 15), "d", "20", G, dict(base, runs=[now - 4000 * i for i in range(1, 7)])) is None  # daily budget
print("anchor guard policy OK")

# ---- slow-line recovery policy
from decide import slow_line_due as slow
C = dict(enabled=True, ping_ms=500, loss_pct=10, minutes=3, cooldown_min=10, max_per_hour=3, max_per_day=12,
         escalate_restart=True, interval=5)
T = 10_000.0
rows = lambda lat, gw=2, n=36, lost=0, st="bad": [dict(ts=T - 5 * i, status=st, latency=lat, gw=gw, lost=lost, sent=2) for i in range(n)]
S = dict(busy=False, runs=[], last_end=None, last_helped=None, reboots_ok=True)
assert slow(rows(900), T, C, S)[0] == "reconnect"
assert slow(rows(120, st="ok"), T, C, S)[0] is None                       # normal line
assert slow(rows(120, lost=1, st="ok"), T, C, S)[0] == "reconnect"        # 50% loss
assert slow(rows(900, gw=150), T, C, S)[0] is None                         # Wi-Fi/LAN slow → not the line
assert slow(rows(900, n=10), T, C, S)[0] is None                           # not long enough yet
assert slow(rows(900, st="wan"), T, C, S)[0] is None                       # outage = other recovery
assert slow(rows(900), T, C, dict(S, busy=True))[0] is None
assert slow(rows(900), T, C, dict(S, runs=[T - 300]))[0] is None           # cooldown
assert slow(rows(900), T, C, dict(S, runs=[T - 700, T - 1400, T - 2100]))[0] is None   # 3/hour
assert slow(rows(900), T, C, dict(S, last_end=T - 60, last_helped=False, runs=[T - 700]))[0] is None  # only fresh data after a fix counts
r = slow(rows(900), T, C, dict(S, last_end=T - 1000, last_helped=False, runs=[T - 1100]))
assert r[0] == "restart", r                                                # reconnect didn't help → escalate
assert slow(rows(900), T, C, dict(S, last_end=T - 1000, last_helped=False, runs=[T - 1100], reboots_ok=False))[0] == "reconnect"
assert slow(rows(900), T, dict(C, enabled=False), S)[0] is None
print("slow-line policy OK")
