"""Nearby cell towers from OpenCelliD (crowd-sourced, CC BY-SA), grouped into sites and ranked.

* Positions in OpenCelliD are estimates from phones that measured each cell — often 100–500 m off.
* LTE cell id (ECI) = eNodeB id * 256 + sector, so all cells with the same eNB id are one site (tower).
* "Best" comes in two levels: PROVEN (your own evening measurements on that site) and TRY NEXT
  (not measured yet; ranked by distance, data reliability and how different the direction is).
"""
from __future__ import annotations

import csv
import gzip
import io
import math
import os
import time

import requests

URLS = ("https://opencellid.org/ocid/downloads?token={t}&type=mcc&file={mcc}.csv.gz",
        "https://opencellid.org/downloads.php?token={t}&type=mcc&file={mcc}.csv.gz")


def _path(data_dir, mcc):
    return os.path.join(data_dir, f"opencellid_{mcc}.csv.gz")


def download(data_dir: str, token: str, mcc: str) -> dict:
    """Fetch the country file once; OpenCelliD limits downloads per day, so we cache it."""
    if not token:
        raise RuntimeError("Add your free OpenCelliD token in Settings → Tower map first")
    last = None
    for u in URLS:
        try:
            r = requests.get(u.format(t=token, mcc=mcc), timeout=120)
        except requests.RequestException as e:
            last = str(e)
            continue
        if r.status_code == 200 and r.content[:2] == b"\x1f\x8b":
            with open(_path(data_dir, mcc), "wb") as f:
                f.write(r.content)
            return {"ok": True, "bytes": len(r.content)}
        last = r.text[:200].strip() or f"HTTP {r.status_code}"
    msg = last or "download failed"
    if "RATE" in msg.upper() or "LIMIT" in msg.upper():
        msg = "OpenCelliD daily download limit reached — try again tomorrow"
    elif "TOKEN" in msg.upper() or "KEY" in msg.upper():
        msg = "OpenCelliD rejected the token — check it in Settings"
    raise RuntimeError(msg)


def status(data_dir, mcc):
    p = _path(data_dir, mcc)
    return {"downloaded": os.path.exists(p), "updated": os.path.getmtime(p) if os.path.exists(p) else None}


