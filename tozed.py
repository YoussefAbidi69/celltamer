"""Driver for TOZED / ZLT routers (Ooredoo Tunisia X16 + W51, Orange Tunisie MAXBOX 5G / ZLT W304VA PRO, and related ZLT models).

Protocol, taken from the router's own web UI (js/main.js, js/login.js):
  * every call is a JSON POST to  https://<ip>/cgi-bin/http.cgi   (self-signed certificate)
  * if GET /securityFlag answers 200, JSON *keys* are obfuscated with a small XOR (both directions)
  * login: cmd 232 -> token ; cmd 100 with passwd = sha256(token + password) -> sessionId
  * cmd 113 GET_SYS_STATUS  (network type, data switch, signal level)
  * cmd 133 ROUTER_INFO     (RSRP / SINR / RSRQ / RSSI, *_5G variants)
  * cmd 218 NETWORKSET_MODE (read dialMode / flightMode)
  * cmd 222 AUTO_DIAL       (mobile data on/off: dialMode "1"/"0" — the dashboard's Connect button)
  * cmd 226 FLIGHT_MODE_INFO (flight mode on/off — forces a full network re-attach)
  * cmd 6   SYS_REBOOT

Run `python tozed.py probe` to test the connection without changing anything.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import threading
import time

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

CMD = {"SYS_REBOOT": 6, "INIT_PAGE": 80, "LOGIN": 100, "GET_SYS_STATUS": 113, "ROUTER_INFO": 133,
       "NETWORKSET_MODE": 218, "AUTO_DIAL": 222, "FLIGHT_MODE_INFO": 226, "GET_NEXT_LOGIN_TIME": 232}
NORMAL_REBOOT = 1
LOGIN_BACKOFF_S = 900  # after a refused password, wait 15 min — the router locks the account after a few failures


def xor_key(k: str) -> str:
    return "".join(chr(ord(c) ^ (15 + (i // 2) % 2)) for i, c in enumerate(k))


def _num(v):
    if v in (None, "", "-", "NULL"):
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", str(v))
    return float(m.group()) if m else None


# LTE EARFCN (downlink) ranges -> band (3GPP 36.101), for firmwares that don't report the band directly
EARFCN_BANDS = [(0, 599, "1"), (1200, 1949, "3"), (2750, 3449, "7"), (3450, 3799, "8"), (6150, 6449, "20"),
                (9210, 9659, "28"), (37750, 38249, "38"), (38650, 39649, "40"), (39650, 41589, "41")]


def earfcn_band(e) -> str | None:
    try:
        e = int(float(e))
    except (TypeError, ValueError):
        return None
    return next((b for lo, hi, b in EARFCN_BANDS if lo <= e <= hi), None)


def _parts(v) -> list[str]:
    return [x.strip() for x in re.split(r"[+,/ ]+", str(v or "")) if x.strip() and x.strip() not in ("-", "NULL")]


def _pick(d: dict, *names):
    low = {k.lower(): v for k, v in d.items()}
    for n in names:
        v = low.get(n.lower())
        if v not in (None, "", "-", "NULL"):
            return v
    return None


class TozedClient:
    def __init__(self, ip: str, username: str, password: str, timeout: float = 8):
        self.ip, self.username, self.password, self.timeout = ip, username or "admin", password or "", timeout
        self.s = requests.Session()
        self.s.verify = False
        self.s.trust_env = False  # never send LAN traffic through a proxy
        self.base: str | None = None
        self.xor = False
        self.session_id = ""
        self.language = "EN"
        self.login_blocked_until = 0.0
        self.login_error: str | None = None
        self._login_pw = None

    # ---------- transport ----------
    def _connect(self):
        if self.base:
            return
        last = None
        for scheme in ("https", "http"):
            base = f"{scheme}://{self.ip}"
            try:
                r = self.s.get(base + "/securityFlag", timeout=self.timeout, allow_redirects=False)
            except requests.RequestException as e:
                last = e
                continue
            if r.status_code in (301, 302, 307, 308) and scheme == "http":
                continue
            self.base, self.xor = base, (r.status_code == 200)
            try:
                init = self.call({"cmd": CMD["INIT_PAGE"]}, auth=False)
                self.language = (init.get("language") or "EN").upper()
            except Exception:
                pass
            return
        raise RuntimeError(f"No router admin page at {self.ip}") from last

    def call(self, payload: dict, auth: bool = True, retry: bool = True) -> dict:
        self._connect()
        body = dict(payload)
        body.setdefault("method", "GET")
        body.setdefault("language", self.language)
        if "sessionId" not in body:
            body["sessionId"] = self.session_id if auth else ""
        if self.xor:
            body = {xor_key(k): v for k, v in body.items()}
        hdrs = {"Content-Type": "application/json", "Referer": self.base + "/index.html", "Connection": "close"}
        for attempt in (1, 2):
            try:
                r = self.s.post(self.base + "/cgi-bin/http.cgi", data=json.dumps(body), timeout=self.timeout,
                                headers=hdrs)
                break
            except requests.ConnectionError:
                if attempt == 2 or not retry:
                    raise
                time.sleep(0.5)
        r.raise_for_status()
        try:
            data = r.json()
        except ValueError:
            raise RuntimeError(f"{self.ip} answered, but not like a TOZED/ZLT router — wrong router model/driver?")
        if self.xor and isinstance(data, dict) and "cmd" not in data:
            data = {xor_key(k): v for k, v in data.items()}
        return data

    # ---------- auth ----------
    def login(self):
        if self._login_pw != self.password:  # new password -> allow an immediate try
            self.login_blocked_until, self._login_pw = 0.0, self.password
        if time.time() < self.login_blocked_until:
            raise RuntimeError(self.login_error or "Login paused")
        if not self.password:
            raise RuntimeError("Router password not set — enter it in Settings → Router")
        tok = self.call({"cmd": CMD["GET_NEXT_LOGIN_TIME"], "method": "GET", "sessionId": ""}, auth=False)
        token = tok.get("token", "")
        sid = hashlib.md5(str(random.random()).encode()).hexdigest() + hashlib.md5(str(random.random()).encode()).hexdigest()
        r = self.call({"cmd": CMD["LOGIN"], "method": "POST", "sessionId": sid, "username": self.username,
                       "passwd": hashlib.sha256((token + self.password).encode()).hexdigest(),
                       "isAutoUpgrade": "0"}, auth=False)
        if r.get("login_fail2") == "fail":
            self.login_error = f"Router locked logins for {r.get('login_time', '?')} s after failed attempts"
            self.login_blocked_until = time.time() + max(LOGIN_BACKOFF_S, int(_num(r.get("login_time")) or 0))
            raise RuntimeError(self.login_error)
        if r.get("login_fail") == "fail" or not r.get("sessionId"):
            self.login_error = (f"Login refused — check the router password in Settings "
                                f"(attempts left: {r.get('login_times', '?')}). Paused 15 min to avoid a lockout.")
            self.login_blocked_until = time.time() + LOGIN_BACKOFF_S
            raise RuntimeError(self.login_error)
        self.session_id, self.login_error = r["sessionId"], None

    def acall(self, payload: dict) -> dict:
        """Authenticated call; logs in when needed and retries once on an expired session."""
        if not self.session_id:
            self.login()
        r = self.call(payload)
        if r.get("message") in ("NO_AUTH", "LOGIN_TIMEOUT"):
            self.session_id = ""
            self.login()
            r = self.call(payload)
        if r.get("message") in ("NO_AUTH", "LOGIN_TIMEOUT"):
            raise RuntimeError("Router rejected the session after login")
        return r

    # ---------- features ----------
    def status(self) -> dict:
        return self.acall({"cmd": CMD["GET_SYS_STATUS"], "method": "GET"})

    def router_info(self) -> dict:
        return self.acall({"cmd": CMD["ROUTER_INFO"], "method": "GET"})

    def netmode(self) -> dict:
        return self.acall({"cmd": CMD["NETWORKSET_MODE"], "method": "GET"})

    def _set_and_verify(self, cmd: str, field: str, value: str, label: str):
        try:
            r = self.acall({"cmd": CMD[cmd], "method": "POST", field: value})
            if r.get("success") is False or str(r.get("message", "0")) not in ("0", "", "None"):
                raise RuntimeError(f"Router refused {label}: {r.get('message')}")
        except requests.ConnectionError:
            pass  # some firmwares apply the change and drop the connection — verify below
        for _ in range(10):
            time.sleep(1.5)
            try:
                if str(self.netmode().get(field)) == value:
                    return
            except Exception:
                pass
        raise RuntimeError(f"{label} didn't change to {value}")

    def set_data(self, on: bool) -> None:
        self._set_and_verify("AUTO_DIAL", "dialMode", "1" if on else "0", "mobile data")

    def set_flight(self, on: bool) -> None:
        self._set_and_verify("FLIGHT_MODE_INFO", "flightMode", "1" if on else "0", "flight mode")

    def reboot(self) -> None:
        self.acall({"cmd": CMD["SYS_REBOOT"], "method": "POST", "rebootType": NORMAL_REBOOT})


def _carriers(ri: dict) -> dict:
    """Anchor (primary) LTE band and the aggregated carriers, e.g. currentband '20+3+1', FREQ '6400+1800+101'."""
    lte = _parts(_pick(ri, "currentband", "BAND", "band"))
    freqs = _parts(_pick(ri, "FREQ"))
    if not lte and freqs:
        lte = [b for b in (earfcn_band(f) for f in freqs) if b]
    lte = [re.sub(r"\D", "", b) for b in lte if re.sub(r"\D", "", b)]
    nr = [re.sub(r"\D", "", b) for b in _parts(_pick(ri, "currentband_5g", "BAND_5G")) if re.sub(r"\D", "", b)]
    bw = _parts(_pick(ri, "bandwidth"))
    return {"anchor_band": lte[0] if lte else None, "lte_bands": lte, "nr_bands": nr,
            "earfcn": freqs[0] if freqs else None, "anchor_bw": _num(bw[0]) if bw else None}


class TozedRouter:
    """Celltamer driver interface (same methods as router.HuaweiRouter)."""
    driver = "tozed"
    can_control = True

    def __init__(self, ip: str, username: str, password: str):
        self.ip = ip
        self.c = TozedClient(ip, username, password)
        self.raw: dict = {}
        self.lock = threading.RLock()

    def info(self) -> dict:
        with self.lock:
            return self._info()

    def _info(self) -> dict:
        st = self.c.status()
        try:
            ri = self.c.router_info()
        except Exception:
            ri = {}
        self.raw = {"status": st, "router_info": ri}
        net = str(_pick(st, "network_type_str") or "") or None
        out = {
            "name": " ".join(x for x in (_pick(ri, "board_type", "device_name", "model"),
                                         _pick(ri, "idu_dev_type")) if x) or "TOZED ZLT",
            "firmware": _pick(ri, "fake_version", "real_fwversion", "fwversion"),
            "net": net,
            "operator": _pick(st, "network_operator") or _pick(ri, "network_operator", "operator"),
            "connected": str(_pick(st, "data_switch")) != "0",
            "band": "/".join(str(x) for x in (_pick(ri, "currentband", "BAND", "band"),
                                              _pick(ri, "currentband_5g", "BAND_5G")) if x) or None,
            **_carriers(ri),
            # WAN throughput as reported by the router (bytes/s) — shows when the home is busy
            "dl_rate": _num(_pick(ri, "netWanRxRate")),
            "ul_rate": _num(_pick(ri, "netWanTxRate")),
            "cell": _pick(ri, "CELL_ID", "cell_id"),
            "pci": "/".join(str(x) for x in (_pick(ri, "PCI"), _pick(ri, "PCI_5G")) if x) or None,
            "uptime": _num(_pick(ri, "uptime")),
        }
        imsi = str(_pick(ri, "IMSI") or "")
        if len(imsi) >= 5 and imsi.isdigit():  # only the network code (first 5 digits) is kept
            out["mcc"], out["mnc"] = imsi[:3], imsi[3:5]
        glat, glon = _num(_pick(ri, "latitude")), _num(_pick(ri, "longitude"))
        if glat and glon and abs(glat) > 0.01 and abs(glon) > 0.01:
            out["gps_lat"], out["gps_lon"] = glat, glon
        lte = {k: _num(_pick(ri, k)) for k in ("RSRP", "RSRQ", "SINR", "RSSI")}
        nr = {k: _num(_pick(ri, k + "_5G")) for k in ("RSRP", "RSRQ", "SINR", "RSSI")}
        # 5G NSA: data mostly rides the 5G carrier -> show it as the main signal, keep the LTE anchor too
        main = nr if nr["RSRP"] is not None else lte
        out.update(rsrp=main["RSRP"], rsrq=main["RSRQ"], sinr=main["SINR"], rssi=main["RSSI"])
        if main is nr and lte["RSRP"] is not None:
            out.update(lte_rsrp=lte["RSRP"], lte_rsrq=lte["RSRQ"], lte_sinr=lte["SINR"])
        return out

    def reconnect(self, off_s: int) -> None:
        with self.lock:
            self._reconnect(off_s)

    def _reconnect(self, off_s: int) -> None:
        """Mobile data off/on (like the router's Disconnect/Connect button). If that fails,
        cycle flight mode, which makes the modem re-attach to the network from scratch."""
        try:
            self.c.set_data(False)
            time.sleep(max(3, off_s))
            self.c.set_data(True)
        except Exception as first:
            try:
                self.c.set_data(True)  # never leave data off
            except Exception:
                pass
            try:
                self.c.set_flight(True)
                time.sleep(max(3, off_s))
                self.c.set_flight(False)
            except Exception as e:
                try:
                    self.c.set_flight(False)
                except Exception:
                    pass
                raise RuntimeError(f"Reconnect failed (data switch: {first}; flight mode: {e})")

    def reboot(self) -> None:
        with self.lock:
            self.c.reboot()


def _probe():
    """Read-only connection test: `python tozed.py probe [ip]`."""
    import sys

    import config as C
    cfg = C.load()
    args = [a for a in sys.argv[2:] if not a.startswith("--")]
    ip = args[0] if args else (cfg["router"]["ip"] if cfg["router"]["ip"] != "auto" else "192.168.0.1")
    r = TozedRouter(ip, cfg["router"]["username"], cfg["router"]["password"])
    print(f"→ Connecting to {ip} …")
    r.c._connect()
    print(f"  ✓ web API at {r.c.base} (key obfuscation: {'on' if r.c.xor else 'off'}, language {r.c.language})")
    r.c.login()
    print("  ✓ logged in")
    info = r.info()
    print("  ✓ status:", json.dumps({k: v for k, v in info.items() if v is not None}, ensure_ascii=False))
    nm = r.c.netmode()
    onoff = {"0": "off", "1": "on"}
    print(f"  {'✓' if 'dialMode' in nm else '✗'} mobile data: {onoff.get(str(nm.get('dialMode')), 'unknown')}"
          f" · flight mode: {onoff.get(str(nm.get('flightMode')), 'unknown')}")
    print("\nRaw field names (include these in a bug report if something is missing):")
    print("  sys_status :", sorted(r.raw["status"].keys()))
    print("  router_info:", sorted(r.raw["router_info"].keys()))
    if len(sys.argv) > 2 and sys.argv[-1] == "--test-reconnect":
        print("\n→ Turning mobile data OFF for 5 s, then ON (internet drops briefly)…")
        r.reconnect(5)
        print("  ✓ reconnect works — data is", onoff.get(str(r.c.netmode().get("dialMode")), "?"))


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "probe":
        _probe()
    else:
        print(__doc__)
