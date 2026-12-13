"""Celltamer on a laptop / PC / Docker: FastAPI + uvicorn in front of the shared routes in api.py."""
from __future__ import annotations

import json
import os
import sys
import threading
import webbrowser
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

import config as C
from api import Api
from db import DB
from monitor import Monitor

cfg = C.load()
db = DB(C.db_path())
mon = Monitor(cfg, db)
api = Api(cfg, db, mon)


@asynccontextmanager
async def lifespan(_app):
    await mon.start()
    yield
    await mon.stop()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=os.path.join(C.BASE, "static")), name="static")


@app.api_route("/{path:path}", methods=["GET", "POST", "DELETE"])
async def handle(request: Request, path: str):
    body = None
    if request.method in ("POST", "DELETE"):
        raw = await request.body()
        if raw:
            try:
                body = json.loads(raw)
            except ValueError:
                return Response('{"detail":"Invalid JSON"}', 400, media_type="application/json")
    r = await api.dispatch(request.method, "/" + path, dict(request.query_params), body,
                           request.client.host if request.client else "")
    return Response(r.bytes(), status_code=r.status, media_type=r.ctype, headers=r.headers)


def main():
    if sys.stdout is None:  # started with pythonw (no console): log to a file
        sys.stdout = sys.stderr = open(os.path.join(C.DATA, "celltamer.log"), "a", buffering=1, encoding="utf-8")
    url = f"http://{'127.0.0.1' if cfg['host'] in ('0.0.0.0', '') else cfg['host']}:{cfg['port']}"
    if not os.path.exists(C.PATH):
        C.save(cfg)
    print(f"Celltamer dashboard: {url}  (Ctrl+C to stop)", flush=True)
    if cfg.get("open_browser"):
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=cfg["host"], port=int(cfg["port"]), log_level="warning")


if __name__ == "__main__":
    main()
