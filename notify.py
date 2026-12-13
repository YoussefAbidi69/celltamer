"""Phone alerts through ntfy (free app for Android/iOS). Messages that can't be sent while
the internet is down are queued and delivered once it's back."""
from __future__ import annotations

import time

import httpx


class Notifier:
    def __init__(self, get_cfg, log):
        self.get_cfg = get_cfg
        self.log = log
        self.queue: list[dict] = []

    def _url(self):
        a = self.get_cfg()
        topic = (a.get("ntfy_topic") or "").strip()
        if not topic:
            return None
        return a.get("ntfy_server", "https://ntfy.sh").rstrip("/") + "/" + topic

    async def _post(self, item: dict) -> bool:
        url = self._url()
        if not url:
            return True
        headers = {"Title": item["title"].encode("utf-8"), "Priority": str(item["priority"]),
                   "Tags": item["tags"]}
        try:
            async with httpx.AsyncClient(timeout=6) as c:
                r = await c.post(url, content=item["msg"].encode("utf-8"), headers=headers)
            return r.status_code < 400
        except Exception:
            return False

    async def send(self, title: str, msg: str, priority: int = 3, tags: str = "",
                   queue: bool = True) -> bool:
        if not self._url():
            return False
        item = {"title": title, "msg": msg, "priority": priority, "tags": tags, "ts": time.time()}
        if self.queue or not await self._post(item):
            if queue:
                self.queue = (self.queue + [item])[-20:]
            return False
        return True

    async def flush(self):
        while self.queue:
            item = self.queue[0]
            if time.time() - item["ts"] > 60:
                item = {**item, "msg": item["msg"] + f"  (sent late — event at {time.strftime('%H:%M', time.localtime(item['ts']))})"}
            if not await self._post(item):
                return
            self.queue.pop(0)
