import sys, os, time; HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.dirname(HERE))
import mock_tozed as M, tozed
M.start()
r = tozed.TozedRouter("127.0.0.1:18080", "admin", "test-password-123")
info = r.info(); print("info:", info)
assert info["net"] == "5G NSA" and info["rsrp"] == -68 and info["lte_rsrp"] is not None and info["cell"] == "3E0115" and info["pci"] == "117/401" and info["band"] == "20+3+1/78" and info["anchor_band"] == "20" and info["lte_bands"] == ["20","3","1"] and info["name"] == "ZLT X16 W51"
assert r.c.base == "http://127.0.0.1:18080" and r.c.xor
# reconnect toggles 0 then 1
t=time.time(); r.reconnect(0); seq = [b.get("dialMode") for b in M.S["log"] if b["cmd"] == 222]
print("dial posts:", seq, f"{time.time()-t:.1f}s"); assert seq == ["0", "1"] and M.S["dial"] == "1"
# data switch ignored -> falls back to flight mode cycle, ends with flight OFF
M.S["dial_broken"] = True; M.S["log"].clear(); r.reconnect(0)
fl = [b.get("flightMode") for b in M.S["log"] if b["cmd"] == 226]; print("flight fallback:", fl); assert fl == ["1", "0"] and M.S["flight"] == "0"
M.S["dial_broken"] = False
# session expiry -> relogin transparently
M.S["sessions"].clear(); assert r.info()["net"] == "5G NSA"; print("relogin ok")
r.reboot(); assert M.S["reboots"] == 1; print("reboot ok")
# wrong password: only ONE attempt, then backoff
bad = tozed.TozedRouter("127.0.0.1:18080", "admin", "wrong"); before = M.S["fails"]
for _ in range(3):
    try: bad.info()
    except Exception as e: msg = str(e)
print("bad pw:", msg, "| attempts:", M.S["fails"] - before); assert M.S["fails"] - before == 1
# password fixed -> retries immediately
bad.c.password = "test-password-123"; assert bad.info()["rsrp"] == -68; print("fixed pw ok")
# nothing on that port
try: tozed.TozedRouter("127.0.0.1:1", "admin", "x").info()
except Exception as e: print("no router:", e)
print("ALL OK")
