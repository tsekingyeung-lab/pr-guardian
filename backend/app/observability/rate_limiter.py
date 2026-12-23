import math
import time
from collections import deque
from collections.abc import Callable
from typing import Any, Protocol
from uuid import uuid4

from pydantic import BaseModel

CONCURRENT_TTL_SEC = 1800
CONCURRENT_RETRY_AFTER_SEC = 30

_ACQUIRE_LUA = """
local conc_key = KEYS[1]
local win_key = KEYS[2]

local max_conc = tonumber(ARGV[1])
local conc_ttl = tonumber(ARGV[2])
local daily_limit = tonumber(ARGV[3])
local window_sec = tonumber(ARGV[4])
local now = tonumber(ARGV[5])
local member = ARGV[6]
local conc_retry = tonumber(ARGV[7])

local current_conc = tonumber(redis.call("GET", conc_key) or "0")
if current_conc >= max_conc then
    return {0, conc_retry, "max_concurrent_exceeded"}
end

local cutoff = now - window_sec
redis.call("ZREMRANGEBYSCORE", win_key, "-inf", cutoff)
local count = tonumber(redis.call("ZCARD", win_key))
if count >= daily_limit then
    local oldest = redis.call("ZRANGE", win_key, 0, 0, "WITHSCORES")
    local retry_after = window_sec
    if oldest[2] then
        local delta = (tonumber(oldest[2]) + window_sec) - now
        retry_after = math.max(1, math.ceil(delta))
    end
    return {0, retry_after, "daily_limit_exceeded"}
end

redis.call("INCR", conc_key)
redis.call("EXPIRE", conc_key, conc_ttl)
redis.call("ZADD", win_key, now, member)
redis.call("EXPIRE", win_key, window_sec)
return {1, 0, ""}
"""

_RELEASE_LUA = """
local conc_key = KEYS[1]
local val = redis.call("DECR", conc_key)
if val <= 0 then
    redis.call("DEL", conc_key)
    return 0
end
return val
"""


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
        win_key = self._window_key(client_ip)
        now = self._clock()
        member = f"{now:.6f}:{uuid4().hex[:8]}"
        res = await self._redis.eval(
            _ACQUIRE_LUA,
            2,
            conc_key,
            win_key,
            self.max_concurrent,
            self.concurrent_ttl_sec,
            self.daily_limit,
            self.window_sec,
            now,
            member,
            CONCURRENT_RETRY_AFTER_SEC,
        )
        allowed = bool(int(res[0]))
        retry_after_sec = int(res[1])
        reason = res[2].decode() if isinstance(res[2], bytes) else str(res[2])
        return RateLimitDecision(
            allowed=allowed,
            retry_after_sec=retry_after_sec,
            reason=reason,
        )

    async def release_concurrent(self, client_ip: str) -> None:
        conc_key = self._concurrent_key(client_ip)
        await self._redis.eval(_RELEASE_LUA, 1, conc_key)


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
