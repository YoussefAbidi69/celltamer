"""Time-boxed speed test against Cloudflare's speed endpoints, plus latency-under-load (bufferbloat)."""
from __future__ import annotations

import asyncio
import statistics
import time

import httpx

from probes import ping

DOWN_URL = "https://speed.cloudflare.com/__down?bytes=25000000"
UP_URL = "https://speed.cloudflare.com/__up"
PROBE = "1.1.1.1"
RAMP = 1.5  # seconds ignored at the start of each phase (TCP slow start)


def grade(increase: float | None) -> str:
    if increase is None:
        return "?"
    for limit, g in ((5, "A+"), (30, "A"), (60, "B"), (200, "C"), (400, "D")):
        if increase < limit:
            return g
    return "F"


async def _pinger(stop: asyncio.Event, out: list):
    while not stop.is_set():
        v = await asyncio.to_thread(ping, PROBE, 1500)
        if v is not None:
            out.append(v)
        await asyncio.sleep(0.4)


async def _phase(seconds: float, worker, streams: int) -> tuple[float, int]:
    counter = [0]
    deadline = time.perf_counter() + seconds
    marks: list[tuple[float, int]] = []

    async def sampler():
        while time.perf_counter() < deadline:
            marks.append((time.perf_counter(), counter[0]))
            await asyncio.sleep(0.25)
        marks.append((time.perf_counter(), counter[0]))

    await asyncio.gather(sampler(), *[worker(deadline, counter) for _ in range(streams)])
    t0 = marks[0][0]
    after = [m for m in marks if m[0] - t0 >= RAMP] or marks
    (ta, ba), (tb, bb) = after[0], marks[-1]
    mbps = (bb - ba) * 8 / max(tb - ta, 0.1) / 1e6
    return mbps, counter[0]


async def run(seconds: float = 8) -> dict:
    idle_samples = []
    for _ in range(5):
        v = await asyncio.to_thread(ping, PROBE, 1500)
        if v is not None:
            idle_samples.append(v)
        await asyncio.sleep(0.2)
    idle = statistics.median(idle_samples) if idle_samples else None

    payload = b"\0" * 262144
    async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
        async def down_worker(deadline, counter):
            while time.perf_counter() < deadline:
                try:
                    async with client.stream("GET", DOWN_URL) as r:
                        async for chunk in r.aiter_bytes(65536):
                            counter[0] += len(chunk)
                            if time.perf_counter() >= deadline:
                                return
                except Exception:
                    await asyncio.sleep(0.3)

        async def up_worker(deadline, counter):
            while time.perf_counter() < deadline:
                try:
                    r = await client.post(UP_URL, content=payload)
                    if r.status_code < 400:
                        counter[0] += len(payload)
                except Exception:
                    await asyncio.sleep(0.3)

        res = {}
        for name, worker, streams in (("down", down_worker, 4), ("up", up_worker, 3)):
            stop, lat = asyncio.Event(), []
            pt = asyncio.create_task(_pinger(stop, lat))
            mbps, used = await _phase(seconds, worker, streams)
            stop.set()
            await pt
            res[name] = (mbps, used, statistics.median(lat) if lat else None)

    loaded = [x for x in (res["down"][2], res["up"][2]) if x is not None]
    inc = (max(loaded) - idle) if (loaded and idle is not None) else None
    if res["down"][1] == 0 and res["up"][1] == 0:
        raise RuntimeError("Could not reach the speed test server")
    return {
        "down": round(res["down"][0], 2), "up": round(res["up"][0], 2),
        "idle": idle, "loaded_down": res["down"][2], "loaded_up": res["up"][2],
        "grade": grade(inc), "mb_used": round((res["down"][1] + res["up"][1]) / 1e6, 1),
    }
