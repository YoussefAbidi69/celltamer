"""Before/after comparison for "Reconnect & compare" and "Find B3 anchor" (pure functions, easy to test)."""
from __future__ import annotations

import statistics

KEYS = ("score", "lte_rsrq", "lte_sinr", "sinr", "lte_rsrp", "ping")


def summarize(readings: list[dict]) -> dict | None:
    """Median of each metric + the most common cell / anchor band over a measuring window."""
    ok = [r for r in readings if r]
    if not ok:
        return None

    def med(k):
        xs = [r.get(k) for r in ok if r.get(k) is not None]
        return statistics.median(xs) if xs else None

    def mode(k):
        xs = [str(r.get(k)) for r in ok if r.get(k) not in (None, "")]
        return max(set(xs), key=xs.count) if xs else None

    return {"n": len(ok), **{k: med(k) for k in KEYS}, "cell": mode("cell"), "anchor": mode("anchor_band"),
            "net": mode("net")}


def decide(before: dict | None, after: dict | None) -> dict:
    """Returns {"verdict": better|worse|same|failed, "headline": str, "reasons": [str], "delta": {...}}."""
    if not after:
        return {"verdict": "failed", "headline": "No readings after the reconnect",
                "reasons": ["The router didn't answer after reconnecting — check the dashboard."], "delta": {}}
    if not before:
        return {"verdict": "same", "headline": "Nothing to compare with", "reasons": [], "delta": {}}
    d = {k: (after[k] - before[k]) if (after.get(k) is not None and before.get(k) is not None) else None
         for k in KEYS}
    points, reasons = 0.0, []

    a0, a1 = before.get("anchor"), after.get("anchor")
    if a0 != a1 and a0 and a1:
        if a0 == "20" and a1 != "20":
            points += 3
            reasons.append(f"Anchor moved off the crowded band: B20 → B{a1}")
        elif a1 == "20":
            points -= 3
            reasons.append(f"Anchor fell back to the crowded band: B{a0} → B20")
        else:
            reasons.append(f"Anchor changed: B{a0} → B{a1}")
    if before.get("cell") != after.get("cell") and after.get("cell"):
        reasons.append(f"Cell changed: {before.get('cell')} → {after.get('cell')}")

    def judge(key, label, unit, good_step, weight):
        nonlocal points
        v = d.get(key)
        if v is None or abs(v) < good_step:
            return
        points += weight * (1 if v > 0 else -1) * min(2, abs(v) / good_step)
        reasons.append(f"{label} {'+' if v > 0 else ''}{v:.0f} {unit} ({before[key]:.0f} → {after[key]:.0f})")

    judge("lte_sinr", "4G anchor SINR", "dB", 3, 1.0)
    judge("lte_rsrq", "4G anchor RSRQ", "dB", 2, 1.0)
    judge("sinr", "5G SINR", "dB", 4, 0.6)
    if d.get("ping") is not None and before.get("ping") and abs(d["ping"]) >= max(15, 0.3 * before["ping"]):
        points += -1 if d["ping"] > 0 else 1
        reasons.append(f"Ping {'+' if d['ping'] > 0 else ''}{d['ping']:.0f} ms ({before['ping']:.0f} → {after['ping']:.0f})")

    if points >= 1.5:
        verdict, head = "better", "Better — keep this"
    elif points <= -1.5:
        verdict, head = "worse", "Worse — go back"
    else:
        verdict, head = "same", "No real change"
    if not reasons:
        reasons.append("All values within normal variation")
    return {"verdict": verdict, "headline": head, "reasons": reasons, "points": round(points, 1),
            "delta": {k: (round(v, 1) if v is not None else None) for k, v in d.items()}}


def good_anchor(s: dict | None, min_sinr: float = 3) -> bool:
    """What anchor fishing is looking for: off B20 with usable 4G quality."""
    return bool(s and s.get("anchor") and s["anchor"] != "20"
                and (s.get("lte_sinr") is None or s["lte_sinr"] >= min_sinr))


