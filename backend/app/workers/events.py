"""In-memory SSE event bus for run progress and logs."""

import asyncio
import contextlib
from dataclasses import dataclass
from typing import Any

from app.db.models import RunLog


@dataclass(frozen=True, slots=True)
class BusEvent:
    event: str
    data: dict[str, Any]
    id: str | None = None


class EventBus:
    def __init__(self, queue_size: int = 200) -> None:
        self.queue_size = queue_size
        self._subscribers: dict[str, set[asyncio.Queue[BusEvent]]] = {}
        self._progress_ids: dict[str, int] = {}
        self._done_ids: dict[str, int] = {}

    def subscribe(self, run_id: str) -> asyncio.Queue[BusEvent]:
        queue: asyncio.Queue[BusEvent] = asyncio.Queue(maxsize=self.queue_size)
        self._subscribers.setdefault(run_id, set()).add(queue)
        return queue

    def unsubscribe(self, run_id: str, queue: asyncio.Queue[BusEvent]) -> None:
        subscribers = self._subscribers.get(run_id)
        if subscribers is None:
            return
        subscribers.discard(queue)
        if not subscribers:
            self._subscribers.pop(run_id, None)

    def _publish(self, run_id: str, event: BusEvent) -> BusEvent:
        for queue in list(self._subscribers.get(run_id, ())):
            if queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(event)
        return event

    def publish_log(self, run_id: str, log: RunLog) -> BusEvent:
        data = {
            "id": log.id,
            "level": log.level,
            "message": log.message,
            "at": log.created_at,
        }
        return self._publish(run_id, BusEvent(event="log", data=data, id=log.id))

    def publish_progress(
        self, run_id: str, stage: str, done: int, total: int, stats: dict[str, Any]
    ) -> BusEvent:
        sequence = self._progress_ids.get(run_id, 0) + 1
        self._progress_ids[run_id] = sequence
        percent = int(done / total * 100) if total > 0 else 0
        data = {
            "stage": stage,
            "done": done,
            "total": total,
            "percent": percent,
            "stats": stats,
        }
        return self._publish(
            run_id, BusEvent(event="progress", data=data, id=f"progress-{sequence}")
        )

    def publish_done(self, run_id: str, data: dict[str, Any]) -> BusEvent:
        sequence = self._done_ids.get(run_id, 0) + 1
        self._done_ids[run_id] = sequence
        return self._publish(
            run_id, BusEvent(event="done", data=data, id=f"done-{sequence}")
        )
