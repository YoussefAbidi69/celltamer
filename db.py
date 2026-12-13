from __future__ import annotations

import sqlite3
import threading

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS checks(
  ts REAL, status TEXT, gw REAL, latency REAL, dns REAL, http REAL,
  lost INTEGER, sent INTEGER, targets TEXT, speedtest INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_checks_ts ON checks(ts);
CREATE TABLE IF NOT EXISTS events(ts REAL, level TEXT, msg TEXT);
CREATE INDEX IF NOT EXISTS ix_events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS outages(
  id INTEGER PRIMARY KEY, start REAL, end REAL, cause TEXT, fixed_by TEXT);
CREATE TABLE IF NOT EXISTS speedtests(
  ts REAL, down REAL, up REAL, idle REAL, loaded_down REAL, loaded_up REAL,
  grade TEXT, mb_used REAL, error TEXT);
CREATE TABLE IF NOT EXISTS signal(
  ts REAL, net TEXT, band TEXT, rsrp REAL, rsrq REAL, sinr REAL, rssi REAL);
CREATE INDEX IF NOT EXISTS ix_signal_ts ON signal(ts);
CREATE TABLE IF NOT EXISTS manual_sites(
  enb INTEGER PRIMARY KEY, name TEXT, lat REAL, lon REAL, bands TEXT, note TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS aim_sessions(
  id INTEGER PRIMARY KEY, start REAL, end REAL, planned_end REAL, note TEXT);
CREATE TABLE IF NOT EXISTS aim_samples(
  session_id INTEGER, ts REAL, ok INTEGER, score REAL, cell TEXT, pci TEXT, anchor TEXT, net TEXT,
  lte_rsrp REAL, lte_rsrq REAL, lte_sinr REAL, sinr REAL, ping REAL);
CREATE INDEX IF NOT EXISTS ix_aim_samples ON aim_samples(session_id, ts);
CREATE TABLE IF NOT EXISTS slow_fixes(
  ts REAL, action TEXT, before_ping REAL, before_loss REAL, after_ping REAL, after_loss REAL,
  anchor_before TEXT, anchor_after TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS aim_jobs(
  id INTEGER PRIMARY KEY, ts REAL, kind TEXT, verdict TEXT, result_json TEXT);
CREATE TABLE IF NOT EXISTS aim_marks(
  id INTEGER PRIMARY KEY, ts REAL, name TEXT, n INTEGER, score REAL, cell TEXT, pci TEXT, net TEXT,
  lte_rsrp REAL, lte_rsrq REAL, lte_sinr REAL, rsrp REAL, sinr REAL);
"""


class DB:
    def __init__(self, path: str):
        self.c = sqlite3.connect(path, check_same_thread=False)
        self.c.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.c.executescript(SCHEMA)
            have = {r[1] for r in self.c.execute("PRAGMA table_info(signal)")}
            if "anchor" not in {r[1] for r in self.c.execute("PRAGMA table_info(aim_marks)")}:
                self.c.execute("ALTER TABLE aim_marks ADD COLUMN anchor TEXT")
            for col, typ in (("lte_rsrp", "REAL"), ("lte_rsrq", "REAL"), ("lte_sinr", "REAL"), ("dl_rate", "REAL"),
                             ("ul_rate", "REAL"), ("cell", "TEXT"), ("pci", "TEXT"), ("anchor", "TEXT")):
                if col not in have:
                    self.c.execute(f"ALTER TABLE signal ADD COLUMN {col} {typ}")
            self.c.commit()

    def x(self, sql: str, args=()) -> int:
        with self.lock:
            cur = self.c.execute(sql, args)
            self.c.commit()
            return cur.lastrowid

    def q(self, sql: str, args=()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.c.execute(sql, args).fetchall()]

    def one(self, sql: str, args=()):
        rows = self.q(sql, args)
        return rows[0] if rows else None
