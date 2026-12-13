import sys, os, time, random, math, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from db import DB
import analysis, config as C
def seed(path, scenario, days=5):
    if os.path.exists(path): os.remove(path)
    db = DB(path); random.seed(1)
    start = dt.datetime.combine(dt.date.today()-dt.timedelta(days=days-1), dt.time()).timestamp()
    now = time.time(); t = start
    rows=[]; sig=[]
    while t < now:
        h = time.localtime(t).tm_hour; ev = 19 <= h < 22; shoulder = h in (18, 22)
        gw = 2 + random.random()*2; lat = 45 + random.random()*20; rsrq = -11 + random.uniform(-1,1); lsinr = 8 + random.uniform(-1.5,1.5); dl = 2e5
        on_b3 = scenario == "cell" and t >= now - 2*86400
        if scenario == "cell" and (ev or shoulder):
            lat = (320 if ev else 150) + random.random()*250 + (random.random()<.1)*900; rsrq = -18 + random.uniform(-1,1); lsinr = -2 + random.uniform(-1,1)
            if on_b3: lat = 110 + random.random()*60; rsrq = -12; lsinr = 6
        if scenario == "wifi" and ev:
            gw = 60 + random.random()*80; lat = gw + 60 + random.random()*80
        if scenario == "home" and ev:
            lat = 250 + random.random()*400
        if scenario == "backhaul" and ev:
            lat = 300 + random.random()*300
        st = "bad" if lat>400 else "slow" if lat>150 else "ok"
        rows.append((t, st, gw, lat, 30, lat+20, int(random.random()<(.05 if ev and scenario!='wifi' else .005)), 2, "{}", 0))
        if int(t) % 60 < 15: sig.append((t, "5G(NSA)", "3/78", -68, -11, 26 - (4 if scenario=="cell" and ev else 0), -53, -77, rsrq, lsinr, dl*(6 if ev and scenario=="home" else 1), 3e4, "3E0115" if t < now-2*86400 else "3E0277", "117", "3" if (scenario=="cell" and t >= now-2*86400) else "20"))
        t += 15
    with db.lock:
        db.c.executemany("INSERT INTO checks VALUES(?,?,?,?,?,?,?,?,?,?)", rows)
        db.c.executemany("INSERT INTO signal(ts,net,band,rsrp,rsrq,sinr,rssi,lte_rsrp,lte_rsrq,lte_sinr,dl_rate,ul_rate,cell,pci,anchor) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", sig)
        db.c.commit()
    return db
cfg = C.load()
for sc in ["cell", "wifi", "home", "backhaul"]:
    r = analysis.analyse(seed(f"/tmp/an_{sc}.db", sc), cfg, 7)
    v = r["verdict"]; print(f"[{sc}] {v['status']}: {v['title']} | causes={[c['key'] for c in v['causes']]}")
    for e in r["evidence"][:6]: print("     ", e)
    print("      note:", r.get("note"))
    if sc == "cell":
        print("      cells:", [(c["cell"], c["minutes"], round(c["ping_evening"] or 0)) for c in r["cells"]])
        print("      anchors:", [("B"+c["key"], c["minutes"], round(c["ping_evening"] or 0)) for c in r["anchors"]])
        for c in v["causes"]: print("      cause:", c["key"], "-", c["why"][:150])
# collecting: only 1 hour of data
db = DB("/tmp/an_empty.db"); print("[empty]", analysis.analyse(db, cfg, 7)["verdict"]["title"])
