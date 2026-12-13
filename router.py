"""Router drivers. Huawei HiLink covers most 4G & 5G home boxes made by Huawei
(B310, B311, B315, B525, B535, B593, B618, B628, 5G CPE Pro H112/H122/H138...)."""
from __future__ import annotations

import re
import time

NET_TYPES = {
    "0": "No service", "1": "2G", "2": "2G", "3": "2G", "4": "3G", "5": "3G", "6": "3G",
    "7": "3G", "9": "3G+", "19": "4G", "101": "4G", "1011": "4G+", "111": "5G", "112": "5G",
    "113": "5G", "114": "5G",
}


def _num(v):
    if v is None:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", str(v))
    return float(m.group()) if m else None


def _friendly(e: Exception, ip: str) -> str:
    name, msg = e.__class__.__name__, str(e)
    if "syntax error" in msg or "Expat" in name or "not well-formed" in msg:
        return f"{ip} answered, but not like a Huawei HiLink box — wrong router model/driver?"
    if "Password" in name or "Username" in name or "password" in msg.lower():
        return "Login refused — check the router username/password in Settings"
    if "Login" in name:
        return "Router needs a login — set username/password in Settings"
    if "ConnectionError" in name or "Timeout" in name or "Connect" in name:
        return f"No router admin page at {ip} — check the router IP"
    return f"{name}: {msg}" if msg else name


class NoRouter:
    driver = "none"
    can_control = False

    def __init__(self, ip: str | None):
        self.ip = ip

    def info(self) -> dict:
        return {}

    def reconnect(self, off_s: int) -> None:
        raise RuntimeError("No router driver configured")

    def reboot(self) -> None:
        raise RuntimeError("No router driver configured")


class HuaweiRouter(NoRouter):
    driver = "huawei"
    can_control = True

    def __init__(self, ip: str, username: str, password: str):
        super().__init__(ip)
        self.username = username or None
        self.password = password or None
        self._device: dict | None = None

    def _run(self, fn):
        from huawei_lte_api.Client import Client
        from huawei_lte_api.Connection import Connection

        try:
            with Connection(f"http://{self.ip}/", username=self.username, password=self.password,
                            timeout=8) as conn:
                return fn(Client(conn))
        except Exception as e:
            raise RuntimeError(_friendly(e, self.ip)) from e

    def info(self) -> dict:
        def get(c):
            out: dict = {}

            def safe(f):
                try:
                    return f() or {}
                except Exception:
                    return {}

            if self._device is None:
                d = safe(c.device.information)
                if d:
                    self._device = {"name": d.get("DeviceName"), "firmware": d.get("SoftwareVersion")}
            out.update(self._device or {})
            st = safe(c.monitoring.status)
            code = str(st.get("CurrentNetworkTypeEx") or st.get("CurrentNetworkType") or "")
            out["net"] = NET_TYPES.get(code, f"type {code}" if code else None)
            out["connected"] = str(st.get("ConnectionStatus")) == "901"
            sig = safe(c.device.signal)
            out["band"] = sig.get("band")
            out["cell"] = sig.get("cell_id")
            for k in ("rsrp", "rsrq", "sinr", "rssi"):
                out[k] = _num(sig.get(k))
            for k in ("nrrsrp", "nrrsrq", "nrsinr"):
                if sig.get(k):
                    out[k] = _num(sig.get(k))
            tr = safe(c.monitoring.traffic_statistics)
            out["dl_rate"] = _num(tr.get("CurrentDownloadRate"))  # bytes/s
            out["ul_rate"] = _num(tr.get("CurrentUploadRate"))
            out["connect_time"] = _num(tr.get("CurrentConnectTime"))
            plmn = safe(c.net.current_plmn)
            out["operator"] = plmn.get("FullName") or plmn.get("ShortName")
            if not (st or sig):
                raise RuntimeError("Router answered but returned no data — check username/password")
            return out

        return self._run(get)

    def reconnect(self, off_s: int) -> None:
        def go(c):
            c.dial_up.set_mobile_dataswitch(dataswitch=0)
            time.sleep(max(2, off_s))
            c.dial_up.set_mobile_dataswitch(dataswitch=1)

        self._run(go)

    def reboot(self) -> None:
        from huawei_lte_api.enums.device import ControlModeEnum

        # NOTE: set_control() defaults to POWER_OFF — always pass REBOOT explicitly.
        self._run(lambda c: c.device.set_control(control=ControlModeEnum.REBOOT))


def build(cfg: dict, ip: str | None) -> NoRouter:
    r = cfg["router"]
    if r.get("driver") == "tozed" and ip:
        from tozed import TozedRouter
        return TozedRouter(ip, r.get("username", ""), r.get("password", ""))
    if r.get("driver") == "huawei" and ip:
        return HuaweiRouter(ip, r.get("username", ""), r.get("password", ""))
    return NoRouter(ip)
