import math
import time
from collections import deque
from collections.abc import Callable
from typing import Any, Protocol
from uuid import uuid4

from pydantic import BaseModel

CONCURRENT_TTL_SEC = 1800
CONCURRENT_RETRY_AFTER_SEC = 30


class RateLimitDecision(BaseModel):
    allowed: bool
    retry_after_sec: int = 0
    reason: str = ""


class RateLimiter(Protocol):
    async def acquire_start(self, client_ip: str) -> RateLimitDecision: ...

    async def release_concurrent(self, client_ip: str) -> None: ...


class MemoryRateLimiter:
    """In-memory sliding-window and concurrent-run rate limiter."""

    def __init__(
        self,
        daily_limit: int = 10,
        max_concurrent: int = 2,
        window_sec: int = 86400,
        _clock: Callable[[], float] | None = None,
    ) -> None:
        self.daily_limit = daily_limit
        self.max_concurrent = max_concurrent
        self.window_sec = window_sec
        self._clock = _clock or time.time
        self._windows: dict[str, deque[float]] = {}
        self._active: dict[str, int] = {}

    async def acquire_start(self, client_ip: str) -> RateLimitDecision:
        now = self._clock()
        cutoff = now - self.window_sec
        dq = self._windows.setdefault(client_ip, deque())
        while dq and dq[0] <= cutoff:
            dq.popleft()

        active = self._active.get(client_ip, 0)
        if active >= self.max_concurrent:
            return RateLimitDecision(
                allowed=False,
                retry_after_sec=CONCURRENT_RETRY_AFTER_SEC,
                reason="max_concurrent_exceeded",
            )

        if len(dq) >= self.daily_limit:
            oldest = dq[0]
            retry_after = max(1, math.ceil((oldest + self.window_sec) - now))
            return RateLimitDecision(
                allowed=False,
                retry_after_sec=retry_after,
                reason="daily_limit_exceeded",
            )

        dq.append(now)
        self._active[client_ip] = active + 1
        return RateLimitDecision(allowed=True)

    async def release_concurrent(self, client_ip: str) -> None:
        current = self._active.get(client_ip, 0)
        if current <= 1:
            self._active.pop(client_ip, None)
        else:
            self._active[client_ip] = current - 1


class RedisRateLimiter:
    """Redis-backed sliding-window sorted set and concurrent-run rate limiter."""

    def __init__(
        self,
        redis_client: Any,
        daily_limit: int = 10,
        max_concurrent: int = 2,
        window_sec: int = 86400,
        concurrent_ttl_sec: int = CONCURRENT_TTL_SEC,
        _clock: Callable[[], float] | None = None,
    ) -> None:
        self._redis = redis_client
        self.daily_limit = daily_limit
        self.max_concurrent = max_concurrent
        self.window_sec = window_sec
        self.concurrent_ttl_sec = concurrent_ttl_sec
        self._clock = _clock or time.time

    def _window_key(self, client_ip: str) -> str:
        return f"prg:rl:win:{client_ip}"

    def _concurrent_key(self, client_ip: str) -> str:
        return f"prg:rl:conc:{client_ip}"

    async def acquire_start(self, client_ip: str) -> RateLimitDecision:
        conc_key = self._concurrent_key(client_ip)
        active = int(await self._redis.incr(conc_key))
        if active > self.max_concurrent:
            await self.release_concurrent(client_ip)
            return RateLimitDecision(
                allowed=False,
                retry_after_sec=CONCURRENT_RETRY_AFTER_SEC,
                reason="max_concurrent_exceeded",
            )
        await self._redis.expire(conc_key, self.concurrent_ttl_sec)

        now = self._clock()
        cutoff = now - self.window_sec
        win_key = self._window_key(client_ip)
        await self._redis.zremrangebyscore(win_key, "-inf", cutoff)
        count = int(await self._redis.zcard(win_key))

        if count >= self.daily_limit:
            await self.release_concurrent(client_ip)
            retry_after = self.window_sec
            oldest_entries = await self._redis.zrange(win_key, 0, 0, withscores=True)
            if oldest_entries:
                oldest_score = float(oldest_entries[0][1])
                retry_after = max(1, math.ceil((oldest_score + self.window_sec) - now))
            return RateLimitDecision(
                allowed=False,
                retry_after_sec=retry_after,
                reason="daily_limit_exceeded",
            )

        member = f"{now:.6f}:{uuid4().hex[:8]}"
        await self._redis.zadd(win_key, {member: now})
        await self._redis.expire(win_key, self.window_sec)
        return RateLimitDecision(allowed=True)

    async def release_concurrent(self, client_ip: str) -> None:
        conc_key = self._concurrent_key(client_ip)
        val = int(await self._redis.decr(conc_key))
        if val <= 0:
            await self._redis.delete(conc_key)


def create_redis_rate_limiter(
    redis_url: str,
    daily_limit: int = 10,
    max_concurrent: int = 2,
    window_sec: int = 86400,
) -> RedisRateLimiter:
    """Create a RedisRateLimiter connected via redis.asyncio."""
    import redis.asyncio as aioredis

    client = aioredis.from_url(redis_url, decode_responses=True)
    return RedisRateLimiter(
        redis_client=client,
        daily_limit=daily_limit,
        max_concurrent=max_concurrent,
        window_sec=window_sec,
    )
