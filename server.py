"""Celltamer engine behind Python's built-in web server (no FastAPI needed).

Used by the Android/Termux version (celltamer_phone.py) and by the Linux desktop app.
Only needs: requests, httpx, dnspython (all pure Python).
"""
from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit


class Engine:
    """Monitor + API + web server, each on its own thread. start() returns at once; stop() is safe to call twice."""

    def __init__(self, host: str | None = None, port: int | None = None):
        import config as C
        from api import Api
        from db import DB
        from monitor import Monitor
        self.C = C
        self.static = os.path.join(C.BASE, "static")
        self.cfg = C.load()
        self.cfg["open_browser"] = False
        if host:
            self.cfg["host"] = host
        if port:
            self.cfg["port"] = int(port)
        if not os.path.exists(C.PATH):
            C.save(self.cfg)
        self.db = DB(C.db_path())
        self.mon = Monitor(self.cfg, self.db)
        self.api = Api(self.cfg, self.db, self.mon)
        self.loop = asyncio.new_event_loop()
        self.srv: ThreadingHTTPServer | None = None
        self._stopped = False

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.cfg['port']}/"

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self.mon.start())
        self.loop.run_forever()

    def start(self):
        """Binds the port first (raises OSError if it is taken), then starts monitoring."""
        self.srv = ThreadingHTTPServer((self.cfg["host"], int(self.cfg["port"])), _handler(self))
        self.srv.daemon_threads = True
        threading.Thread(target=self._run_loop, daemon=True, name="celltamer-monitor").start()
        threading.Thread(target=self.srv.serve_forever, daemon=True, name="celltamer-http").start()
        return self

    def stop(self):
        if self._stopped:
            return
        self._stopped = True
        if self.srv:
            # shutdown() waits for serve_forever() to return — never call it from the serving thread
            threading.Thread(target=self.srv.shutdown, daemon=True).start()
        try:
            asyncio.run_coroutine_threadsafe(self.mon.stop(), self.loop).result(timeout=5)
        except Exception:
            pass


def _handler(engine: Engine):
    STATIC, api, loop = engine.static, engine.api, engine.loop

    class Handler(BaseHTTPRequestHandler):
        server_version = "Celltamer"
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):  # keep the Termux screen readable
            pass

        def _send(self, status, ctype, data: bytes, headers=None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _handle(self):
            u = urlsplit(self.path)
            path = unquote(u.path)
            if path.startswith("/static/"):
                f = os.path.normpath(os.path.join(STATIC, path[len("/static/"):]))
                if not f.startswith(STATIC) or not os.path.isfile(f):
                    return self._send(404, "text/plain", b"Not found")
                ctype = mimetypes.guess_type(f)[0] or "application/octet-stream"
                with open(f, "rb") as fh:
                    return self._send(200, ctype, fh.read(), {"Cache-Control": "max-age=3600"})
            body = None
            if self.command in ("POST", "DELETE"):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                if raw:
                    try:
                        body = json.loads(raw)
                    except ValueError:
                        return self._send(400, "application/json", b'{"detail":"Invalid JSON"}')
            fut = asyncio.run_coroutine_threadsafe(
                api.dispatch(self.command, path, dict(parse_qsl(u.query)), body, self.client_address[0]), loop)
            try:
                r = fut.result(timeout=120)
            except Exception as e:
                return self._send(500, "application/json", json.dumps({"detail": str(e)}).encode())
            self._send(r.status, r.ctype, r.bytes(), r.headers)

        do_GET = do_POST = do_DELETE = do_HEAD = _handle

    return Handler
