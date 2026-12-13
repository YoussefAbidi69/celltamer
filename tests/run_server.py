"""Start Celltamer (laptop or phone flavour) against the fake TOZED router, for tests."""
import sys, os, json, shutil
mode, port, data = sys.argv[1], int(sys.argv[2]), sys.argv[3]
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.dirname(HERE))
if mode == "phone":  # prove the phone version never needs FastAPI/uvicorn
    for m in ("fastapi", "uvicorn", "starlette", "pydantic"): sys.modules[m] = None
os.environ["CELLTAMER_DATA"] = data; os.makedirs(data, exist_ok=True)
os.environ["CELLTAMER_HOST"] = "127.0.0.1"; os.environ["CELLTAMER_PORT"] = str(port); os.environ["CELLTAMER_DEVICE"] = mode
import mock_tozed; mock_tozed.start(port + 10000)
mock_tozed.S["fish_after"] = int(os.environ.get("FISH_AFTER", "3"))
json.dump({"router": {"driver": "tozed", "ip": f"127.0.0.1:{port+10000}", "username": "admin", "password": "test-password-123"},
           "speedtest": {"enabled": False}, "open_browser": False, "mode": os.environ.get("NP_MODE", "active"),
           "anchor_guard": {"pre_evening": __import__("time").strftime("%H:%M") if os.environ.get("GUARD_NOW") else "18:30",
                            "evening": [0, 24] if os.environ.get("GUARD_NOW") else [19, 23]}},
          open(os.path.join(data, "config.json"), "w"))
if mode == "phone":
    import celltamer_phone; celltamer_phone.main()
else:
    import app; app.main()
