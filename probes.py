"""Low-level network probes. All functions are blocking; call them via asyncio.to_thread."""
from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid

import httpx

IS_WIN = sys.platform.startswith("win")
_NO_WINDOW = 0x08000000 if IS_WIN else 0
# Matches "time=23ms", "temps=23 ms", "time<1ms", "time=23.4 ms" (any Windows/Linux locale)
_RE_MS = re.compile(r"[=<]\s?(\d+(?:[.,]\d+)?)\s?ms", re.I)
_ping_ok: bool | None = None  # None = unknown, False = system ping unusable -> TCP fallback
# Network interface towards the router (e.g. eno1). Pings are bound to it so VPN / proxy apps in "TUN mode"
# (which answer pings themselves in 0.3 ms) can't fake them. Set by the monitor; None = OS routing.
BIND_IFACE: str | None = None
_bind_ok = True
# DNS server to use when the OS has no /etc/resolv.conf (Android / Termux): the router. Set by the monitor.
DNS_FALLBACK: str | None = None

CAPTIVE_URL = "http://connectivitycheck.gstatic.com/generate_204"
# Termux (Android) doesn't put the system ping on PATH
PING = shutil.which("ping") or ("/system/bin/ping" if os.path.exists("/system/bin/ping") else "ping")


def tcp_ping(host: str, port: int = 443, timeout: float = 2.0) -> float | None:
    t0 = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
    except OSError:
        return None
    return (time.perf_counter() - t0) * 1000


def ping(host: str, timeout_ms: int = 2000, tcp_port: int = 443) -> float | None:
    """Real ICMP ping via the OS `ping` command; falls back to TCP connect time."""
    global _ping_ok
    if _ping_ok is not False:
        if IS_WIN:
            cmd = [PING, "-n", "1", "-w", str(int(timeout_ms)), host]
        else:
            cmd = [PING, "-c", "1", "-W", str(max(1, round(timeout_ms / 1000))), host]
            if BIND_IFACE and _bind_ok:
                cmd[1:1] = ["-I", BIND_IFACE]
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=timeout_ms / 1000 + 3,
                               creationflags=_NO_WINDOW)
        except FileNotFoundError:
            _ping_ok = False
        except subprocess.TimeoutExpired:
            return None
        else:
            err = p.stderr.decode("utf-8", "ignore").lower()
            if p.returncode != 0 and "-I" in cmd and ("bind" in err or "unknown iface" in err or "not permitted" in err
                                                      or "no such device" in err):
                _disable_bind()
                return ping(host, timeout_ms, tcp_port)
            if p.returncode != 0 and ("not permitted" in err or "permission" in err):
                _ping_ok = False
            else:
                _ping_ok = True
                m = _RE_MS.search(p.stdout.decode("utf-8", "ignore"))
                if p.returncode == 0 and m:
                    return max(float(m.group(1).replace(",", ".")), 0.5)
                return None
    return tcp_ping(host, tcp_port, timeout_ms / 1000)


def _disable_bind():
    global _bind_ok
    _bind_ok = False


def lan_iface(router_ip: str) -> str | None:
    """Interface that reaches the router directly (e.g. 'eno1', 'wlp2s0'). Linux/Android only."""
    if IS_WIN or not router_ip:
        return None
    try:
        out = subprocess.run(["ip", "route", "get", router_ip], capture_output=True, timeout=5).stdout.decode()
    except Exception:
        return None
    m = re.search(r"\bdev (\S+)", out)
    return m.group(1) if m else None


def _resolver(timeout: float):
    import dns.resolver

    try:
        r = dns.resolver.Resolver()          # reads /etc/resolv.conf (Linux, Docker, Windows registry)
    except dns.resolver.NoResolverConfiguration:
        r = dns.resolver.Resolver(configure=False)   # Android has no resolv.conf → ask the router
        r.nameservers = [DNS_FALLBACK or "192.168.0.1", "1.1.1.1"]
    r.lifetime = timeout
    return r


def dns_check(timeout: float = 2.5) -> float | None:
    """Time a DNS lookup of a random (non-cached) name. NXDOMAIN counts as a working resolver."""
    import dns.exception
    import dns.resolver

    name = f"np-{uuid.uuid4().hex[:12]}.google.com"
    t0 = time.perf_counter()
    try:
        _resolver(timeout).resolve(name, "A")
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        pass
    except (dns.exception.DNSException, OSError):
        return None
    return (time.perf_counter() - t0) * 1000


def http_check(client: httpx.Client) -> tuple[float | None, str]:
    """Plain-HTTP check: 204 = real internet; anything else = redirected (quota page / captive portal)."""
    t0 = time.perf_counter()
    try:
        r = client.get(CAPTIVE_URL)
    except Exception:
        return None, "fail"
    ms = (time.perf_counter() - t0) * 1000
    return ms, ("ok" if r.status_code == 204 else "captive")


COMMON_GATEWAYS = ("192.168.0.1", "192.168.8.1", "192.168.1.1", "192.168.100.1", "192.168.3.1", "10.0.0.1")


def guess_gateway() -> str | None:
    """Android often hides the default route from apps: try the usual router addresses instead."""
    for ip in COMMON_GATEWAYS:
        for port in (443, 80):
            if tcp_ping(ip, port, 0.8) is not None:
                return ip
    return None


def default_gateway() -> str | None:
    try:
        if IS_WIN:
            ps = ("(Get-NetRoute -DestinationPrefix '0.0.0.0/0' | Sort-Object RouteMetric | "
                  "Select-Object -First 1).NextHop")
            out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                                 timeout=15, creationflags=_NO_WINDOW).stdout.decode("utf-8", "ignore").strip()
        else:
            raw = subprocess.run(["ip", "route", "show", "default"], capture_output=True,
                                 timeout=5).stdout.decode()
            m = re.search(r"via (\d+\.\d+\.\d+\.\d+)", raw)
            out = m.group(1) if m else ""
        if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", out) and out != "0.0.0.0":
            return out
    except Exception:
        pass
    return guess_gateway()
