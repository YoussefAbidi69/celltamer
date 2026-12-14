from __future__ import annotations

import asyncio
import datetime as dt
import json
import statistics
import time
from collections import Counter, deque

import httpx

import probes
import router as routers
import decide
import speedtest
from notify import Notifier

DOWN = {"wan", "lan", "dns", "captive"}
HEADLINES = {
    "starting": "Starting…",
    "ok": "Internet is online",
    "slow": "Online — a bit slow",
    "bad": "Online — very high latency",
    "wan": "No internet — the ISP link is down",
    "lan": "This PC can't reach the router",
    "dns": "DNS isn't responding",
    "captive": "Traffic is being redirected",
    "planned": "Reconnecting on purpose",
}
DETAILS = {
    "starting": "Running the first checks.",
    "ok": "Router, internet and DNS all respond normally.",
    "slow": "Everything works, but latency is above your 'slow' threshold.",
    "bad": "Latency is very high — calls, games and pages will lag. Often caused by a busy link (bufferbloat) or weak signal.",
    "wan": "The router answers, but nothing beyond it does. This is the box's mobile connection / the operator's side — the case auto-recovery fixes.",
    "lan": "The router itself doesn't answer. Check your Wi-Fi or cable, or the box may be restarting.",
    "dns": "Pings get through but name lookups fail, so websites won't open. Reconnecting data usually fixes it.",
    "captive": "Web requests are redirected to another page — usually the data quota is used up or the operator is showing a notice.",
    "planned": "Celltamer is reconnecting mobile data on purpose (compare / find B3 / manual). Not counted as an outage.",
}
ACTION_LABEL = {"reconnect": "Mobile data reconnect", "reboot": "Router restart"}


def _med(xs):
    return statistics.median(xs) if xs else None


