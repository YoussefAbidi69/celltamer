"""Celltamer on an Android phone (Termux) — same features as the laptop, no FastAPI needed.

Runs the same monitor and routes (api.py) behind Python's built-in web server, because FastAPI's
compiled dependencies often fail to install on Android.

    python celltamer_phone.py            # then open http://127.0.0.1:8765 in the phone's browser
"""
from __future__ import annotations

import os
import signal
import sys
import threading

# phone defaults: data next to the app, reachable from the laptop on the same Wi-Fi (for "Pull from phone")
os.environ.setdefault("CELLTAMER_DATA", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
os.environ.setdefault("CELLTAMER_HOST", "0.0.0.0")

from server import Engine  # noqa: E402


def main():
    eng = Engine().start()
    print(f"Celltamer (phone) running — open {eng.url} in your browser.\n"
          f"Data folder: {eng.C.DATA}\nPress Ctrl+C (Termux: Volume-Down + C) to stop.", flush=True)
    done = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: done.set())
    signal.signal(signal.SIGHUP, lambda *_: done.set())  # Termux session closed
    try:
        while not done.wait(1):
            pass
    except KeyboardInterrupt:
        pass
    finally:
        eng.stop()
        print("Celltamer stopped.")


if __name__ == "__main__":
    sys.exit(main())
