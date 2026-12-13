"""Turn a recorded aiming session into a timeline: segments of (cell, anchor band) with their scores."""
from __future__ import annotations

import statistics


def _med(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def _avg(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def sessions(db) -> list[dict]:
    rows = db.q("SELECT s.*, (SELECT count(*) FROM aim_samples a WHERE a.session_id=s.id AND a.ok=1) AS samples "
                "FROM aim_sessions s ORDER BY s.start DESC LIMIT 30")
    return rows


def report(db, sid: int) -> dict | None:
    sess = db.one("SELECT * FROM aim_sessions WHERE id=?", (sid,))
    if not sess:
        return None
    end = sess["end"] or sess["planned_end"]
    samples = db.q("SELECT * FROM aim_samples WHERE session_id=? ORDER BY ts", (sid,))
    marks = db.q("SELECT * FROM aim_marks WHERE ts BETWEEN ? AND ? ORDER BY ts", (sess["start"] - 20, end + 5))
    events = db.q("SELECT * FROM events WHERE ts BETWEEN ? AND ? AND (level IN ('action','warning','error')) "
                  "ORDER BY ts", (sess["start"], end + 5))

    # segments: consecutive OK samples on the same (cell, anchor); a gap > 20 s also splits
    segs, cur = [], None
    for s in samples:
        if not s["ok"]:
            if cur:
                cur["gap_after"] = True
            continue
        key = (s["cell"], s["anchor"])
        if not cur or cur["key"] != key or s["ts"] - cur["last"] > 20 or cur.get("gap_after"):
            cur = {"key": key, "start": s["ts"], "last": s["ts"], "rows": []}
            segs.append(cur)
        cur["last"] = s["ts"]
        cur["rows"].append(s)
    out = []
    for g in segs:
        r = g["rows"]
        out.append({"cell": g["key"][0], "anchor": g["key"][1], "start": g["start"], "end": g["last"],
                    "seconds": round(g["last"] - g["start"]) + 2, "n": len(r),
                    "score": _avg([x["score"] for x in r]), "lte_rsrq": _med([x["lte_rsrq"] for x in r]),
                    "lte_sinr": _med([x["lte_sinr"] for x in r]), "sinr": _med([x["sinr"] for x in r]),
                    "lte_rsrp": _med([x["lte_rsrp"] for x in r]), "ping": _med([x["ping"] for x in r]),
                    "marks": []})
    # each mark belongs to exactly one segment: the one it was pressed in (or the last one before it)
    for m in marks:
        owner = None
        for o in out:
            if o["start"] - 1 <= m["ts"]:
                owner = o
            if o["start"] - 1 <= m["ts"] <= o["end"] + 2.5:
                owner = o
                break
        if owner:
            owner["marks"].append(m["name"])
    solid = [o for o in out if o["n"] >= 5 and o["score"] is not None]
    best = max(solid, key=lambda o: o["score"]) if solid else None
    off_b20 = [o for o in solid if o["anchor"] and o["anchor"] != "20"]
    best_off = max(off_b20, key=lambda o: o["score"]) if off_b20 else None
    gaps = sum(1 for s in samples if not s["ok"])
    return {"session": {**sess, "end": end}, "samples": [
                {k: s[k] for k in ("ts", "ok", "score", "cell", "anchor", "lte_rsrq", "lte_sinr", "sinr")} for s in samples],
            "segments": out, "best": best, "best_off_b20": best_off, "marks": marks, "events": events,
            "gaps": gaps, "cells": sorted({o["cell"] for o in out if o["cell"]}),
            "anchors": sorted({o["anchor"] for o in out if o["anchor"]})}
