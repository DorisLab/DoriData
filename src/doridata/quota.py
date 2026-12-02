"""Per-account and per-interface request budgets shared by synchronous workers."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from math import isfinite

from .model import SourceError

CHINA = timezone(timedelta(hours=8))


@dataclass(frozen=True)
class Budget:
    per_minute: int
    per_day: int | None = None

    def __post_init__(self) -> None:
        if (
            type(self.per_minute) is not int
            or self.per_minute <= 0
            or (self.per_day is not None and (type(self.per_day) is not int or self.per_day <= 0))
        ):
            raise ValueError("Limits must be positive")


@dataclass
class _Usage:
    minute: deque[float] = field(default_factory=deque)
    day: str = ""
    count: int = 0
    retry_at: float = 0.0


class RateLimiter:
    """Share an instance across clients. A host may supply a distributed equivalent."""

    def __init__(self):
        self._lock = threading.Lock()
        self._usage: dict[tuple[str, str], _Usage] = {}

    def cooldown(self, identity: str, interface: str, seconds: float) -> None:
        """Apply a provider's Retry-After to other requests sharing this credential and interface."""
        if not isfinite(seconds) or seconds < 0:
            raise ValueError("Invalid retry delay")
        with self._lock:
            usage = self._usage.setdefault((identity, interface), _Usage())
            usage.retry_at = max(usage.retry_at, time.monotonic() + seconds)

    def acquire(self, identity: str, limits: dict[str, Budget], max_wait: float = 0) -> None:
        if not isfinite(max_wait) or max_wait < 0:
            raise ValueError("max_wait must be a nonnegative, finite duration in seconds")
        deadline = time.monotonic() + max_wait
        while True:
            with self._lock:
                now = time.monotonic()
                local = datetime.now(CHINA)
                today = local.date().isoformat()
                delay = 0.0
                counters = []
                for name, budget in limits.items():
                    usage = self._usage.setdefault((identity, name), _Usage())
                    delay = max(delay, usage.retry_at - now)
                    if usage.day != today:
                        usage.day, usage.count = today, 0
                    while usage.minute and usage.minute[0] <= now - 60:
                        usage.minute.popleft()
                    if len(usage.minute) >= budget.per_minute:
                        delay = max(delay, 60 + usage.minute[-budget.per_minute] - now)
                    if budget.per_day is not None and usage.count >= budget.per_day:
                        midnight = datetime.combine(
                            local.date() + timedelta(days=1), datetime.min.time(), CHINA
                        )
                        delay = max(delay, (midnight - local).total_seconds())
                    counters.append(usage)
                if delay <= 0:
                    for usage in counters:
                        usage.minute.append(now)
                        usage.count += 1
                    return
                if now + delay > deadline:
                    raise SourceError(
                        "rate_limited", "Local account or interface quota reached", retry_after=delay
                    )
            time.sleep(delay)


PROCESS_LIMITER = RateLimiter()
