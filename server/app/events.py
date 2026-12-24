from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from app.db import utc_now_iso


@dataclass
class SyncEvent:
    event: str
    data: dict[str, Any]
    ts: str = field(default_factory=utc_now_iso)

    def to_sse(self) -> str:
        payload = json.dumps({"event": self.event, "ts": self.ts, "data": self.data})
        return f"event: {self.event}\ndata: {payload}\n\n"


class EventBus:
    """In-process pub/sub fanning out live updates to all connected SSE clients."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[SyncEvent]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def subscribe(self) -> AsyncIterator[SyncEvent]:
        queue: asyncio.Queue[SyncEvent] = asyncio.Queue(maxsize=100)
        self._subscribers.add(queue)
        try:
            while True:
                item = await queue.get()
                yield item
        finally:
            self._subscribers.discard(queue)

    def publish(self, event: str, data: dict[str, Any]) -> None:
        ev = SyncEvent(event=event, data=data)
        stale: list[asyncio.Queue[SyncEvent]] = []
        for q in list(self._subscribers):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                stale.append(q)
        for q in stale:
            self._subscribers.discard(q)

    def publish_threadsafe(self, event: str, data: dict[str, Any]) -> None:
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self.publish, event, data)
        else:
            self.publish(event, data)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)


bus = EventBus()
