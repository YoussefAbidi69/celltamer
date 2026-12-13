"""Hour-of-day analysis: is the evening slowdown caused by home Wi-Fi, a busy home connection,
the operator's cell (radio congestion) or the ISP network behind the cell (backhaul)?"""
from __future__ import annotations

import bisect
import datetime as dt
import statistics
import time

from monitor import DOWN


def _med(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def _pct(xs, p):
    xs = sorted(x for x in xs if x is not None)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))] if xs else None


def _hour(ts):
    return time.localtime(ts).tm_hour


def analyse(db, cfg: dict, days: int = 7, peak=(19, 22)) -> dict:
    now = time.time()
    since = now - days * 86400
    checks = db.q("SELECT ts,status,gw,latency,lost,sent,speedtest FROM checks WHERE ts >= ? ORDER BY ts", (since,))
    checks = [c for c in checks if not c["speedtest"]]  # speed tests load the line on purpose
    sig = db.q("SELECT * FROM signal WHERE ts >= ? ORDER BY ts", (since,))
    speeds = db.q("SELECT * FROM speedtests WHERE ts >= ? AND error IS NULL", (since,))

    # ---------- per hour of day ----------
    H = [{"hour": h, "n": 0, "lat": [], "gw": [], "lost": 0, "sent": 0, "down": 0,
          "lte_rsrq": [], "lte_sinr": [], "sinr": [], "rsrq": [], "dl": [], "ul": []} for h in range(24)]
    for c in checks:
        b = H[_hour(c["ts"])]
        b["n"] += 1
        b["lat"].append(c["latency"])
        b["gw"].append(c["gw"])
        b["lost"] += c["lost"] or 0
        b["sent"] += c["sent"] or 0
        b["down"] += c["status"] in DOWN
    for s in sig:
        b = H[_hour(s["ts"])]
        for k_db, k in (("lte_rsrq", "lte_rsrq"), ("lte_sinr", "lte_sinr"), ("sinr", "sinr"), ("rsrq", "rsrq"),
                        ("dl_rate", "dl"), ("ul_rate", "ul")):
            if s.get(k_db) is not None:
                b[k].append(s[k_db])

    hours = []
    for b in H:
        hours.append({
            "hour": b["hour"], "samples": b["n"],
            "ping_med": _med(b["lat"]), "ping_p95": _pct(b["lat"], 95),
            "router_med": _med(b["gw"]), "router_p95": _pct(b["gw"], 95),
            "loss": 100 * b["lost"] / b["sent"] if b["sent"] else None,
            "down_pct": 100 * b["down"] / b["n"] if b["n"] else None,
            "lte_rsrq": _med(b["lte_rsrq"]), "lte_sinr": _med(b["lte_sinr"]),
            "sinr": _med(b["sinr"]), "rsrq": _med(b["rsrq"]),
            "traffic_dl": _med(b["dl"]), "traffic_ul": _med(b["ul"]),
        })

    # ---------- day x hour heatmap ----------
    heat = []
    for i in range(min(days, 14) - 1, -1, -1):
        d = dt.date.today() - dt.timedelta(days=i)
        a = dt.datetime.combine(d, dt.time()).timestamp()
        row = [[] for _ in range(24)]
        for c in checks:
            if a <= c["ts"] < a + 86400:
                row[_hour(c["ts"])].append(c["latency"] if c["status"] not in DOWN else 9999)
        heat.append({"day": d.strftime("%a %d"), "cells": [_med(x) if x else None for x in row]})

    # ---------- compare peak vs quiet hours ----------
    peak_hours = list(range(peak[0], peak[1]))

    def pool(hs, key, src):
        return [v for h in hs for v in H[h][src]] if src else None

    have = [h for h in range(24) if H[h]["n"] >= 30]
    quiet = sorted((h for h in have if h not in peak_hours and h not in (peak[0] - 1, peak[1])),
                   key=lambda h: _med(H[h]["lat"]) or 1e9)[:4]
    peak_n = sum(H[h]["n"] for h in peak_hours)
    res = {"days": days, "peak": list(peak), "quiet_hours": sorted(quiet), "hours": hours, "heatmap": heat,
           "checks": len(checks), "signal_samples": len(sig), "cells": by_cell(checks, sig, peak),
           "anchors": by_anchor(checks, sig, peak)}

    if peak_n < 60 or len(quiet) < 2:
        need = []
        if peak_n < 60:
            need.append(f"an evening between {peak[0]}:00 and {peak[1]}:00")
        if len(quiet) < 2:
            need.append("a few hours outside the evening (night or morning)")
        res["verdict"] = {"status": "collecting", "title": "Still collecting data",
                          "summary": "Leave Celltamer running. It needs " + " and ".join(need) + " to compare.",
                          "causes": [], "actions": []}
        return res

    P = {"lat": [v for h in peak_hours for v in H[h]["lat"]], "gw": [v for h in peak_hours for v in H[h]["gw"]]}
    Q = {"lat": [v for h in quiet for v in H[h]["lat"]], "gw": [v for h in quiet for v in H[h]["gw"]]}
    for k in ("lte_rsrq", "lte_sinr", "sinr", "dl", "ul"):
        P[k] = [v for h in peak_hours for v in H[h][k]]
        Q[k] = [v for h in quiet for v in H[h][k]]
    m = {k: (_med(P[k]), _med(Q[k])) for k in P}
    p95 = (_pct(P["lat"], 95), _pct(Q["lat"], 95))
    p_lost = sum(H[h]["lost"] for h in peak_hours) / max(1, sum(H[h]["sent"] for h in peak_hours)) * 100
    q_lost = sum(H[h]["lost"] for h in quiet) / max(1, sum(H[h]["sent"] for h in quiet)) * 100

    def fmt(v, unit=" ms"):
        return "—" if v is None else f"{v:.0f}{unit}"

    evidence = [
        {"label": "Internet ping (median)", "peak": fmt(m["lat"][0]), "quiet": fmt(m["lat"][1])},
        {"label": "Internet ping (worst 5%)", "peak": fmt(p95[0]), "quiet": fmt(p95[1])},
        {"label": "Ping to router (Wi-Fi/LAN)", "peak": fmt(m["gw"][0]), "quiet": fmt(m["gw"][1])},
        {"label": "Packet loss", "peak": f"{p_lost:.1f}%", "quiet": f"{q_lost:.1f}%"},
        {"label": "4G anchor quality (RSRQ)", "peak": fmt(m["lte_rsrq"][0], " dB"), "quiet": fmt(m["lte_rsrq"][1], " dB")},
        {"label": "4G anchor SINR", "peak": fmt(m["lte_sinr"][0], " dB"), "quiet": fmt(m["lte_sinr"][1], " dB")},
        {"label": "5G SINR", "peak": fmt(m["sinr"][0], " dB"), "quiet": fmt(m["sinr"][1], " dB")},
    ]
    if m["dl"][0] is not None:
        evidence.append({"label": "Home traffic (router download)",
                         "peak": fmt((m["dl"][0] or 0) * 8 / 1e6, " Mbps"), "quiet": fmt((m["dl"][1] or 0) * 8 / 1e6, " Mbps")})
    res["evidence"] = evidence

    lat_p, lat_q = m["lat"]
    slow = lat_p is not None and lat_q is not None and lat_p >= max(2 * lat_q, lat_q + 60)
    spiky = p95[0] is not None and p95[1] is not None and p95[0] >= max(2 * p95[1], p95[1] + 150)
    causes, actions = [], []

    gw_p, gw_q = m["gw"]
    if gw_p is not None and gw_q is not None and gw_p >= max(3 * gw_q, gw_q + 20):
        causes.append({"key": "wifi", "title": "Home Wi-Fi gets congested",
                       "why": f"Even the ping to your own router rises in the evening ({fmt(gw_q)} → {fmt(gw_p)}). "
                              "That part never leaves your home, so neighbours' Wi-Fi or your own devices crowd the channel."})
        actions += ["Use the 5 GHz Wi-Fi network (Oredoo-…-5G) or a cable for this PC, games and calls.",
                    "Change the Wi-Fi channel in the router settings (2.4 GHz: try 1, 6 or 11)."]

    def drop(k):
        a, b = m[k]
        return (b - a) if (a is not None and b is not None) else 0

    radio_drop = max(drop("lte_rsrq"), drop("lte_sinr"), drop("sinr"))
    if radio_drop >= 3:
        which = max(("lte_rsrq", "lte_sinr", "sinr"), key=drop)
        names = {"lte_rsrq": "4G anchor RSRQ", "lte_sinr": "4G anchor SINR", "sinr": "5G SINR"}
        causes.append({"key": "cell", "title": "Your operator's cell is congested at peak time",
                       "why": f"{names[which]} gets {radio_drop:.0f} dB worse in the evening "
                              f"({fmt(m[which][1], ' dB')} → {fmt(m[which][0], ' dB')}) while your router doesn't move: "
                              "more people on the same tower means more load and interference."})
        actions += ["Try locking the 4G anchor to a different band (router → Lock Band). Test one band per evening.",
                    "Re-aim the outdoor X16 unit slightly and watch the 4G anchor RSRQ/SINR on the dashboard.",
                    "Send your operator the ISP report and ask them to check the load on your cell."]

    dl_p, dl_q = m["dl"]
    line_mbps = _med([s["down"] for s in speeds if s.get("down")])
    saturated = (dl_p * 8 / 1e6 >= 0.6 * line_mbps) if (dl_p is not None and line_mbps) else (
        dl_p is not None and dl_q is not None and dl_p > 3 * max(dl_q, 50_000) and dl_p * 8 > 2e6)
    if saturated and lat_p is not None and lat_q is not None and lat_p > lat_q + 60:
        causes.append({"key": "home", "title": "Your own connection is busy (bufferbloat)",
                       "why": f"Home download traffic in the evening ({fmt(dl_p * 8 / 1e6, ' Mbps')} vs {fmt(dl_q * 8 / 1e6, ' Mbps')} at quiet hours)"
                              + (f" fills most of your ~{line_mbps:.0f} Mbps line" if line_mbps else " is much higher")
                              + ". Streaming or downloads fill the queue and every ping waits behind them."})
        actions += ["Limit download/upload speed at about 80% of your evening speed (router speed limit, or an OpenWrt router with SQM/cake).",
                    "Schedule big downloads and updates for the night."]

    grades = [s["grade"] for s in speeds if s.get("grade")]
    if grades and sum(g in ("D", "F") for g in grades) / len(grades) >= 0.5 and not any(c["key"] == "home" for c in causes):
        actions.append("Speed tests show ping jumps a lot under load (grade D/F): a speed limit at ~80% "
                       "of your speed would keep ping low whenever someone streams.")

    if (slow or spiky) and not causes:
        causes.append({"key": "backhaul", "title": "Congestion inside the operator's network",
                       "why": "Ping rises in the evening while your Wi-Fi, home traffic and radio quality stay the same. "
                              "The bottleneck is behind the tower (the link from the tower to the operator's core)."})
        actions += ["Only your operator can fix this. Send them the ISP report showing the evening latency with good signal.",
                    "A band/cell lock to another tower can help if it's served by a different link."]

    # which anchor band carried the slow evenings?
    anc = [a for a in res["anchors"] if a["eve_samples"]]
    eve_total = sum(a["eve_samples"] for a in anc)
    if (slow or spiky) and eve_total >= 60:
        top = max(anc, key=lambda a: a["eve_samples"])
        share = top["eve_samples"] / eve_total
        others = [a for a in anc if a is not top and a["eve_samples"] >= 60 and a["ping_evening"] is not None]
        b20 = next((a for a in anc if a["key"] == "20" and a["eve_samples"] >= 60), None)
        alt = min(others + ([top] if top["key"] != "20" else []), key=lambda a: a["ping_evening"] or 1e9, default=None)
        alt = alt if (alt and alt["key"] != "20" and alt["eve_samples"] >= 60 and alt["ping_evening"] is not None) else None
        home_side = any(c["key"] in ("wifi", "home") for c in causes)
        why = None
        if b20 and alt and b20["ping_evening"] is not None and b20["ping_evening"] >= 1.5 * alt["ping_evening"]:
            # strongest evidence: same home, same hours, two anchor bands measured
            why = (f"Measured on the same evenings: anchor B20 gave {fmt(b20['ping_evening'])} median ping, "
                   f"anchor B{alt['key']} gave {fmt(alt['ping_evening'])}. The 800 MHz band is the bottleneck.")
        elif b20 and top is b20 and share >= 0.7 and not home_side and not alt:
            why = (f"{share:.0%} of the evening checks ran with your 4G anchor on band 20 (800 MHz, the narrow "
                   "low band most phones use indoors). There's no other anchor to compare with yet, so this is "
                   "likely but not proven — an evening on B3 would confirm it.")
        if why:
            causes.append({"key": "b20", "title": "Your anchor is the crowded B20 band", "why": why})
            actions += ["Aim the outdoor unit toward a site without B20 (Tower map shows 'no B20' sites) — watch for "
                        "ANCHOR B20 → B3 in Aiming mode.",
                        "Ask your operator to move your anchor (primary carrier) from B20 to B3/B1 on your eNB — "
                        "they can set this remotely."]

    lte_all = _med([h["lte_rsrq"] for h in hours if h["lte_rsrq"] is not None])
    if lte_all is not None and lte_all <= -15:
        res["note"] = (f"Your 4G anchor quality is poor at all hours (median RSRQ {lte_all:.0f} dB). In 5G NSA mode "
                       "that anchor controls the connection, so improving it (re-aim / band lock) is the best lever.")

    if not (slow or spiky):
        res["verdict"] = {"status": "ok", "title": "No evening slowdown in this period",
                          "summary": f"Evening ping ({fmt(lat_p)}) is close to your quiet hours ({fmt(lat_q)}).",
                          "causes": causes, "actions": actions}
    else:
        main = causes[0]["title"] if causes else "Evening slowdown"
        res["verdict"] = {"status": "problem", "title": main,
                          "summary": f"Between {peak[0]}:00 and {peak[1]}:00 your median ping is {fmt(lat_p)} "
                                     f"vs {fmt(lat_q)} at quiet hours"
                                     + (f", and the worst 5% reach {fmt(p95[0])}." if p95[0] else "."),
                          "causes": causes, "actions": list(dict.fromkeys(actions))}
    return res


