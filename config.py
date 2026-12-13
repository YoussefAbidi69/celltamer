from __future__ import annotations

import copy
import json
import os

BASE = os.path.dirname(os.path.abspath(__file__))


def env(name: str, default=None):
    """CELLTAMER_<name>, or the old NETPULSE_<name> (the project was called NetPulse before)."""
    return os.environ.get("CELLTAMER_" + name) or os.environ.get("NETPULSE_" + name) or default


DATA = env("DATA", BASE)
os.makedirs(DATA, exist_ok=True)
PATH = os.path.join(DATA, "config.json")


def db_path() -> str:
    """celltamer.db in the data folder; a netpulse.db from before the rename is renamed in place (history kept)."""
    new, old = os.path.join(DATA, "celltamer.db"), os.path.join(DATA, "netpulse.db")
    if not os.path.exists(new) and os.path.exists(old):
        for ext in ("", "-wal", "-shm"):
            if os.path.exists(old + ext):
                os.replace(old + ext, new + ext)
    return new

DEFAULTS = {
    "host": "127.0.0.1",
    "port": 8765,
    "open_browser": True,
    # "passive" = observe only: measure and read the router, never change anything on it.
    # "active"  = also act: auto-recovery, slow-line fixes, anchor guard, reconnect/restart buttons.
    "mode": "passive",
    "allow_lan_reconnect": False,   # let phones on the Wi-Fi press "Reconnect data" (Aiming mode)
    "interval": 5,
    "targets": ["1.1.1.1", "8.8.8.8"],
    "thresholds": {"slow_ms": 150, "bad_ms": 400},
    "router": {"driver": "tozed", "ip": "auto", "username": "admin", "password": ""},
    "recovery": {
        "enabled": True,
        "fail_checks": 4,
        "cooldown_s": 90,
        "data_off_s": 5,
        "reboot_after_reconnects": 2,
        "max_reboots_per_hour": 2,
    },
    "speedtest": {"enabled": True, "every_min": 180, "seconds": 8},
    "alerts": {
        "ntfy_server": "https://ntfy.sh",
        "ntfy_topic": "",
        "on_outage": True,
        "min_outage_s": 20,
        "on_slow": True,
        "slow_minutes": 3,
    },
    "slow_recovery": {
        "enabled": True,          # fix "alive but very slow" (huge ping / loss) with a reconnect
        "ping_ms": 500,           # median internet ping over the window ...
        "loss_pct": 10,           # ... or packet loss above this
        "minutes": 3,             # for this long, while the router itself answers fast
        "cooldown_min": 10,
        "max_per_hour": 3,
        "max_per_day": 12,
        "escalate_restart": True, # if a reconnect didn't help and it's slow again within 30 min → restart router
    },
    "anchor_guard": {
        "enabled": True,          # try to keep the 4G anchor off the crowded band
        "avoid_band": "20",
        "pre_evening": "18:30",   # once a day: start the evening on a better anchor
        "evening": [19, 23],      # evening window for the fallback guard
        "after_recovery": True,   # an auto-recovery reconnect may land on B20 again
        "evening_guard": True,    # anchor fell back to B20 for 5+ min during the evening
        "max_tries": 4,           # reconnects per attempt (~30 s internet cut each)
        "max_per_hour": 2,
        "max_per_day": 6,
    },
    "towers": {"opencellid_token": "", "home_lat": None, "home_lon": None, "radius_km": 5, "mcc": "", "mnc": ""},
    "retention_days": 30,
}


def merge(a: dict, b: dict) -> dict:
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict):
            merge(a[k], v)
        else:
            a[k] = v
    return a


def load() -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    if os.path.exists(PATH):
        with open(PATH, encoding="utf-8") as f:
            merge(cfg, json.load(f))
    # environment overrides (used by Docker)
    if env("HOST"):
        cfg["host"] = env("HOST")
    if env("PORT"):
        cfg["port"] = int(env("PORT"))
    if env("DATA"):
        cfg["open_browser"] = False
    return cfg


def save(cfg: dict) -> None:
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, PATH)


def device_name() -> str:
    import platform
    import socket
    name = env("DEVICE") or socket.gethostname() or platform.node() or "celltamer"
    return "".join(ch for ch in name if ch.isalnum() or ch in "-_")[:32] or "celltamer"


def public(cfg: dict) -> dict:
    c = copy.deepcopy(cfg)
    c["router"]["has_password"] = bool(c["router"].get("password"))
    c["router"]["password"] = ""
    c["towers"]["has_token"] = bool(c["towers"].get("opencellid_token"))
    c["towers"]["opencellid_token"] = ""
    return c