def haversine_km(a_lat, a_lon, b_lat, b_lon):
    r = 6371.0
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp, dl = p2 - p1, math.radians(b_lon - a_lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def bearing(a_lat, a_lon, b_lat, b_lon):
    p1, p2, dl = math.radians(a_lat), math.radians(b_lat), math.radians(b_lon - a_lon)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def compass(deg):
    return ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][int((deg + 22.5) // 45) % 8]


def _angle_diff(a, b):
    d = abs(a - b) % 360
    return 360 - d if d > 180 else d


def load_sites(data_dir, mcc, mnc, lat, lon, radius_km) -> list[dict]:
    p = _path(data_dir, mcc)
    if not os.path.exists(p):
        return []
    # rough bounding box first (fast), exact distance after
    dlat = radius_km / 111.0
    dlon = radius_km / (111.0 * max(0.2, math.cos(math.radians(lat))))
    sites: dict[int, dict] = {}
    with gzip.open(p, "rt", newline="") as f:
        for row in csv.reader(f):
            if not row or row[0] == "radio" or row[0] != "LTE":
                continue
            try:
                net, area, cell = int(row[2]), row[3], int(row[4])
                clon, clat = float(row[6]), float(row[7])
                samples = int(row[9] or 0)
            except (ValueError, IndexError):
                continue
            if str(net) != str(int(mnc)) or abs(clat - lat) > dlat or abs(clon - lon) > dlon:
                continue
            enb = cell // 256
            s = sites.setdefault(enb, {"enb": enb, "tac": area, "cells": [], "w": 0, "lat": 0.0, "lon": 0.0,
                                       "range": 0, "updated": 0})
            w = max(1, samples)
            s["lat"] += clat * w
            s["lon"] += clon * w
            s["w"] += w
            s["range"] = max(s["range"], int(float(row[8] or 0)))
            s["updated"] = max(s["updated"], int(float(row[12] or 0)))
            s["cells"].append({"eci": cell, "sector": cell % 256, "hex": f"{cell:X}", "samples": samples})
    out = []
    for s in sites.values():
        s["lat"] /= s["w"]
        s["lon"] /= s["w"]
        s["samples"] = s.pop("w")
        s["dist_km"] = haversine_km(lat, lon, s["lat"], s["lon"])
        if s["dist_km"] <= radius_km:
            s["bearing"] = bearing(lat, lon, s["lat"], s["lon"])
            s["dir"] = compass(s["bearing"])
            s["cells"].sort(key=lambda c: c["sector"])
            out.append(s)
    return sorted(out, key=lambda s: s["dist_km"])


def merge_manual(sites: list[dict], manual: list[dict], lat: float, lon: float) -> list[dict]:
    """Towers you placed yourself (e.g. from CellMapper) override/extend the OpenCelliD sites."""
    by = {s["enb"]: s for s in sites}
    for m in manual:
        s = by.get(m["enb"])
        if not s:
            s = {"enb": m["enb"], "tac": None, "cells": [], "samples": 0, "range": 0, "updated": 0}
            sites.append(s)
            by[m["enb"]] = s
        bands = [b.strip().lstrip("Bb") for b in str(m.get("bands") or "").replace("+", ",").split(",") if b.strip()]
        s.update(lat=m["lat"], lon=m["lon"], manual=True, name=m.get("name") or "", bands=bands)
        s["dist_km"] = haversine_km(lat, lon, s["lat"], s["lon"])
        s["bearing"] = bearing(lat, lon, s["lat"], s["lon"])
        s["dir"] = compass(s["bearing"])
    return sorted(sites, key=lambda s: s["dist_km"])


def rank(sites: list[dict], current_hex: str | None, by_cell: list[dict]) -> dict:
    """Mark the current site, attach your own measurements, and pick proven-best / try-next."""
    cur_enb = int(current_hex, 16) // 256 if current_hex else None
    meas: dict[int, dict] = {}
    for c in by_cell:  # from analysis.by_cell (your own logged cells)
        try:
            enb = int(c["cell"], 16) // 256
        except (ValueError, TypeError):
            continue
        m = meas.setdefault(enb, {"minutes": 0, "eve": [], "rsrq": [], "cells": []})
        m["minutes"] += c["minutes"] or 0
        m["cells"].append(c["cell"])
        if c.get("ping_evening") is not None:
            m["eve"].append(c["ping_evening"])
        if c.get("lte_rsrq") is not None:
            m["rsrq"].append(c["lte_rsrq"])
    cur = next((s for s in sites if s["enb"] == cur_enb), None)
    for s in sites:
        s["current"] = s["enb"] == cur_enb
        m = meas.get(s["enb"])
        s["measured"] = ({"minutes": m["minutes"], "ping_evening": min(m["eve"]) if m["eve"] else None,
                          "lte_rsrq": max(m["rsrq"]) if m["rsrq"] else None, "cells": m["cells"]} if m else None)
        # try-next score: close, well-measured in OpenCelliD, and in a different direction than today's tower
        turn = _angle_diff(s["bearing"], cur["bearing"]) if cur else 90
        s["turn_deg"] = round(turn) if cur else None
        trusted = 1 if s.get("manual") else min(1, math.log10(1 + s["samples"]) / 2.5)
        multi = len(s["cells"]) >= 2 or len(s.get("bands") or []) >= 2
        no_b20 = bool(s.get("bands")) and "20" not in s["bands"]
        s["no_b20"] = no_b20
        s["try_score"] = min(100, round(100 * (
            0.45 * max(0, 1 - s["dist_km"] / 4)                       # nearer = stronger signal
            + 0.25 * trusted                                          # position is trustworthy
            + 0.20 * min(1, turn / 60)                                # really a different direction
            + 0.10 * (1 if multi else 0.5)                            # multi-sector / multi-band site
            + 0.15 * no_b20)))                                        # can't anchor you on crowded B20
    proven = [s for s in sites if s["measured"] and s["measured"]["ping_evening"] is not None
              and s["measured"]["minutes"] >= 30]
    proven.sort(key=lambda s: s["measured"]["ping_evening"])
    note = None
    cur_m = cur["measured"]["ping_evening"] if (cur and cur.get("measured")) else None
    if proven and cur_m is not None and not proven[0]["current"] and proven[0]["measured"]["ping_evening"] > 0.85 * cur_m:
        note = (f"Site {proven[0]['enb']} measured {proven[0]['measured']['ping_evening']:.0f} ms in the evening vs "
                f"{cur_m:.0f} ms on your current tower: too close to call a winner.")
        proven = []
    candidates = [s for s in sites if not s["current"] and not s["measured"] and s["dist_km"] <= 4
                  and (s["samples"] >= 3 or s.get("manual"))]
    candidates.sort(key=lambda s: -s["try_score"])
    return {"current_enb": cur_enb, "current_site": cur,
            "proven_best": proven[0]["enb"] if proven else None, "proven_note": note,
            "try_next": [s["enb"] for s in candidates[:3]]}