class Monitor:
    def __init__(self, cfg: dict, db):
        self.cfg = cfg
        self.db = db
        self.recent: deque = deque(maxlen=1000)
        self.status = "starting"
        self.last: dict | None = None
        self.fails = 0
        self.cooldown_until = 0.0
        self.busy: str | None = None
        self.last_action: dict | None = None
        self.reboot_times: deque = deque()
        self.outage: dict | None = None
        self.router_ip: str | None = None
        self.router: routers.NoRouter = routers.NoRouter(None)
        self.router_info: dict = {}
        self.router_error: str | None = None
        self._router_err_logged = 0.0
        self.last_cell: str | None = None
        self.last_anchor: str | None = None
        self.aim_buf: deque = deque(maxlen=900)   # live readings while aiming
        self._aim_last = 0.0
        self.aim_session: dict | None = None
        self.job: dict | None = None            # running "Reconnect & compare" / "Find B3 anchor"
        self._planned_until = 0.0               # internet cuts we cause on purpose aren't outages
        self.slow_runs: list[float] = []         # slow-line recovery
        self.slow_last_end: float | None = None
        self.slow_last_helped: bool | None = None
        self.fake_pings = 0                     # internet "faster" than the router = answered locally
        self.ping_warning: str | None = None
        self.last_recovery: float | None = None # last automatic reconnect/restart
        self.guard_runs: list[float] = []
        self.guard_pre_done: str | None = None
        self.guard_last: dict | None = None
        self.avoid_since: float | None = None
        self._job_task: asyncio.Task | None = None
        self.speed_running = False
        self.next_speed = time.time() + 120
        self.bad_since: float | None = None
        self.bad_alerted = False
        self.notifier = Notifier(lambda: self.cfg["alerts"], self.event)
        self.http = httpx.Client(timeout=4, follow_redirects=False)
        self._tasks: list[asyncio.Task] = []
        self._wake: asyncio.Event | None = None

    # ---------- helpers ----------
    def event(self, level: str, msg: str):
        self.db.x("INSERT INTO events VALUES(?,?,?)", (time.time(), level, msg))
        print(time.strftime("%H:%M:%S"), level.upper(), msg, flush=True)

    async def setup_router(self):
        ip = self.cfg["router"].get("ip") or "auto"
        if ip == "auto":
            ip = await asyncio.to_thread(probes.default_gateway) or "192.168.8.1"
        self.router_ip = ip
        iface = await asyncio.to_thread(probes.lan_iface, ip)
        probes.BIND_IFACE = iface
        probes.DNS_FALLBACK = ip
        if iface:
            self.event("info", f"Pings go out through {iface} directly (VPN / proxy apps can't fake them)")
        self.router = routers.build(self.cfg, ip)
        self.router_info, self.router_error = {}, None
        self.event("info", f"Router {ip} · driver: {self.router.driver}")

    # ---------- lifecycle ----------
    async def start(self):
        self._wake = asyncio.Event()
        # close outages left open by a previous run
        last = self.db.one("SELECT max(ts) AS ts FROM checks")
        self.db.x("UPDATE outages SET end=?, fixed_by=coalesce(fixed_by,'Monitor stopped') WHERE end IS NULL",
                  ((last or {}).get("ts") or time.time(),))
        for o in self.db.q("SELECT id, planned_end FROM aim_sessions WHERE end IS NULL"):
            last = self.db.one("SELECT max(ts) AS ts FROM aim_samples WHERE session_id=?", (o["id"],))
            self.db.x("UPDATE aim_sessions SET end=? WHERE id=?", ((last or {}).get("ts") or o["planned_end"], o["id"]))
        await self.setup_router()
        self.event("info", "Celltamer started")
        for coro in (self._check_loop(), self._router_loop(), self._net_loop(), self._speed_loop(), self._prune_loop(),
                     self._guard_loop()):
            self._tasks.append(asyncio.create_task(coro))

    async def stop(self):
        for t in self._tasks:
            t.cancel()
        self.http.close()

    def spawn(self, coro):
        t = asyncio.get_running_loop().create_task(coro)
        self._tasks.append(t)
        return t

    def check_now(self):
        if self._wake:
            self._wake.set()

    # ---------- main check loop ----------
    async def _check_loop(self):
        while True:
            t0 = time.time()
            try:
                await self.check_once()
            except Exception as e:  # never let the loop die
                self.event("error", f"Check failed: {e!r}")
            wait = max(0.5, float(self.cfg["interval"]) - (time.time() - t0))
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=wait)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def check_once(self):
        targets = list(self.cfg["targets"])[:4]

        async def none():
            return None

        gw_task = asyncio.to_thread(probes.ping, self.router_ip, 1500, 80) if self.router_ip else none()
        res = await asyncio.gather(
            gw_task,
            *[asyncio.to_thread(probes.ping, t, 2000) for t in targets],
            asyncio.to_thread(probes.dns_check),
            asyncio.to_thread(probes.http_check, self.http),
            return_exceptions=True,  # one broken probe must never stop the whole check
        )
        errs = [r for r in res if isinstance(r, BaseException)]
        if errs and time.time() - getattr(self, "_probe_err_logged", 0) > 600:
            self._probe_err_logged = time.time()
            self.event("warning", f"A network probe failed: {errs[0]!r} (the other checks continue)")
        res = [None if isinstance(r, BaseException) else r for r in res]
        if res[-1] is None:
            res[-1] = (None, "fail")
        gw, tp, dns_ms, (http_ms, http_state) = res[0], res[1:1 + len(targets)], res[-2], res[-1]
        ok_pings = [v for v in tp if v is not None]
        # A real internet ping can't beat the ping to the router. If it does, a VPN / proxy app is answering
        # locally (e.g. 0.3 ms) — then ping proves nothing: use the web check for "online" and latency instead.
        if gw is not None and ok_pings:
            self.fake_pings = self.fake_pings + 1 if min(ok_pings) < max(1.5, 0.9 * gw) else 0
        fake_mode = self.fake_pings >= 3
        if fake_mode:
            if not self.ping_warning:
                self.ping_warning = ("Pings to the internet are answered by an app on this computer (VPN/proxy in "
                                     "TUN mode, e.g. 'net-merge'), so they're not real. Using web requests instead — "
                                     "turn that app off for accurate ping.")
                self.event("warning", "Fake pings detected (internet faster than the router) — VPN/proxy app active? "
                                      "Measuring with web requests instead.")
            tp = [None] * len(tp)
            ok_pings = []
        elif self.ping_warning and self.fake_pings == 0:
            self.ping_warning = None
            self.event("info", "Pings are real again")
        online = bool(ok_pings) or http_state == "ok"
        th = self.cfg["thresholds"]
        latency = min(ok_pings) if ok_pings else (http_ms if http_state == "ok" else None)

        if not online:
            status = "wan" if gw is not None else "lan"
        elif http_state == "captive":
            status = "captive"
        elif dns_ms is None:
            status = "dns"
        elif latency is not None and latency >= th["bad_ms"]:
            status = "bad"
        elif latency is not None and latency >= th["slow_ms"]:
            status = "slow"
        else:
            status = "ok"

        now = time.time()
        if status in DOWN and now < self._planned_until:
            status = "planned"
        row = {"ts": now, "status": status, "gw": gw, "latency": latency, "dns": dns_ms,
               "http": http_ms, "http_state": http_state,
               "lost": (0 if http_state == "ok" else len(tp)) if fake_mode else len(tp) - len(ok_pings),
               "sent": len(tp), "targets": dict(zip(targets, tp)), "speedtest": self.speed_running}
        self.db.x("INSERT INTO checks VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (now, status, gw, latency, dns_ms, http_ms, row["lost"], row["sent"],
                   json.dumps(row["targets"]), int(self.speed_running)))
        self.recent.append(row)
        prev, self.status, self.last = self.status, status, row
        if status != prev and prev != "starting":
            lvl = "warning" if status in DOWN or status == "bad" else "info"
            self.event(lvl, f"{HEADLINES[status]}" + (f" ({latency:.0f} ms)" if latency else ""))

        self.fails = self.fails + 1 if status in ("wan", "dns") else 0
        await self._track_outage(status, now)
        self._maybe_recover(now)
        await self._slow_alert(status, latency, now)
        self._maybe_slow_fix(now)
        if status not in DOWN:
            await self.notifier.flush()

    # ---------- outages ----------
    async def _track_outage(self, status: str, now: float):
        down = status in DOWN
        if down and not self.outage:
            oid = self.db.x("INSERT INTO outages(start,end,cause,fixed_by) VALUES(?,?,?,?)",
                            (now, None, status, None))
            self.outage = {"id": oid, "start": now, "cause": status, "fixed_by": None,
                           "reconnects": 0, "seen": Counter()}
            if self.cfg["alerts"]["on_outage"]:
                await self.notifier.send("Internet down", HEADLINES[status], 4, "warning", queue=False)
        if down:
            self.outage["seen"][status] += 1
        elif self.outage:
            o, self.outage = self.outage, None
            dur = now - o["start"]
            fixed = o["fixed_by"] or "Recovered on its own"
            self.db.x("UPDATE outages SET end=?, fixed_by=? WHERE id=?", (now, fixed, o["id"]))
            self.event("info", f"Back online after {fmt_dur(dur)} — {fixed.lower()}")
            if self.cfg["alerts"]["on_outage"] and dur >= self.cfg["alerts"]["min_outage_s"]:
                await self.notifier.send(
                    "Back online",
                    f"Down for {fmt_dur(dur)} from {time.strftime('%H:%M', time.localtime(o['start']))}. "
                    f"Cause: {HEADLINES[o['cause']].lower()}. Fixed by: {fixed.lower()}.",
                    3, "white_check_mark")

    # ---------- auto-recovery ----------
    @property
    def active(self) -> bool:
        return self.cfg.get("mode", "passive") == "active"

    PASSIVE_MSG = "Celltamer is in Passive mode (observe only) — switch to Active in Settings to act on the router"

    def _maybe_recover(self, now: float):
        if not self.active:
            return
        rc = self.cfg["recovery"]
        if self.status not in ("wan", "dns") or not rc["enabled"] or self.busy or (self.job and not self.job.get("done")):
            return
        if not self.router.can_control or self.fails < rc["fail_checks"] or now < self.cooldown_until:
            return
        while self.reboot_times and self.reboot_times[0] < now - 3600:
            self.reboot_times.popleft()
        o = self.outage or {"reconnects": 0}
        if o["reconnects"] >= rc["reboot_after_reconnects"] and len(self.reboot_times) < rc["max_reboots_per_hour"]:
            kind = "reboot"
            self.cooldown_until = now + max(rc["cooldown_s"], 180)
            o["reconnects"] = 0
        else:
            kind = "reconnect"
            self.cooldown_until = now + rc["cooldown_s"]
            o["reconnects"] += 1
        self.event("warning", f"{self.fails} failed checks in a row — trying {ACTION_LABEL[kind].lower()}")
        asyncio.create_task(self.do_action(kind, auto=True))

    async def do_action(self, kind: str, auto: bool = False) -> tuple[bool, str]:
        if not self.active:
            return False, self.PASSIVE_MSG
        if self.busy:
            return False, f"Already running: {ACTION_LABEL[self.busy]}"
        if not self.router.can_control:
            return False, "No router driver configured (Settings → Router)"
        self.busy = kind
        label = ACTION_LABEL[kind]
        if not auto:  # cut on purpose (button, compare, find B3, anchor guard) → not an outage
            self._planned_until = time.time() + (240 if kind == "reboot" else 90)
        try:
            if not auto:
                self.event("action", f"{label} requested from dashboard")
            if kind == "reconnect":
                await asyncio.to_thread(self.router.reconnect, self.cfg["recovery"]["data_off_s"])
            else:
                await asyncio.to_thread(self.router.reboot)
                self.reboot_times.append(time.time())
            self.last_action = {"kind": kind, "label": label, "ts": time.time(), "auto": auto, "ok": True}
            if auto:
                self.last_recovery = time.time()
            else:
                self._planned_until = max(self._planned_until, time.time() + (180 if kind == "reboot" else 45))
            if self.outage:
                self.outage["fixed_by"] = label + ("" if auto else " (manual)")
            self.event("action", f"{label} sent to router" + (" automatically" if auto else ""))
            return True, f"{label} sent"
        except Exception as e:
            self.last_action = {"kind": kind, "label": label, "ts": time.time(), "auto": auto,
                                "ok": False, "error": str(e)}
            self.event("error", f"{label} failed: {e}")
            return False, str(e)
        finally:
            self.busy = None
            self.check_now()

    # ---------- latency alert ----------
    async def _slow_alert(self, status, latency, now):
        a = self.cfg["alerts"]
        if status == "bad" and not self.speed_running:
            self.bad_since = self.bad_since or now
            if a["on_slow"] and not self.bad_alerted and now - self.bad_since >= a["slow_minutes"] * 60:
                self.bad_alerted = True
                await self.notifier.send("Connection very slow",
                                         f"Latency around {latency:.0f} ms for {a['slow_minutes']}+ minutes.",
                                         3, "turtle")
        elif status in ("ok", "slow"):
            self.bad_since, self.bad_alerted = None, False

    # ---------- router polling ----------
    async def _net_loop(self):
        """Switched Wi-Fi or plugged into another box? Follow the new router instead of the old address."""
        while True:
            await asyncio.sleep(15)
            if (self.cfg["router"].get("ip") or "auto") != "auto" or self.busy:
                continue
            try:
                gw = await asyncio.to_thread(probes.default_gateway)
            except Exception:
                gw = None
            if gw and gw != self.router_ip:
                self.event("action", f"Network changed — router {self.router_ip} → {gw}")
                await self.setup_router()

    async def _router_loop(self):
        last_signal = 0.0
        while True:
            if self.router.driver != "none" and not self.busy and self.status != "lan":
                try:
                    self.router_info = await asyncio.to_thread(self.router.info)
                    self.router_error = None
                    ri = self.router_info
                    self._note_cell(ri)
                    if time.time() - last_signal >= 60 and (ri.get("rsrp") is not None or ri.get("sinr") is not None):
                        last_signal = time.time()
                        self.db.x("INSERT INTO signal(ts,net,band,rsrp,rsrq,sinr,rssi,lte_rsrp,lte_rsrq,lte_sinr,"
                                  "dl_rate,ul_rate,cell,pci,anchor) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                  (last_signal, ri.get("net"), ri.get("band"), ri.get("rsrp"), ri.get("rsrq"),
                                   ri.get("sinr"), ri.get("rssi"), ri.get("lte_rsrp"), ri.get("lte_rsrq"),
                                   ri.get("lte_sinr"), ri.get("dl_rate"), ri.get("ul_rate"),
                                   _s(ri.get("cell")), _s(ri.get("pci")), _s(ri.get("anchor_band"))))
                except Exception as e:
                    self.router_error = str(e) or e.__class__.__name__
                    if time.time() - self._router_err_logged > 600:
                        self._router_err_logged = time.time()
                        self.event("warning", f"Can't read router: {self.router_error}")
            await asyncio.sleep(15)

    def _note_cell(self, ri: dict):
        anchor = _s(ri.get("anchor_band"))
        if anchor:
            if self.last_anchor is None:
                row = self.db.one("SELECT anchor FROM signal WHERE anchor IS NOT NULL ORDER BY ts DESC LIMIT 1")
                self.last_anchor = (row or {}).get("anchor") or anchor
            if anchor != self.last_anchor:
                self.event("warning", f"Anchor band changed: B{self.last_anchor} → B{anchor} "
                                      f"(carriers {'+'.join('B' + b for b in ri.get('lte_bands') or [])})")
                self.last_anchor = anchor
        cell = _s(ri.get("cell"))
        if not cell:
            return
        if self.last_cell is None:
            row = self.db.one("SELECT cell FROM signal WHERE cell IS NOT NULL ORDER BY ts DESC LIMIT 1")
            self.last_cell = (row or {}).get("cell") or cell
        if cell != self.last_cell:
            self.event("warning", f"Cell changed: {self.last_cell} → {cell} (PCI {ri.get('pci') or '?'}, "
                                  f"{ri.get('net') or ''}, band {ri.get('band') or '?'})")
            self.last_cell = cell

    # ---------- aiming mode ----------
    async def _aim_sample(self) -> None:
        """One live router reading (at most every 1.5 s, shared by all viewers and the recorder)."""
        now = time.time()
        if now - self._aim_last < 1.5 or self.router.driver == "none":
            return
        self._aim_last = now
        sess = self.aim_session
        if self.busy:  # reconnect/restart in progress: the timeline shows it as a gap + event
            if sess:
                self.db.x("INSERT INTO aim_samples(session_id,ts,ok) VALUES(?,?,0)", (sess["id"], now))
            return
        try:
            ri = await asyncio.to_thread(self.router.info)
            self.router_info, self.router_error = ri, None
            self._note_cell(ri)
            r = {"ts": now, **{k: ri.get(k) for k in AIM_KEYS}, "score": aim_score(ri),
                 "ping": (self.last or {}).get("latency")}
            self.aim_buf.append(r)
            if sess:
                self.db.x("INSERT INTO aim_samples VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (sess["id"], now, 1, r["score"], _s(r.get("cell")), _s(r.get("pci")),
                           _s(r.get("anchor_band")), r.get("net"), r.get("lte_rsrp"), r.get("lte_rsrq"),
                           r.get("lte_sinr"), r.get("sinr"), r.get("ping")))
        except Exception as e:
            self.router_error = str(e)
            if sess:
                self.db.x("INSERT INTO aim_samples(session_id,ts,ok) VALUES(?,?,0)", (sess["id"], now))

    async def aim_read(self) -> dict:
        await self._aim_sample()
        sess = self.aim_session
        return {"now": time.time(), "mode": "active" if self.active else "passive",
                "error": self.router_error, "driver": self.router.driver,
                "readings": list(self.aim_buf)[-120:], "status": self.status, "ping": (self.last or {}).get("latency"),
                "busy": self.busy, "session": self.session_info(), "job": self.job}

    # ---------- slow-line recovery: "alive but terrible" → reconnect, verify, escalate ----------
    def _maybe_slow_fix(self, now: float):
        if not self.active:
            return
        c = self.cfg.get("slow_recovery", {})
        if not c.get("enabled") or not self.router.can_control:
            return
        rc = self.cfg["recovery"]
        busy = bool(self.busy or (self.job and not self.job.get("done")) or self.speed_running or self.aim_session
                    or self.outage)
        reboots = [t for t in self.reboot_times if t > now - 3600]
        action, stats = decide.slow_line_due(
            list(self.recent), now, {**c, "interval": self.cfg["interval"]},
            {"busy": busy, "runs": self.slow_runs, "last_end": self.slow_last_end,
             "last_helped": self.slow_last_helped, "reboots_ok": len(reboots) < rc["max_reboots_per_hour"]})
        if not action:
            return
        self.slow_runs = [t for t in self.slow_runs if t > now - 86400] + [now]
        self.job = {"kind": "slowfix", "started": now, "stage": "starting", "left": None, "done": False,
                    "tries": [], "max_tries": 1, "origin": "slow line"}
        self._job_task = self.spawn(self._slow_fix(action, stats))

    async def _slow_fix(self, action: str, before: dict):
        job, c = self.job, self.cfg.get("slow_recovery", {})
        g = self.cfg.get("anchor_guard", {})
        avoid = str(g.get("avoid_band", "20"))
        anchor_before = (self.router_info or {}).get("anchor_band")
        what = "router restart" if action == "restart" else "mobile data reconnect"
        self.event("warning", f"Line very slow for {c.get('minutes', 3)} min (ping {_ms(before.get('ping'))}, "
                              f"loss {before.get('loss', 0):.0f}%) while the router is fine — trying a {what}")
        after_ping = after_loss = None
        try:
            if action == "restart":
                job["stage"] = "restarting router"
                await self.do_action("reboot", auto=False)
                t0 = time.time()
                while time.time() - t0 < 300 and self.status not in ("ok", "slow", "bad"):
                    job.update(stage="waiting for the router", left=round(300 - (time.time() - t0)))
                    await asyncio.sleep(5)
                await asyncio.sleep(20)
            else:
                await self._reconnect_and_settle()
                # same reconnect is a free chance to leave the crowded anchor band
                tries = 0
                while g.get("enabled") and (self.router_info or {}).get("anchor_band") == avoid and tries < 2:
                    tries += 1
                    job["stage"] = f"trying for a better anchor ({tries}/2)"
                    await self._reconnect_and_settle()
            # measure for 60 s
            t_after = time.time()
            while time.time() - t_after < 60:
                job.update(stage="measuring after", left=round(60 - (time.time() - t_after)))
                await asyncio.sleep(5)
            w = [r for r in self.recent if r["ts"] >= t_after and r["status"] in ("ok", "slow", "bad")]
            lat = [r["latency"] for r in w if r.get("latency") is not None]
            sent = sum(r["sent"] for r in w)
            after_ping = statistics.median(lat) if lat else None
            after_loss = 100 * sum(r["lost"] for r in w) / sent if sent else None
            bp = before.get("ping")
            helped = (after_ping is not None and after_ping < c.get("ping_ms", 500)
                      and (bp is None or after_ping <= 0.6 * bp) and (after_loss or 0) < c.get("loss_pct", 10))
        except asyncio.CancelledError:
            helped = None
            raise
        except Exception as e:
            helped = False
            self.event("error", f"Slow-line fix failed: {e}")
        finally:
            anchor_after = (self.router_info or {}).get("anchor_band")
            result = "fixed" if helped else ("cancelled" if helped is None else "not fixed")
            self.db.x("INSERT INTO slow_fixes VALUES(?,?,?,?,?,?,?,?,?)",
                      (job["started"], action, before.get("ping"), before.get("loss"), after_ping, after_loss,
                       anchor_before, anchor_after, result))
            self.slow_last_end, self.slow_last_helped = time.time(), helped
            head = (f"Fixed by {what}: ping {_ms(before.get('ping'))} → {_ms(after_ping)}" if helped else
                    f"{what.capitalize()} didn't fix the slow line (ping {_ms(before.get('ping'))} → {_ms(after_ping)})")
            if anchor_before and anchor_after and anchor_before != anchor_after:
                head += f", anchor B{anchor_before} → B{anchor_after}"
            job.update(done=True, stage="done", left=None, finished=time.time(),
                       result={"verdict": "better" if helped else "same", "headline": head, "reasons": []})
            self.event("action" if helped else "warning", "Slow-line recovery: " + head)
            if helped is not None:
                await self.notifier.send("Slow line fixed" if helped else "Line still slow", head, 3,
                                         "wrench" if helped else "warning")

    def slow_state(self) -> dict:
        c = self.cfg.get("slow_recovery", {})
        day = time.time() - 86400
        rows = self.db.q("SELECT * FROM slow_fixes WHERE ts >= ? ORDER BY ts DESC", (day,))
        return {"enabled": bool(c.get("enabled")), "ping_ms": c.get("ping_ms"), "today": len(rows),
                "fixed": sum(1 for r in rows if r["result"] == "fixed"), "last": rows[0] if rows else None}

    # ---------- anchor guard: keep the 4G anchor off the crowded band ----------
    def guard_state(self) -> dict:
        g = self.cfg.get("anchor_guard", {})
        now = time.time()
        return {"enabled": bool(g.get("enabled")), "avoid": g.get("avoid_band", "20"),
                "anchor": (self.router_info or {}).get("anchor_band"), "pre_evening": g.get("pre_evening"),
                "pre_done_today": self.guard_pre_done == time.strftime("%Y-%m-%d"),
                "runs_today": sum(1 for t in self.guard_runs if t > now - 86400), "max_per_day": g.get("max_per_day"),
                "last": self.guard_last}

    async def _guard_loop(self):
        await asyncio.sleep(30)
        while True:
            try:
                self._guard_tick()
            except Exception as e:
                self.event("error", f"Anchor guard: {e!r}")
            await asyncio.sleep(30)

    def _guard_tick(self):
        if not self.active:
            return
        g = self.cfg.get("anchor_guard", {})
        anchor = (self.router_info or {}).get("anchor_band")
        now, lt = time.time(), time.localtime()
        today = time.strftime("%Y-%m-%d", lt)
        avoid = str(g.get("avoid_band", "20"))
        self.avoid_since = (self.avoid_since or now) if anchor == avoid else None
        # pre-evening window reached while already on a good anchor → nothing to do today
        ph, pm = (int(x) for x in str(g.get("pre_evening", "18:30")).split(":"))
        if anchor and anchor != avoid and lt.tm_hour * 60 + lt.tm_min >= ph * 60 + pm:
            self.guard_pre_done = today
        self.guard_runs = [t for t in self.guard_runs if t > now - 86400]
        busy = bool(self.busy or (self.job and not self.job.get("done")) or self.speed_running or self.aim_session)
        reason = decide.anchor_guard_due(
            now, (lt.tm_hour, lt.tm_min), today, anchor, g,
            {"online": self.status in ("ok", "slow", "bad"), "busy": busy, "runs": self.guard_runs,
             "pre_done": self.guard_pre_done, "avoid_since": self.avoid_since, "last_recovery": self.last_recovery})
        if not reason:
            return
        if reason == "pre-evening check":
            self.guard_pre_done = today
        r = self.start_job("fish", max_tries=int(g.get("max_tries", 4)), origin=reason)
        if r.get("ok"):
            self.guard_runs.append(now)
            self.guard_last = {"ts": now, "reason": reason}

    # ---------- Reconnect & compare / Find B3 anchor ----------
    async def _measure(self, seconds: float, stage: str) -> dict | None:
        """Read the router every ~2 s for `seconds` and summarize."""
        readings, end = [], time.time() + seconds
        while time.time() < end:
            self.job.update(stage=stage, left=round(end - time.time()))
            self._aim_last = 0  # force a fresh reading
            await self._aim_sample()
            r = self.aim_buf[-1] if self.aim_buf else None
            if r and r["ts"] >= time.time() - 3:
                readings.append(r)
            await asyncio.sleep(2)
        return decide.summarize(readings)

    async def _reconnect_and_settle(self) -> bool:
        self.job.update(stage="reconnecting", left=None)
        ok, msg = await self.do_action("reconnect", auto=False)
        if not ok:
            self.job["error"] = msg
            return False
        # wait until the router reports data again (max 60 s), then 10 s more so it settles
        t0 = time.time()
        while time.time() - t0 < 60:
            self.job.update(stage="waiting for the connection", left=round(60 - (time.time() - t0)))
            self._aim_last = 0
            await self._aim_sample()
            if self.router_error is None and (self.router_info or {}).get("connected") is not False \
                    and self.status not in ("lan",):
                break
            await asyncio.sleep(3)
        await asyncio.sleep(10)
        return True

    def start_job(self, kind: str, max_tries: int = 4, origin: str | None = None) -> dict:
        if not self.active:
            return {"ok": False, "msg": self.PASSIVE_MSG}
        if self.job and not self.job.get("done"):
            return {"ok": False, "msg": "Already running: " + self.job["kind"]}
        if not self.router.can_control:
            return {"ok": False, "msg": "No router driver configured (Settings → Router)"}
        if self.busy:
            return {"ok": False, "msg": "The router is busy — try again in a minute"}
        self.job = {"kind": kind, "started": time.time(), "stage": "starting", "left": None, "done": False,
                    "tries": [], "max_tries": max(1, min(int(max_tries), 8)), "origin": origin}
        self._job_task = self.spawn(self._run_job())
        return {"ok": True, "job": self.job}

    def cancel_job(self):
        if self._job_task and not self._job_task.done():
            self._job_task.cancel()
        if self.job and not self.job.get("done"):
            self.job.update(done=True, stage="cancelled")

    async def _run_job(self):
        job = self.job
        label = {"compare": "Reconnect & compare", "fish": "Find B3 anchor"}[job["kind"]]
        if job.get("origin"):
            label = f"Anchor guard ({job['origin']})"
        self.event("action", f"{label} started")
        try:
            before = await self._measure(20, "measuring before")
            job["before"] = before
            if job["kind"] == "compare":
                if await self._reconnect_and_settle():
                    after = await self._measure(30, "measuring after")
                    job["after"] = after
                    job["result"] = decide.decide(before, after)
                else:
                    job["result"] = {"verdict": "failed", "headline": "Reconnect failed", "reasons": [job.get("error", "")]}
            else:  # fish: reconnect until anchored off B20 with usable quality
                if decide.good_anchor(before):
                    job["result"] = {"verdict": "better", "headline": f"Already off B20 (anchor B{before['anchor']})",
                                     "reasons": ["Nothing to do — this is what we were looking for."]}
                else:
                    best = before
                    for i in range(job["max_tries"]):
                        job["try"] = i + 1
                        if not await self._reconnect_and_settle():
                            break
                        s = await self._measure(16, f"checking try {i + 1}/{job['max_tries']}")
                        job["tries"].append(s)
                        if s and (best is None or (s.get("score") or 0) > (best.get("score") or 0)):
                            best = s
                        if decide.good_anchor(s):
                            break
                    last = job["tries"][-1] if job["tries"] else None
                    if decide.good_anchor(last):
                        job["result"] = {"verdict": "better",
                                         "headline": f"Got anchor B{last['anchor']} on try {len(job['tries'])}",
                                         "reasons": decide.decide(before, last)["reasons"]}
                    else:
                        anchors = sorted({t["anchor"] for t in job["tries"] if t and t.get("anchor")})
                        job["result"] = {"verdict": "same", "headline": "Still on B20 after "
                                         f"{len(job['tries'])} reconnects",
                                         "reasons": [f"Anchors seen: {', '.join('B' + a for a in anchors) or '—'}. "
                                                     "The network keeps choosing B20 at this position — try another "
                                                     "aiming position, or ask your operator to move your anchor."]}
            res = job["result"]
            self.event("action" if res["verdict"] != "failed" else "warning",
                       f"{label}: {res['headline']}" + (f" — {res['reasons'][0]}" if res.get("reasons") else ""))
        except asyncio.CancelledError:
            job["result"] = {"verdict": "failed", "headline": "Cancelled", "reasons": []}
            raise
        except Exception as e:
            job["result"] = {"verdict": "failed", "headline": "Error", "reasons": [str(e)]}
        finally:
            job.update(done=True, stage="done", left=None, finished=time.time())
            self.db.x("INSERT INTO aim_jobs(ts,kind,verdict,result_json) VALUES(?,?,?,?)",
                      (job["started"], job["kind"], (job.get("result") or {}).get("verdict"),
                       json.dumps({k: job.get(k) for k in ("before", "after", "tries", "result")}, default=str)))

    # ---------- aiming session recorder ----------
    def session_info(self) -> dict | None:
        sess = self.aim_session
        if not sess:
            return None
        n = self.db.one("SELECT count(*) AS n, sum(ok) AS ok FROM aim_samples WHERE session_id=?", (sess["id"],))
        return {"id": sess["id"], "start": sess["start"], "planned_end": sess["planned_end"],
                "left": max(0, sess["planned_end"] - time.time()), "samples": n["n"], "ok": n["ok"] or 0}

    def start_session(self, minutes: float) -> dict:
        if self.aim_session:
            return self.session_info()
        if self.router.driver == "none":
            raise RuntimeError("No router driver set (Settings → Router)")
        now = time.time()
        minutes = max(5, min(float(minutes), 180))
        loop = asyncio.get_running_loop()  # raises before anything is written if called off the event loop
        sid = self.db.x("INSERT INTO aim_sessions(start,end,planned_end) VALUES(?,?,?)", (now, None, now + minutes * 60))
        self.aim_session = {"id": sid, "start": now, "planned_end": now + minutes * 60}
        self.event("info", f"Aiming session #{sid} started ({minutes:.0f} min) — recording every 2 s on this PC")
        self._tasks.append(loop.create_task(self._session_loop(sid)))
        return self.session_info()

    def stop_session(self) -> None:
        sess, self.aim_session = self.aim_session, None
        if sess:
            self.db.x("UPDATE aim_sessions SET end=? WHERE id=?", (time.time(), sess["id"]))
            self.event("info", f"Aiming session #{sess['id']} stopped")

    async def _session_loop(self, sid: int):
        while self.aim_session and self.aim_session["id"] == sid and time.time() < self.aim_session["planned_end"]:
            try:
                await self._aim_sample()
            except Exception:
                pass
            await asyncio.sleep(2)
        if self.aim_session and self.aim_session["id"] == sid:
            self.stop_session()

    def aim_mark(self, name: str) -> dict | None:
        now = time.time()
        recent = [r for r in self.aim_buf if r["ts"] >= now - 15]
        if not recent:
            return None
        avg = {k: _avg([r.get(k) for r in recent]) for k in ("lte_rsrp", "lte_rsrq", "lte_sinr", "rsrp", "sinr", "score")}
        last = recent[-1]
        oid = self.db.x("INSERT INTO aim_marks(ts,name,n,score,cell,pci,net,lte_rsrp,lte_rsrq,lte_sinr,rsrp,sinr,anchor) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (now, name[:60], len(recent), avg["score"], _s(last.get("cell")), _s(last.get("pci")),
                         last.get("net"), avg["lte_rsrp"], avg["lte_rsrq"], avg["lte_sinr"], avg["rsrp"], avg["sinr"],
                         _s(last.get("anchor_band"))))
        self.event("info", f"Aiming: marked '{name}' — score {avg['score']:.0f}, cell {last.get('cell')}")
        return {"id": oid, **avg}

    # ---------- speed tests ----------
    async def _speed_loop(self):
        while True:
            await asyncio.sleep(20)
            st = self.cfg["speedtest"]
            if st["enabled"] and time.time() >= self.next_speed and self.status in ("ok", "slow", "bad"):
                await self.run_speedtest(auto=True)

    async def run_speedtest(self, auto=False) -> tuple[bool, str]:
        if self.speed_running:
            return False, "A speed test is already running"
        self.speed_running = True
        self.next_speed = time.time() + self.cfg["speedtest"]["every_min"] * 60
        self.event("info", "Speed test started" + (" (scheduled)" if auto else ""))
        try:
            r = await speedtest.run(self.cfg["speedtest"]["seconds"])
            self.db.x("INSERT INTO speedtests VALUES(?,?,?,?,?,?,?,?,?)",
                      (time.time(), r["down"], r["up"], r["idle"], r["loaded_down"], r["loaded_up"],
                       r["grade"], r["mb_used"], None))
            self.event("info", f"Speed test: ↓ {r['down']:.1f} Mbps · ↑ {r['up']:.1f} Mbps · "
                               f"lag under load: {r['grade']} · used {r['mb_used']} MB")
            return True, "done"
        except Exception as e:
            self.db.x("INSERT INTO speedtests(ts,error) VALUES(?,?)", (time.time(), str(e)))
            self.event("error", f"Speed test failed: {e}")
            return False, str(e)
        finally:
            self.speed_running = False

    async def _prune_loop(self):
        while True:
            cut = time.time() - self.cfg["retention_days"] * 86400
            for t in ("checks", "events", "signal"):
                self.db.x(f"DELETE FROM {t} WHERE ts < ?", (cut,))
            await asyncio.sleep(6 * 3600)

    # ---------- API views ----------
    def state(self) -> dict:
        now = time.time()
        w1 = [c for c in self.recent if c["ts"] >= now - 60]
        w5 = [c for c in self.recent if c["ts"] >= now - 300]
        lat5 = [c["latency"] for c in w5 if c["latency"] is not None]
        jitter = (statistics.mean(abs(a - b) for a, b in zip(lat5, lat5[1:])) if len(lat5) > 1 else None)
        sent = sum(c["sent"] for c in w5)
        midnight = dt.datetime.combine(dt.date.today(), dt.time()).timestamp()
        up = self.db.one("SELECT count(*) AS n, sum(status IN ('wan','lan','dns','captive')) AS d "
                         "FROM checks WHERE ts >= ?", (midnight,))
        gwv = [c["gw"] for c in w1 if c["gw"] is not None]
        last_speed = self.db.one("SELECT * FROM speedtests WHERE error IS NULL ORDER BY ts DESC LIMIT 1")
        rc = self.cfg["recovery"]
        return {
            "now": now,
            "mode": "active" if self.active else "passive",
            "status": self.status,
            "headline": HEADLINES[self.status],
            "detail": DETAILS[self.status],
            "last": self.last,
            "stats": {
                "ping": _med([c["latency"] for c in w1 if c["latency"] is not None]),
                "gw": _med(gwv),
                "jitter": jitter,
                "loss": (100 * sum(c["lost"] for c in w5) / sent) if sent else None,
                "uptime_today": (100 * (1 - (up["d"] or 0) / up["n"])) if up and up["n"] else None,
            },
            "router": {"ip": self.router_ip, "driver": self.router.driver,
                       "can_control": self.router.can_control, "error": self.router_error,
                       **self.router_info},
            "recovery": {"enabled": rc["enabled"], "fails": self.fails, "fail_checks": rc["fail_checks"],
                         "cooldown_left": max(0, self.cooldown_until - now), "busy": self.busy,
                         "last_action": self.last_action,
                         "reboots_last_hour": len([t for t in self.reboot_times if t > now - 3600])},
            "outage": ({"since": self.outage["start"], "cause": self.outage["cause"]} if self.outage else None),
            "speed": {"running": self.speed_running, "last": last_speed,
                      "next_at": self.next_speed if self.cfg["speedtest"]["enabled"] else None},
            "alerts": {"configured": bool(self.cfg["alerts"]["ntfy_topic"]), "queued": len(self.notifier.queue)},
            "guard": self.guard_state(),
            "slow_fix": self.slow_state(),
            "ping_warning": self.ping_warning, "ping_iface": probes.BIND_IFACE,
        }

    def history(self, minutes: int) -> dict:
        minutes = max(5, min(minutes, 60 * 24 * 7))
        now = time.time()
        since = now - minutes * 60
        rows = self.db.q("SELECT ts,status,gw,latency,lost,sent FROM checks WHERE ts >= ? ORDER BY ts", (since,))
        step = max(float(self.cfg["interval"]), minutes * 60 / 360)
        buckets: dict[int, list] = {}
        for r in rows:
            buckets.setdefault(int((r["ts"] - since) // step), []).append(r)
        pts = []
        for i in sorted(buckets):
            b = buckets[i]
            lat = [r["latency"] for r in b if r["latency"] is not None]
            gw = [r["gw"] for r in b if r["gw"] is not None]
            sent = sum(r["sent"] for r in b)
            pts.append({
                "ts": b[-1]["ts"],
                "latency": statistics.mean(lat) if lat else None,
                "peak": max(lat) if lat else None,
                "gw": statistics.mean(gw) if gw else None,
                "loss": 100 * sum(r["lost"] for r in b) / sent if sent else 0,
                "down": any(r["status"] in DOWN for r in b),
            })
        return {"since": since, "until": now, "step": step, "points": pts}


AIM_KEYS = ("cell", "pci", "net", "band", "anchor_band", "lte_bands", "nr_bands", "lte_rsrp", "lte_rsrq", "lte_sinr", "rsrp", "rsrq", "sinr")


def _s(v):
    return None if v in (None, "") else str(v)


def _avg(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def aim_score(ri: dict) -> float | None:
    """0-100 position score. Weighted on the 4G anchor (what breaks in 5G NSA), then 5G quality."""
    lq, ls, ns = ri.get("lte_rsrq"), ri.get("lte_sinr"), ri.get("sinr")
    if lq is None and ls is None:  # 4G-only or 5G-SA: score the main signal
        lq, ls, ns = ri.get("rsrq"), ri.get("sinr"), None
    parts, weights = [], []
    if lq is not None:
        parts.append(max(0, min(1, (lq + 20) / 12)));  weights.append(0.4)   # RSRQ -20 → 0, -8 → 1
    if ls is not None:
        parts.append(max(0, min(1, (ls + 5) / 25)));   weights.append(0.4)   # SINR -5 → 0, 20 → 1
    if ns is not None:
        parts.append(max(0, min(1, (ns + 5) / 30)));   weights.append(0.2)   # 5G SINR -5 → 0, 25 → 1
    return round(100 * sum(p * w for p, w in zip(parts, weights)) / sum(weights)) if parts else None


def _ms(v):
    return "—" if v is None else f"{v:.0f} ms"


def fmt_dur(s: float) -> str:
    s = int(round(s))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {(s % 3600) // 60:02d}m"
