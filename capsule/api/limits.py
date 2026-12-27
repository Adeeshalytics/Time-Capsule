"""How many requests each caller may make."""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from capsule.api.errors import Problem


class Limiter(Protocol):
    def check(self, caller: str) -> None: ...


def _too_many(wait: int) -> Problem:
    return Problem(429, "Too many requests", headers={"Retry-After": str(max(1, wait))})


@dataclass
class MemoryLimiter:
    """Counts within one process, for running without Redis."""

    per_minute: int
    clock: Callable[[], float] = time.time
    _counts: dict[str, tuple[int, int]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def check(self, caller: str) -> None:
        now = self.clock()
        window = int(now // 60)
        with self._lock:
            seen, count = self._counts.get(caller, (window, 0))
            count = count + 1 if seen == window else 1
            self._counts[caller] = (window, count)
        if count > self.per_minute:
            raise _too_many(int(60 - now % 60))


@dataclass
class RedisLimiter:
    """Counts across every API process."""

    client: Any
    per_minute: int
    clock: Callable[[], float] = time.time

    def check(self, caller: str) -> None:
        now = self.clock()
        key = f"capsule:limit:{caller}:{int(now // 60)}"
        with self.client.pipeline(transaction=True) as pipe:
            count, _ = pipe.incr(key).expire(key, 120).execute()
        if count > self.per_minute:
            raise _too_many(int(60 - now % 60))
