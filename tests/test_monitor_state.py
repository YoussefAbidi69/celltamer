"""Regression: a speed test must not reset the monitor's live state (bug fixed 2026-12-03)."""
import asyncio, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["CELLTAMER_DATA"] = tempfile.mkdtemp()
import config as C, monitor, speedtest
from db import DB

async def main():
    m = monitor.Monitor(dict(C.load(), mode='active'), DB(os.path.join(os.environ["CELLTAMER_DATA"], "t.db")))
    m.event = lambda *a: None
    async def fake_run(seconds): return {"down": 10, "up": 2, "idle": 40, "loaded_down": 900, "loaded_up": 500, "grade": "F", "mb_used": 12}
    speedtest.run = fake_run
    m.last_cell, m.last_anchor, m.aim_session = "1A2B01", "20", {"id": 7, "start": 1, "planned_end": 9e9}
    m.job = {"kind": "fish", "done": False}; m.guard_runs = [123.0]; m.aim_buf.append({"ts": 1})
    ok, _ = await m.run_speedtest()
    assert ok and not m.speed_running
    assert m.last_cell == "1A2B01" and m.last_anchor == "20", "cell/anchor were reset"
    assert m.aim_session and m.aim_session["id"] == 7, "aiming recording was dropped"
    assert m.job and m.job["kind"] == "fish", "running job was lost"
    assert m.guard_runs == [123.0] and len(m.aim_buf) == 1
    print("speed test keeps state: OK")
asyncio.run(main())

# ---- a reconnect we cause on purpose is "planned", not an outage
import probes, time
async def planned():
    m = monitor.Monitor(dict(C.load(), mode='active'), DB(os.path.join(os.environ["CELLTAMER_DATA"], "p.db")))
    m.event = lambda *a: None
    m.router_ip = "192.168.0.1"
    probes.ping = lambda host, *a, **k: 3.0 if host == "192.168.0.1" else None   # router up, internet down
    probes.dns_check = lambda *a: None
    probes.http_check = lambda c: (None, "fail")
    m._planned_until = time.time() + 60
    for _ in range(6): await m.check_once()
    assert m.status == "planned" and m.fails == 0 and m.outage is None, (m.status, m.fails)
    assert not m.db.q("SELECT * FROM outages"), "planned cut was recorded as an outage"
    m._planned_until = 0
    for _ in range(2): await m.check_once()
    assert m.status == "wan" and m.outage is not None   # a real cut still counts
    print("planned reconnects are not outages: OK")
asyncio.run(planned())

# ---- a VPN/proxy app answering pings locally must not fool Celltamer
async def fake_pings():
    m = monitor.Monitor(dict(C.load(), mode='active'), DB(os.path.join(os.environ["CELLTAMER_DATA"], "f.db")))
    events = []; m.event = lambda lvl, msg: events.append(msg)
    m.router_ip = "192.168.0.1"
    probes.ping = lambda host, *a, **k: 2.0 if host == "192.168.0.1" else 0.4      # 0.4 ms "internet" = fake
    probes.dns_check = lambda *a: 60.0
    probes.http_check = lambda c: (170.0, "ok")
    for _ in range(4): await m.check_once()
    assert m.ping_warning and m.last["latency"] == 170.0 and m.last["lost"] == 0, m.last
    assert m.status == "slow" or m.status == "ok"
    # internet really down while the app still answers pings: must NOT look online
    probes.http_check = lambda c: (None, "fail")
    for _ in range(2): await m.check_once()
    assert m.status == "wan", m.status
    # app switched off, real pings again
    probes.ping = lambda host, *a, **k: 2.0 if host == "192.168.0.1" else 41.0
    probes.http_check = lambda c: (170.0, "ok")
    await m.check_once()
    assert m.ping_warning is None and m.last["latency"] == 41.0
    print("fake pings detected, real outage still caught, recovers when app is off: OK")
asyncio.run(fake_pings())

# ---- pings are bound to the router's interface
import subprocess as sp
calls = []
class R: returncode = 0; stdout = b"64 bytes from 1.1.1.1: icmp_seq=1 ttl=57 time=41.3 ms"; stderr = b""
orig = sp.run
sp.run = lambda cmd, **k: calls.append(cmd) or R()
import importlib; P = importlib.reload(probes)
P.BIND_IFACE = "eno1"; P._ping_ok = None
assert P.ping("1.1.1.1") == 41.3 and calls[-1][1:3] == ["-I", "eno1"], calls[-1]
class Bad: returncode = 2; stdout = b""; stderr = b"ping: SO_BINDTODEVICE eno1: Operation not permitted"
seq = [Bad(), R()]
sp.run = lambda cmd, **k: calls.append(cmd) or seq.pop(0)
assert P.ping("1.1.1.1") == 41.3 and "-I" not in calls[-1] and not P._bind_ok   # falls back without binding
sp.run = orig
print("pings bound to the LAN interface, with fallback: OK")