def by_cell(checks, sig, peak) -> list[dict]:
    """Which cell was the box on, and how good was the connection on each one (evening vs other hours)?"""
    return by_key(checks, sig, peak, "cell")


def by_anchor(checks, sig, peak) -> list[dict]:
    """Same, grouped by the LTE anchor band (e.g. B20 vs B3)."""
    return by_key(checks, sig, peak, "anchor")


def by_key(checks, sig, peak, field) -> list[dict]:
    marks = [(s["ts"], s.get(field)) for s in sig if s.get(field)]
    if not marks:
        return []
    ts_list = [m[0] for m in marks]
    cells: dict[str, dict] = {}
    for c in checks:
        i = bisect.bisect_right(ts_list, c["ts"]) - 1
        if i < 0 or c["ts"] - ts_list[i] > 300:  # no cell reading within 5 min
            continue
        cell = marks[i][1]
        d = cells.setdefault(cell, {"cell": cell, "eve": [], "other": [], "n": 0, "down": 0, "first": c["ts"], "last": c["ts"]})
        d["n"] += 1
        d["down"] += c["status"] in DOWN
        d["last"] = c["ts"]
        (d["eve"] if peak[0] <= _hour(c["ts"]) < peak[1] else d["other"]).append(c["latency"])
    out = []
    for cell, d in cells.items():
        ss = [s for s in sig if s.get(field) == cell]
        out.append({"cell": cell, "key": cell, "eve_samples": len(d["eve"]), "pci": next((s.get("pci") for s in reversed(ss) if s.get("pci")), None),
                    "minutes": round(d["n"] * 15 / 60) if d["n"] else 0, "samples": d["n"],
                    "first": d["first"], "last": d["last"],
                    "ping_evening": _med(d["eve"]), "ping_other": _med(d["other"]),
                    "p95_evening": _pct(d["eve"], 95), "down_pct": 100 * d["down"] / d["n"] if d["n"] else None,
                    "lte_rsrq": _med([s.get("lte_rsrq") for s in ss]), "lte_sinr": _med([s.get("lte_sinr") for s in ss]),
                    "sinr": _med([s.get("sinr") for s in ss])})
    return sorted(out, key=lambda x: -x["samples"])