def anchor_guard_due(now: float, hour_min: tuple[int, int], today: str, anchor: str | None, g: dict,
                     st: dict) -> str | None:
    """Should Celltamer try to move the anchor off the avoided band right now? Returns the reason or None.

    g  = config["anchor_guard"]; st = {"online", "busy", "runs" (timestamps), "pre_done" (date),
          "avoid_since" (ts or None), "last_recovery" (ts or None)}
    """
    if not g.get("enabled") or not anchor or anchor != str(g.get("avoid_band", "20")):
        return None
    if not st.get("online") or st.get("busy"):
        return None
    runs = st.get("runs") or []
    if sum(1 for t in runs if t > now - 3600) >= int(g.get("max_per_hour", 2)):
        return None
    if sum(1 for t in runs if t > now - 86400) >= int(g.get("max_per_day", 6)):
        return None
    last_run = max(runs) if runs else 0
    h, m = hour_min
    cur = h * 60 + m
    ph, pm = (int(x) for x in str(g.get("pre_evening", "18:30")).split(":"))
    ev0, ev1 = (int(x) for x in g.get("evening", [19, 23]))
    pre = ph * 60 + pm
    if pre <= cur < ev1 * 60 and st.get("pre_done") != today:
        return "pre-evening check"
    rec = st.get("last_recovery")
    if g.get("after_recovery", True) and rec and 60 <= now - rec <= 600 and last_run < rec:
        return "after an automatic recovery"
    since = st.get("avoid_since")
    if (g.get("evening_guard", True) and ev0 * 60 <= cur < ev1 * 60 and since and now - since >= 300
            and now - last_run >= 1800):
        return "fell back during the evening"
    return None


def slow_line_due(rows: list[dict], now: float, c: dict, st: dict) -> tuple[str | None, dict]:
    """Is the line "alive but terrible" (huge ping / loss) for long enough, with the router itself fine?

    rows: recent checks {ts, status, latency, gw, lost, sent, speedtest}
    c   = config["slow_recovery"]; st = {"busy", "runs" (ts list), "last_end" (ts), "last_helped" (bool|None),
          "reboots_ok" (bool)}
    Returns (action or None, stats) with action "reconnect" or "restart".
    """
    stats: dict = {}
    if not c.get("enabled") or st.get("busy"):
        return None, stats
    minutes = float(c.get("minutes", 3))
    since = max(now - minutes * 60, st.get("last_end") or 0)
    w = [r for r in rows if r["ts"] >= since and not r.get("speedtest") and r["status"] in ("ok", "slow", "bad")]
    expected = minutes * 60 / max(1.0, float(c.get("interval", 5)))
    if len(w) < 0.6 * expected:
        return None, stats
    lat = [r["latency"] for r in w if r.get("latency") is not None]
    gw = [r["gw"] for r in w if r.get("gw") is not None]
    sent = sum(r.get("sent") or 0 for r in w)
    stats = {"ping": statistics.median(lat) if lat else None, "router": statistics.median(gw) if gw else None,
             "loss": 100 * sum(r.get("lost") or 0 for r in w) / sent if sent else 0.0, "samples": len(w)}
    if stats["router"] is not None and stats["router"] > 50:
        return None, stats  # the LAN / Wi-Fi itself is slow — a reconnect won't help
    bad = (stats["ping"] is not None and stats["ping"] >= c.get("ping_ms", 500)) or stats["loss"] >= c.get("loss_pct", 10)
    if not bad:
        return None, stats
    runs = st.get("runs") or []
    if sum(1 for t in runs if t > now - 3600) >= int(c.get("max_per_hour", 3)):
        return None, stats
    if sum(1 for t in runs if t > now - 86400) >= int(c.get("max_per_day", 12)):
        return None, stats
    if runs and now - max(runs) < float(c.get("cooldown_min", 10)) * 60:
        return None, stats
    if (c.get("escalate_restart", True) and st.get("last_helped") is False and st.get("last_end")
            and now - st["last_end"] < 1800 and st.get("reboots_ok")):
        return "restart", stats
    return "reconnect", stats