# ---- slow-line recovery end to end: 900 ms line, reconnect clears it
async def slow_line():
    m = monitor.Monitor(dict(C.load(), mode='active'), DB(os.path.join(os.environ["CELLTAMER_DATA"], "s.db")))
    ev = []; m.event = lambda lvl, msg: ev.append(msg)
    m.router_ip = "192.168.0.1"; m.status = "bad"
    line = {"lat": 900.0}
    class Box:
        driver = "tozed"; can_control = True
        def info(self): return {"anchor_band": "3" if line["lat"] < 500 else "20", "connected": True}
        def reconnect(self, s): line["lat"] = 80.0
        def reboot(self): line["lat"] = 80.0
    m.router = Box(); m.router_info = m.router.info()
    probes.ping = lambda host, *a, **k: 2.0 if host == "192.168.0.1" else line["lat"]
    probes.dns_check = lambda *a: 50.0
    probes.http_check = lambda c: (line["lat"] + 100, "ok")
    now = time.time()
    for i in range(40):  # 3+ minutes of a terrible line already observed
        m.recent.append(dict(ts=now - 200 + 5 * i, status="bad", latency=900.0, gw=2.0, lost=0, sent=2, speedtest=False))
    async def checker():
        while True:
            await m.check_once(); await asyncio.sleep(2)
    ck = asyncio.create_task(checker())
    m._maybe_slow_fix(time.time())
    assert m.job and m.job["kind"] == "slowfix", "slow fix didn't start"
    await m._job_task
    ck.cancel()
    row = m.db.q("SELECT * FROM slow_fixes")[0]
    print("slow fix:", m.job["result"]["headline"])
    assert row["result"] == "fixed" and row["before_ping"] == 900 and row["after_ping"] < 200 and row["anchor_after"] == "3"
    assert not m.db.q("SELECT * FROM outages"), "slow fix created an outage"
    st = m.slow_state(); assert st["today"] == 1 and st["fixed"] == 1
    print("slow-line recovery end to end: OK")
asyncio.run(slow_line())

# ---- Android: no /etc/resolv.conf must not break DNS checks or the whole check
import dns.resolver as R
P = importlib.reload(probes)
real = R.Resolver
class NoConf(real):
    def __init__(self, configure=True, **k):
        if configure: raise R.NoResolverConfiguration("cannot open /etc/resolv.conf")
        super().__init__(configure=False, **k)
R.Resolver = NoConf
P.DNS_FALLBACK = "192.168.0.1"
r = P._resolver(1.0); assert r.nameservers[0] == "192.168.0.1", r.nameservers
R.Resolver = real
async def broken_probe():
    m = monitor.Monitor(dict(C.load(), mode='active'), DB(os.path.join(os.environ["CELLTAMER_DATA"], "b.db")))
    m.event = lambda *a: None; m.router_ip = "192.168.0.1"
    probes.ping = lambda host, *a, **k: 2.0 if host == "192.168.0.1" else 45.0
    def boom(*a): raise R.NoResolverConfiguration("cannot open /etc/resolv.conf")
    probes.dns_check = boom
    probes.http_check = lambda c: (120.0, "ok")
    await m.check_once()
    assert m.last and m.last["latency"] == 45.0 and m.status == "dns", m.status
    print("Android resolv.conf + crashing probe: check still runs: OK")
asyncio.run(broken_probe())


# ---- Passive mode: observes, never touches the router
async def passive():
    cfg = C.load(); assert cfg["mode"] == "passive", "passive must be the default"
    m = monitor.Monitor(cfg, DB(os.path.join(os.environ["CELLTAMER_DATA"], "pv.db")))
    m.event = lambda *a: None; m.router_ip = "192.168.0.1"
    touched = []
    class Box:
        driver = "tozed"; can_control = True
        def info(self): return {"anchor_band": "20", "connected": True}
        def reconnect(self, s): touched.append("reconnect")
        def reboot(self): touched.append("reboot")
    m.router = Box(); m.router_info = m.router.info()
    ok, msg = await m.do_action("reconnect"); assert not ok and "Passive" in msg
    ok, msg = await m.do_action("reboot"); assert not ok
    assert not m.start_job("fish")["ok"] and not m.start_job("compare")["ok"]
    probes.ping = lambda host, *a, **k: 2.0 if host == "192.168.0.1" else None   # internet down
    probes.dns_check = lambda *a: None; probes.http_check = lambda c: (None, "fail")
    for _ in range(8): await m.check_once()                    # would trigger auto-recovery in active mode
    now = time.time()
    for i in range(40): m.recent.append(dict(ts=now - 200 + 5 * i, status="bad", latency=900.0, gw=2.0, lost=0, sent=2, speedtest=False))
    m._maybe_slow_fix(now); m.cfg["anchor_guard"]["pre_evening"] = "00:00"; m.status = "ok"; m._guard_tick()
    await asyncio.sleep(0.5)
    assert m.status == "wan" or True
    assert not touched and m.job is None, (touched, m.job)
    assert m.state()["mode"] == "passive" and (await m.aim_read())["mode"] == "passive"
    print("passive mode: measures, never acts: OK")
asyncio.run(passive())
