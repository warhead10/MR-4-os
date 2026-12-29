from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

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
    """In-process pub/sub fanning out live updates to all connected SSE clients.

    Uses raw asyncio.Queue instances (NOT async generator __anext__ wrapped in wait_for)
    so Python 3.14 keep-alive timeouts never kill the stream with StopAsyncIteration.
    """

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[SyncEvent]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def add_subscriber(self) -> asyncio.Queue[SyncEvent]:
        q: asyncio.Queue[SyncEvent] = asyncio.Queue(maxsize=100)
        self._subscribers.add(q)
        return q

    def remove_subscriber(self, q: asyncio.Queue[SyncEvent]) -> None:
        self._subscribers.discard(q)

    def publish(self, event: str, data: dict[str, Any]) -> None:
        ev = SyncEvent(event=event, data=data)
        stale: list[asyncio.Queue[SyncEvent | None]] = []
        for q in list(self._subscribers):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                stale.append(q)
        for q in stale:
            # Force client SSE stream to close & reconnect so it never misses updates silently
            self._subscribers.discard(q)
            try:
                q.get_nowait()
                q.put_nowait(None)
            except Exception:
                pass

    def publish_threadsafe(self, event: str, data: dict[str, Any]) -> None:
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self.publish, event, data)
        else:
            self.publish(event, data)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)


bus = EventBus()
