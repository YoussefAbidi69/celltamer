"""Printable outage / quality report to send to the ISP."""
from __future__ import annotations

import datetime as dt
import html
import statistics
import time

from monitor import DOWN, HEADLINES, fmt_dur


def _pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def _ms(v):
    return "—" if v is None else f"{v:.0f} ms"


def render(db, cfg, days: int) -> str:
    now = time.time()
    since = now - days * 86400
    checks = db.q("SELECT ts,status,latency,lost,sent FROM checks WHERE ts >= ? ORDER BY ts", (since,))
    outs = db.q("SELECT * FROM outages WHERE start >= ? ORDER BY start", (since,))
    speeds = db.q("SELECT * FROM speedtests WHERE ts >= ? AND error IS NULL ORDER BY ts", (since,))
    sig = db.q("SELECT rsrp,sinr FROM signal WHERE ts >= ?", (since,))
    fixes = db.q("SELECT * FROM slow_fixes WHERE ts >= ? ORDER BY ts DESC", (since,))

    n = len(checks)
    down_n = sum(1 for c in checks if c["status"] in DOWN)
    lat = [c["latency"] for c in checks if c["latency"] is not None]
    sent = sum(c["sent"] for c in checks)
    lost = sum(c["lost"] for c in checks)
    dur = [((o["end"] or now) - o["start"]) for o in outs]

    # per day
    days_rows = []
    for i in range(days - 1, -1, -1):
        d = dt.date.today() - dt.timedelta(days=i)
        a = dt.datetime.combine(d, dt.time()).timestamp()
        b = a + 86400
        cs = [c for c in checks if a <= c["ts"] < b]
        if not cs:
            continue
        ls = [c["latency"] for c in cs if c["latency"] is not None]
        os_ = [o for o in outs if a <= o["start"] < b]
        s_ = sum(c["sent"] for c in cs)
        days_rows.append((d.strftime("%a %d %b"),
                          100 * (1 - sum(c["status"] in DOWN for c in cs) / len(cs)),
                          len(os_), sum((o["end"] or now) - o["start"] for o in os_),
                          statistics.median(ls) if ls else None, _pct(ls, 95),
                          100 * sum(c["lost"] for c in cs) / s_ if s_ else 0))

    def tile(label, value, sub=""):
        return f'<div class="t"><small>{label}</small><b>{value}</b><span>{sub}</span></div>'

    tiles = "".join([
        tile("Uptime", f"{100 * (1 - down_n / n):.2f}%" if n else "—", f"{n:,} checks"),
        tile("Outages", str(len(outs)), f"total {fmt_dur(sum(dur))}" if dur else "none"),
        tile("Longest outage", fmt_dur(max(dur)) if dur else "—"),
        tile("Median ping", _ms(statistics.median(lat) if lat else None), f"95th pct {_ms(_pct(lat, 95))}"),
        tile("Packet loss", f"{100 * lost / sent:.1f}%" if sent else "—"),
        tile("Avg download", f"{statistics.mean(s['down'] for s in speeds):.1f} Mbps" if speeds else "—",
             f"{len(speeds)} tests"),
        tile("Avg upload", f"{statistics.mean(s['up'] for s in speeds):.1f} Mbps" if speeds else "—"),
        tile("Signal (median)",
             f"{statistics.median([s['sinr'] for s in sig if s['sinr'] is not None]):.0f} dB SINR"
             if any(s["sinr"] is not None for s in sig) else "—",
             f"RSRP {statistics.median([s['rsrp'] for s in sig if s['rsrp'] is not None]):.0f} dBm"
             if any(s["rsrp"] is not None for s in sig) else ""),
    ])

    def t(ts):
        return time.strftime("%a %d %b %H:%M:%S", time.localtime(ts))

    day_html = "".join(
        f"<tr><td>{d}</td><td>{u:.2f}%</td><td>{k}</td><td>{fmt_dur(dd) if dd else '—'}</td>"
        f"<td>{_ms(m)}</td><td>{_ms(p)}</td><td>{l:.1f}%</td></tr>"
        for d, u, k, dd, m, p, l in days_rows) or '<tr><td colspan="7">No data yet</td></tr>'
    out_html = "".join(
        f"<tr><td>{t(o['start'])}</td><td>{fmt_dur((o['end'] or now) - o['start'])}"
        f"{' (ongoing)' if not o['end'] else ''}</td><td>{html.escape(HEADLINES.get(o['cause'], o['cause']))}</td>"
        f"<td>{html.escape(o['fixed_by'] or '—')}</td></tr>" for o in reversed(outs)
    ) or '<tr><td colspan="4">No outages recorded 🎉</td></tr>'
    sp_html = "".join(
        f"<tr><td>{t(s['ts'])}</td><td>{s['down']:.1f}</td><td>{s['up']:.1f}</td>"
        f"<td>{_ms(s['idle'])}</td><td>{_ms(max([x for x in (s['loaded_down'], s['loaded_up']) if x is not None], default=None))}</td>"
        f"<td>{s['grade']}</td></tr>" for s in reversed(speeds[-30:])
    ) or '<tr><td colspan="6">No speed tests yet</td></tr>'

    fix_html = "".join(
        f"<tr><td>{t(f['ts'])}</td><td>{_ms(f['before_ping'])}</td><td>{f['before_loss'] or 0:.0f}%</td>"
        f"<td>{'Router restart' if f['action'] == 'restart' else 'Mobile data reconnect'}</td>"
        f"<td>{_ms(f['after_ping'])}</td><td>{html.escape(f['result'])}</td></tr>" for f in fixes
    ) or '<tr><td colspan="6">None in this period</td></tr>'
    n_fix = sum(1 for f in fixes if f["result"] == "fixed")
    period = f"{time.strftime('%d %b %Y', time.localtime(since))} → {time.strftime('%d %b %Y %H:%M', time.localtime(now))}"
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Connection report — last {days} days</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{{font:14px/1.45 system-ui,Segoe UI,Roboto,sans-serif;color:#111;max-width:960px;margin:24px auto;padding:0 18px}}
h1{{font-size:22px;margin:0}} h2{{font-size:15px;margin:26px 0 8px}} .sub{{color:#666;margin:4px 0 18px}}
.g{{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}} .t{{border:1px solid #e3e3e3;border-radius:10px;padding:10px 12px}}
.t small{{display:block;color:#666;font-size:11px;text-transform:uppercase;letter-spacing:.04em}} .t b{{font-size:20px;display:block}}
.t span{{color:#777;font-size:12px}} table{{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}}
td,th{{text-align:left;padding:6px 8px;border-bottom:1px solid #eee}} th{{color:#666;font-weight:600;font-size:12px}}
.bar{{display:flex;gap:8px;margin:14px 0}} button,a.b{{font:inherit;padding:7px 12px;border:1px solid #ccc;border-radius:8px;background:#fff;cursor:pointer;color:#111;text-decoration:none}}
.note{{color:#666;font-size:12px;margin-top:20px}}
@media print{{.bar{{display:none}} body{{margin:0}}}} @media(max-width:640px){{.g{{grid-template-columns:repeat(2,1fr)}}}}
</style><link rel="stylesheet" href="/static/theme.css"></head><body>
<h1>Internet connection report</h1>
<div class="sub">{period} · router {html.escape(str(cfg['router'].get('ip')))} · measured every {cfg['interval']} s to {html.escape(', '.join(cfg['targets']))}</div>
<div class="bar"><button onclick="print()">Print / Save as PDF</button>
<a class="b" href="?days=1">24 h</a><a class="b" href="?days=7">7 days</a><a class="b" href="?days=30">30 days</a>
<a class="b" href="/api/export.csv?days={days}">Raw data (CSV)</a></div>
<div class="g">{tiles}</div>
<h2>Day by day</h2><table><tr><th>Day</th><th>Uptime</th><th>Outages</th><th>Downtime</th><th>Median ping</th><th>95th pct ping</th><th>Loss</th></tr>{day_html}</table>
<h2>Outages</h2><table><tr><th>Started</th><th>Duration</th><th>Cause</th><th>Resolved by</th></tr>{out_html}</table>
<h2>Slow periods (line up, but unusable) — {len(fixes)} detected, {n_fix} cleared by a reconnect</h2>
<p class="note" style="margin-top:0">Median ping over 3 minutes above the threshold, or heavy packet loss, while the router itself answered normally (local network fine). A fresh connection clearing it points to congestion or a stuck session on the operator side.</p>
<table><tr><th>Detected</th><th>Ping before</th><th>Loss before</th><th>Action</th><th>Ping after</th><th>Result</th></tr>{fix_html}</table>
<h2>Speed tests (Mbps)</h2><table><tr><th>Time</th><th>Down</th><th>Up</th><th>Idle ping</th><th>Ping under load</th><th>Load grade</th></tr>{sp_html}</table>
<p class="note">Outage = the router answered but no internet host did (ISP side), or DNS / web traffic failed. Ping = ICMP round-trip from this PC.
Speed tests use Cloudflare's servers. Generated by Celltamer.</p>
</body></html>"""
