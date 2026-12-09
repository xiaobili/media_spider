import time
from collections import defaultdict, deque


class SlidingWindowLimiter:
    """In-memory sliding-window limiter keyed by client identity."""

    def __init__(self, limit: int = 5, window_seconds: float = 60.0) -> None:
        self._limit = limit
        self._window = window_seconds
        self._attempts: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        attempts = self._attempts[key]
        while attempts and now - attempts[0] >= self._window:
            attempts.popleft()
        if len(attempts) >= self._limit:
            return False
        attempts.append(now)
        return True

    def reset(self, key: str) -> None:
        self._attempts.pop(key, None)
