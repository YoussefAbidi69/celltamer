"""All Celltamer HTTP routes, independent of the web server.

Used by app.py (laptop / Docker, FastAPI + uvicorn) and celltamer_phone.py (Android / Termux, Python standard
library only). A handler gets (query: dict[str, str], body: dict | None, **path_params) and returns a dict/list
(sent as JSON) or a Reply. Handlers may be async.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import time

import aimreview
import analysis
import config as C
import report
import towers

LOCAL = {"127.0.0.1", "::1", "localhost"}
# Router control from phones on the Wi-Fi: reconnect-type actions need "allow_lan_reconnect",
# everything else here needs "allow_lan_control". The device running Celltamer can always do everything.
RECONNECT_PATHS = ("/api/router/reconnect", "/api/aim/compare", "/api/aim/fish")
CONTROL_PATHS = ("/api/router/reboot", "/api/settings", "/api/alert/test", "/api/towers/download",
                 "/api/import")
PAGES = {"/": "index.html", "/aim": "aim.html", "/aim/review": "aim_review.html", "/towers": "towers.html",
         "/analysis": "analysis.html"}
NOCACHE = {"Cache-Control": "no-store"}
EXPORT_TABLES = ("checks", "signal", "events", "outages", "speedtests", "aim_sessions", "aim_samples",
                 "aim_marks", "aim_jobs", "manual_sites")


class Reply:
    def __init__(self, body, status: int = 200, ctype: str = "application/json", headers: dict | None = None):
        self.body, self.status, self.ctype, self.headers = body, status, ctype, headers or {}

    def bytes(self) -> bytes:
        if isinstance(self.body, (bytes, bytearray)):
            return bytes(self.body)
        if isinstance(self.body, str):
            return self.body.encode("utf-8")
        return json.dumps(self.body, default=str).encode("utf-8")


class HttpError(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status, self.msg = status, msg


def _int(q, k, d):
    try:
        return int(q.get(k, d))
    except (TypeError, ValueError):
        return d


def _f(v):
    return "" if v is None else f"{v:.1f}"


class Api:
    def __init__(self, cfg: dict, db, mon):
        self.cfg, self.db, self.mon = cfg, db, mon
        R = []

        def route(method, pattern):
            def deco(fn):
                R.append((method, re.compile("^" + pattern + "$"), fn))
                return fn
            return deco

        self.routes = R
        cfg_, db_, mon_ = cfg, db, mon

        # ---------------- dashboard ----------------
        @route("GET", "/api/state")
        def state(q, b):
            return {**mon_.state(), "config": C.public(cfg_)}

        @route("GET", "/api/history")
        def history(q, b):
            return mon_.history(_int(q, "minutes", 60))

        @route("GET", "/api/signal")
        def signal(q, b):
            return db_.q("SELECT * FROM signal WHERE ts >= ? ORDER BY ts", (time.time() - _int(q, "minutes", 360) * 60,))

        @route("GET", "/api/speedtests")
        def speedtests(q, b):
            return db_.q("SELECT * FROM speedtests ORDER BY ts DESC LIMIT ?", (min(_int(q, "limit", 20), 500),))

        @route("GET", "/api/outages")
        def outages(q, b):
            return db_.q("SELECT * FROM outages WHERE start >= ? ORDER BY start DESC",
                         (time.time() - _int(q, "days", 7) * 86400,))

        @route("GET", "/api/events")
        def events(q, b):
            lim = min(_int(q, "limit", 200), 2000)
            if q.get("level"):
                return db_.q("SELECT * FROM events WHERE level=? ORDER BY ts DESC LIMIT ?", (q["level"], lim))
            return db_.q("SELECT * FROM events ORDER BY ts DESC LIMIT ?", (lim,))

        @route("GET", "/api/router/raw")
        def router_raw(q, b):
            return getattr(mon_.router, "raw", {})

        @route("POST", "/api/check")
        def check(q, b):
            mon_.check_now()
            return {"ok": True}

        @route("POST", "/api/speedtest")
        async def run_speedtest(q, b):
            if mon_.speed_running:
                return {"ok": False, "msg": "Already running"}
            mon_.spawn(mon_.run_speedtest())
            return {"ok": True, "msg": "Started"}

        @route("POST", "/api/router/(?P<action>reconnect|reboot)")
        async def router_action(q, b, action):
            ok, msg = await mon_.do_action(action)
            return {"ok": ok, "msg": msg}

        @route("POST", "/api/settings")
        async def settings(q, body):
            body = dict(body or {})
            old_router = dict(cfg_["router"])
            old_mode = cfg_.get("mode", "passive")
            for k in ("host", "port"):
                body.pop(k, None)
            if "router" in body and not body["router"].get("password"):
                body["router"].pop("password", None)
            if "towers" in body and not body["towers"].get("opencellid_token"):
                body["towers"].pop("opencellid_token", None)
            body.get("towers", {}).pop("has_token", None)
            body.get("router", {}).pop("has_password", None)
            if body.get("mode") not in (None, "passive", "active"):
                body.pop("mode")
            C.merge(cfg_, body)
            cfg_["interval"] = max(2, min(int(cfg_["interval"]), 120))
            cfg_["targets"] = [t.strip() for t in cfg_["targets"] if str(t).strip()][:4] or ["1.1.1.1"]
            C.save(cfg_)
            if cfg_["router"] != old_router:
                await mon_.setup_router()
            if cfg_.get("mode", "passive") != old_mode:
                if cfg_["mode"] == "passive":
                    mon_.cancel_job()
                    mon_.event("action", "Switched to Passive mode — observing only, no actions on the router")
                else:
                    mon_.event("action", "Switched to Active mode — auto-recovery, slow-line fixes and anchor guard enabled")
            mon_.event("info", "Settings saved")
            return {"ok": True, "config": C.public(cfg_)}

        @route("POST", "/api/alert/test")
        async def test_alert(q, b):
            if not cfg_["alerts"]["ntfy_topic"]:
                return {"ok": False, "msg": "Set an ntfy topic first"}
            ok = await mon_.notifier.send("Celltamer test", "Alerts are working 👍", 3, "bell", queue=False)
            return {"ok": ok, "msg": "Sent — check your phone" if ok else "Could not reach ntfy"}

        # ---------------- aiming ----------------
        @route("GET", "/api/aim")
        async def aim(q, b):
            return await mon_.aim_read()

        @route("POST", "/api/aim/mark")
        def aim_mark(q, body):
            r = mon_.aim_mark(str((body or {}).get("name") or "Position").strip() or "Position")
            return {"ok": bool(r), "mark": r, "msg": None if r else "No live readings yet — wait a few seconds"}

        @route("GET", "/api/aim/marks")
        def aim_marks(q, b):
            return db_.q("SELECT * FROM aim_marks ORDER BY ts DESC LIMIT 50")

        @route("DELETE", "/api/aim/marks")
        def aim_marks_clear(q, b):
            db_.x("DELETE FROM aim_marks")
            return {"ok": True}

        @route("POST", "/api/aim/session/start")
        async def aim_session_start(q, body):
            try:
                return {"ok": True, "session": mon_.start_session((body or {}).get("minutes", 30))}
            except Exception as e:
                return {"ok": False, "msg": str(e)}

        @route("POST", "/api/aim/session/stop")
        def aim_session_stop(q, b):
            mon_.stop_session()
            return {"ok": True}

        @route("GET", "/api/aim/sessions")
        def aim_sessions(q, b):
            return aimreview.sessions(db_)

        @route("GET", r"/api/aim/session/(?P<sid>\d+)")
        def aim_session(q, b, sid):
            r = aimreview.report(db_, int(sid))
            if not r:
                raise HttpError(404, "No such session")
            return r

        @route("POST", "/api/aim/compare")
        async def aim_compare(q, body):
            return mon_.start_job("compare")

        @route("POST", "/api/aim/fish")
        async def aim_fish(q, body):
            return mon_.start_job("fish", max_tries=int((body or {}).get("max", 4)))

        @route("POST", "/api/aim/job/stop")
        def aim_job_stop(q, b):
            mon_.cancel_job()
            return {"ok": True}

        @route("GET", "/api/aim/jobs")
        def aim_jobs(q, b):
            rows = db_.q("SELECT * FROM aim_jobs ORDER BY ts DESC LIMIT 20")
            for r in rows:
                r["result"] = json.loads(r.pop("result_json") or "{}")
            return {"current": mon_.job, "history": rows}

        # ---------------- towers ----------------
        def plmn():
            t, ri = cfg_["towers"], mon_.router_info or {}
            mcc, mnc = t.get("mcc") or ri.get("mcc"), t.get("mnc") or ri.get("mnc")
            return (str(mcc), str(mnc)) if mcc and mnc else (None, None)

        def home():
            t, ri = cfg_["towers"], mon_.router_info or {}
            if t.get("home_lat") is not None and t.get("home_lon") is not None:
                return float(t["home_lat"]), float(t["home_lon"]), "manual"
            if ri.get("gps_lat") is not None:
                return ri["gps_lat"], ri["gps_lon"], "router GPS"
            return None, None, None

        @route("GET", "/api/towers")
        def api_towers(q, b):
            mcc, mnc = plmn()
            lat, lon, src = home()
            res = {"mcc": mcc, "mnc": mnc, "home": {"lat": lat, "lon": lon, "source": src},
                   "has_token": bool(cfg_["towers"].get("opencellid_token")), "radius_km": cfg_["towers"]["radius_km"],
                   "current_cell": (mon_.router_info or {}).get("cell"), "sites": [], "rank": {},
                   "db": towers.status(C.DATA, mcc) if mcc else {"downloaded": False}}
            manual = db_.q("SELECT * FROM manual_sites ORDER BY enb")
            res["manual"] = manual
            if lat is not None and (manual or (mcc and res["db"]["downloaded"])):
                sites = towers.load_sites(C.DATA, mcc, mnc, lat, lon, float(cfg_["towers"]["radius_km"])) if mcc else []
                sites = towers.merge_manual(sites, manual, lat, lon)
                since = time.time() - 30 * 86400
                cells = analysis.by_cell(
                    db_.q("SELECT ts,status,latency FROM checks WHERE ts >= ? AND speedtest = 0", (since,)),
                    db_.q("SELECT ts,cell,pci,lte_rsrq,lte_sinr,sinr FROM signal WHERE ts >= ?", (since,)), (19, 22))
                res["rank"] = towers.rank(sites, res["current_cell"], cells)
                res["sites"] = sites
            return res

        @route("POST", "/api/towers/home")
        def towers_home(q, body):
            try:
                lat, lon = float(body["lat"]), float(body["lon"])
                assert -90 <= lat <= 90 and -180 <= lon <= 180
            except Exception:
                raise HttpError(400, "lat/lon required")
            cfg_["towers"]["home_lat"], cfg_["towers"]["home_lon"] = round(lat, 6), round(lon, 6)
            C.save(cfg_)
            return {"ok": True}

        @route("POST", "/api/towers/manual")
        def towers_manual(q, body):
            try:
                enb = int(str(body["enb"]).strip())
                lat, lon = float(body["lat"]), float(body["lon"])
                assert 0 < enb < 2 ** 20 and -90 <= lat <= 90 and -180 <= lon <= 180
            except Exception:
                raise HttpError(400, "eNB number and position required")
            db_.x("INSERT OR REPLACE INTO manual_sites(enb,name,lat,lon,bands,note,ts) VALUES(?,?,?,?,?,?,?)",
                  (enb, str(body.get("name") or "")[:60], lat, lon, str(body.get("bands") or "")[:40], "", time.time()))
            mon_.event("info", f"Tower {enb} placed on the map" + (f" (bands {body.get('bands')})" if body.get("bands") else ""))
            return {"ok": True}

        @route("DELETE", r"/api/towers/manual/(?P<enb>\d+)")
        def towers_manual_delete(q, b, enb):
            db_.x("DELETE FROM manual_sites WHERE enb=?", (int(enb),))
            return {"ok": True}

        @route("POST", "/api/towers/download")
        def towers_download(q, b):
            mcc, _ = plmn()
            if not mcc:
                return {"ok": False, "msg": "Network code unknown — the router hasn't been read yet (check Settings → Router)"}
            try:
                r = towers.download(C.DATA, cfg_["towers"].get("opencellid_token", ""), mcc)
                mon_.event("info", f"Tower database downloaded ({r['bytes'] // 1024} KB)")
                return {"ok": True, "msg": "Tower database downloaded"}
            except Exception as e:
                return {"ok": False, "msg": str(e)}

        # ---------------- analysis / report / export ----------------
        @route("GET", "/api/analysis")
        def api_analysis(q, b):
            start, end = max(0, min(_int(q, "start", 19), 23)), max(1, min(_int(q, "end", 22), 24))
            if end <= start:
                end = start + 1
            return analysis.analyse(db_, cfg_, max(1, min(_int(q, "days", 7), 30)), (start, end))

        @route("GET", "/report")
        def isp_report(q, b):
            return Reply(report.render(db_, cfg_, max(1, min(_int(q, "days", 7), 30))), ctype="text/html; charset=utf-8")

        @route("GET", "/api/export.csv")
        def export_csv(q, b):
            days = _int(q, "days", 7)
            rows = db_.q("SELECT * FROM checks WHERE ts >= ? ORDER BY ts", (time.time() - days * 86400,))
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["time", "status", "router_ms", "internet_ms", "dns_ms", "http_ms", "lost", "sent"])
            for r in rows:
                w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"])), r["status"],
                            _f(r["gw"]), _f(r["latency"]), _f(r["dns"]), _f(r["http"]), r["lost"], r["sent"]])
            return Reply(buf.getvalue(), ctype="text/csv",
                         headers={"Content-Disposition": f'attachment; filename="celltamer-{days}d.csv"'})

        @route("GET", "/api/export/bundle")
        def export_bundle(q, b):
            """Everything Celltamer measured, as one JSON file — used to move phone data to the laptop."""
            since = time.time() - min(_int(q, "days", 30), 90) * 86400
            out = {"celltamer_bundle": 1, "device": C.device_name(), "created": time.time(), "tables": {}}
            for t in EXPORT_TABLES:
                col = {"outages": "start", "aim_sessions": "start", "manual_sites": "ts"}.get(t, "ts")
                out["tables"][t] = db_.q(f"SELECT * FROM {t} WHERE {col} >= ?", (since,))
            name = f"celltamer-{C.device_name()}-{time.strftime('%Y%m%d-%H%M')}.json"
            return Reply(out, headers={"Content-Disposition": f'attachment; filename="{name}"'})

        @route("POST", "/api/import")
        def import_bundle(q, body):
            return import_into(db_, body or {}, mon_)

        @route("POST", "/api/import/pull")
        def import_pull(q, body):
            """Laptop pulls the bundle straight from the phone over Wi-Fi: {"url": "http://PHONE-IP:8765"}."""
            import urllib.request
            url = str((body or {}).get("url") or "").strip().rstrip("/")
            if not re.match(r"^https?://[\w.\-:]+$", url):
                raise HttpError(400, "Give the phone address, e.g. http://192.168.0.123:8765")
            try:
                with urllib.request.urlopen(url + "/api/export/bundle?days=90", timeout=60) as r:
                    data = json.loads(r.read().decode("utf-8"))
            except Exception as e:
                return {"ok": False, "msg": f"Could not reach the phone: {e}"}
            return import_into(db_, data, mon_)

    # ---------------- dispatch ----------------
    def guard(self, method: str, path: str, host: str):
        if method == "GET" or host in LOCAL or self.cfg.get("allow_lan_control"):
            return None
        if path.startswith(RECONNECT_PATHS):
            if self.cfg.get("allow_lan_reconnect"):
                return None
            return Reply({"ok": False, "msg": "Reconnect from other devices is off — turn on 'Phones may reconnect "
                                              "data' in Settings on the device running Celltamer"}, 403)
        if path.startswith(CONTROL_PATHS):
            return Reply({"ok": False, "msg": "Only allowed from the device running Celltamer"}, 403)
        return None

    def find(self, method: str, path: str):
        for m, rx, fn in self.routes:
            mm = rx.match(path)
            if mm and m == method:
                return fn, mm.groupdict()
        return None, None

    async def dispatch(self, method: str, path: str, query: dict, body, host: str) -> Reply:
        g = self.guard(method, path, host)
        if g:
            return g
        if method == "GET" and path in PAGES:
            return Reply(open(os.path.join(C.BASE, "static", PAGES[path]), "rb").read(),
                         ctype="text/html; charset=utf-8", headers=NOCACHE)
        fn, params = self.find(method, path)
        if not fn:
            return Reply({"detail": "Not Found"}, 404)
        try:
            r = fn(query, body, **params)
            if hasattr(r, "__await__"):
                r = await r
        except HttpError as e:
            return Reply({"detail": e.msg}, e.status)
        return r if isinstance(r, Reply) else Reply(r)


def import_into(db, bundle: dict, mon=None) -> dict:
    """Merge a bundle from another Celltamer (e.g. the phone). Rows already present (same timestamp) are skipped."""
    if not isinstance(bundle, dict) or (bundle.get("celltamer_bundle") or bundle.get("netpulse_bundle")) != 1:
        return {"ok": False, "msg": "Not a Celltamer export file"}
    T = bundle.get("tables") or {}
    added = {}

    def cols(table):
        return [r[1] for r in db.c.execute(f"PRAGMA table_info({table})")]

    with db.lock:
        for t in ("checks", "signal", "events", "speedtests", "aim_marks", "aim_jobs"):
            have = cols(t)
            n = 0
            for row in T.get(t) or []:
                if db.c.execute(f"SELECT 1 FROM {t} WHERE ts=? LIMIT 1", (row.get("ts"),)).fetchone():
                    continue
                keys = [k for k in row if k in have and k != "id"]
                db.c.execute(f"INSERT INTO {t}({','.join(keys)}) VALUES({','.join('?' * len(keys))})",
                             [row[k] for k in keys])
                n += 1
            added[t] = n
        n = 0
        for row in T.get("outages") or []:
            if db.c.execute("SELECT 1 FROM outages WHERE start=? LIMIT 1", (row.get("start"),)).fetchone():
                continue
            db.c.execute("INSERT INTO outages(start,end,cause,fixed_by) VALUES(?,?,?,?)",
                         (row.get("start"), row.get("end"), row.get("cause"), row.get("fixed_by")))
            n += 1
        added["outages"] = n
        for row in T.get("manual_sites") or []:
            db.c.execute("INSERT OR IGNORE INTO manual_sites(enb,name,lat,lon,bands,note,ts) VALUES(?,?,?,?,?,?,?)",
                         (row.get("enb"), row.get("name"), row.get("lat"), row.get("lon"), row.get("bands"),
                          row.get("note"), row.get("ts")))
        # sessions get new ids here; their samples follow
        n = 0
        samples = T.get("aim_samples") or []
        for s in T.get("aim_sessions") or []:
            if db.c.execute("SELECT 1 FROM aim_sessions WHERE start=? LIMIT 1", (s.get("start"),)).fetchone():
                continue
            cur = db.c.execute("INSERT INTO aim_sessions(start,end,planned_end,note) VALUES(?,?,?,?)",
                               (s.get("start"), s.get("end") or s.get("planned_end"), s.get("planned_end"),
                                f"imported from {bundle.get('device', 'phone')}"))
            new_id = cur.lastrowid
            have = cols("aim_samples")
            for r in samples:
                if r.get("session_id") == s.get("id"):
                    keys = [k for k in r if k in have and k != "session_id"]
                    db.c.execute(f"INSERT INTO aim_samples(session_id,{','.join(keys)}) VALUES(?,{','.join('?' * len(keys))})",
                                 [new_id] + [r[k] for k in keys])
            n += 1
        added["aim_sessions"] = n
        db.c.commit()
    total = sum(added.values())
    if mon:
        mon.event("info", f"Imported {total} records from {bundle.get('device', 'another device')}")
    return {"ok": True, "added": added, "msg": f"Imported {total} new records from {bundle.get('device', 'the file')}"}
