"""Server-Sent Events: pushes each tick's state snapshot to connected
browsers, so the UI updates live without polling. Simplified version of
to720p's EventBus — fanctl only ever has one kind of message (state)."""

from __future__ import annotations

import asyncio
import json

_QUEUE_SIZE = 10  # state snapshots are small and supersede each other; no backlog needed


class EventBus:
    def __init__(self) -> None:
        self._clients: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=_QUEUE_SIZE)
        self._clients.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._clients.discard(queue)

    def send_state(self, data: dict) -> None:
        payload = "event: state\ndata: %s\n\n" % json.dumps(data, separators=(",", ":"))
        for queue in list(self._clients):
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                # Slow client: drop its oldest pending message rather than the new one,
                # so it catches up to the current state instead of falling further behind.
                try:
                    queue.get_nowait()
                    queue.put_nowait(payload)
                except asyncio.QueueEmpty:
                    pass
