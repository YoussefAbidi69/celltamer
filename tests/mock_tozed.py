import json, hashlib, os, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tozed import xor_key
PW = "test-password-123"; S = {"dials": 0, "fish_after": None, "dial": "1", "flight": "0", "dial_broken": False, "token": "abc123", "sessions": set(), "data": "1", "reboots": 0, "fails": 0, "log": []}
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, obj=None):
        self.send_response(code); self.send_header("Content-Type","text/plain"); self.end_headers()
        if obj is not None:
            self.wfile.write(json.dumps({xor_key(k): v for k, v in obj.items()}).encode())
    def do_GET(self):
        self._send(200) if self.path == "/securityFlag" else self._send(404)
    def do_POST(self):
        n = int(self.headers["Content-Length"]); raw = json.loads(self.rfile.read(n))
        b = {xor_key(k): v for k, v in raw.items()}; cmd = b["cmd"]; S["log"].append(b)
        if cmd == 80: return self._send(200, {"language": "en", "aeraId": "TN0303"})
        if cmd == 232: return self._send(200, {"token": S["token"]})
        if cmd == 100:
            if b["passwd"] == hashlib.sha256((S["token"] + PW).encode()).hexdigest() and b["username"] == "admin":
                sid = "SID" + str(len(S["sessions"])); S["sessions"].add(sid)
                return self._send(200, {"cmd": 100, "success": True, "sessionId": sid, "AUTH": "AUTH", "user_level": "3"})
            S["fails"] += 1; return self._send(200, {"cmd": 100, "success": False, "login_fail": "fail", "login_times": str(5 - S["fails"])})
        if b.get("sessionId") not in S["sessions"]:
            return self._send(200, {"cmd": cmd, "success": False, "message": "NO_AUTH"})
        if cmd == 113: return self._send(200, {"cmd": 113, "success": True, "network_type_str": "5G NSA", "data_switch": S["data"], "signal_lvl": "4", "network_operator": "Ooredoo TN"})
        if cmd == 133:
            import math, time as T
            ph = T.time() / 6; moved = S.get("moved", False)
            return self._send(200, {"cmd": 133, "success": True, "board_type": "ZLT X16", "idu_dev_type": "W51", "fake_version": "X16_1.2.3",
                "RSRP": str(round(-80 + 3*math.sin(ph))), "SINR": str(round((7 if moved else -1) + 2*math.sin(ph*1.3))),
                "RSRQ": str(round((-10 if moved else -19) + math.sin(ph))), "RSSI": "-68",
                "RSRP_5G": "-68", "SINR_5G": str(round(25 + 2*math.sin(ph))), "RSRQ_5G": "-11",
                "currentband": "3+1" if moved else "20+3+1", "currentband_5g": "78", "FREQ": "1800+101" if moved else "6400+1800+101", "bandwidth": "20+20" if moved else "10+20+20", "CELL_ID": "3E0277" if moved else "3E0115", "PCI": "212" if moved else "117", "PCI_5G": "401", "uptime": "3600", "IMSI": "605031234567890", "latitude": "0", "longitude": "0"})
        if cmd == 227:
            if b["method"] == "GET":   # real W51 firmware hangs up on this
                self.close_connection = True; self.connection.close(); return
            S["data"] = b["data_switch"]
            return self._send(200, {"cmd": 227, "success": True, "data_switch": S["data"], "roam_switch": "0x"})
        if cmd == 218: return self._send(200, {"cmd": 218, "success": True, "dialMode": S["dial"], "flightMode": S["flight"], "networkMode": "131"})
        if cmd == 222:
            if not S["dial_broken"]:
                S["dial"] = b["dialMode"]
                if b["dialMode"] == "1":
                    S["dials"] += 1
                    if S["fish_after"] is not None and S["dials"] >= S["fish_after"]: S["moved"] = True
            return self._send(200, {"cmd": 222, "success": True, "message": "0"})
        if cmd == 226: S["flight"] = b["flightMode"]; return self._send(200, {"cmd": 226, "success": True, "message": "0"})
        if cmd == 6: S["reboots"] += 1; S["sessions"].clear(); return self._send(200, {"cmd": 6, "success": True})
        self._send(200, {"cmd": cmd, "success": False, "message": "unknown"})
def start(port=18080):
    srv = ThreadingHTTPServer(("127.0.0.1", port), H); threading.Thread(target=srv.serve_forever, daemon=True).start(); return srv
