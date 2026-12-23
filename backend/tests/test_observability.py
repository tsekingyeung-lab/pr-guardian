from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.github_client import PRData
from app.observability.models import TraceSpan
import math

from app.observability.rate_limiter import (
    CONCURRENT_RETRY_AFTER_SEC,
    CONCURRENT_TTL_SEC,
    MemoryRateLimiter,
    RedisRateLimiter,
    _ACQUIRE_LUA,
    _RELEASE_LUA,
)
from app.observability.routing import (
    SECURITY_KEYWORDS,
    SMALL_DIFF_THRESHOLD,
    select_reviewer_tier,
)
from app.observability.trace_store import (
    MemoryTraceStore,
    PostgresTraceStore,
    compute_summary_fields,
)


def _make_pr(title: str = "Tidy helper", diff: str | None = None) -> PRData:
    if diff is None:
        diff = "@@ -1,2 +1,2 @@\n-x = 1\n+x = 2\n"
    return PRData(owner="acme", repo="demo", number=1, title=title, diff=diff)


def test_select_reviewer_tier_routing_rules():
    small_clean = _make_pr(title="Rename variable", diff="@@ -1 +1 @@\n-a = 1\n+b = 1\n")

    assert select_reviewer_tier(small_clean, "security") == (
        "strong",
        "security_reviewer_always_strong",
    )
    assert select_reviewer_tier(small_clean, "correctness") == (
        "fast",
        "small_low_risk_diff",
    )

    at_threshold = _make_pr(title="Rename", diff="x" * SMALL_DIFF_THRESHOLD)
    assert select_reviewer_tier(at_threshold, "correctness") == (
        "strong",
        "diff_size_above_threshold",
    )

    below_threshold = _make_pr(title="Rename", diff="x" * (SMALL_DIFF_THRESHOLD - 1))
    assert select_reviewer_tier(below_threshold, "correctness") == (
        "fast",
        "small_low_risk_diff",
    )

    kw_in_title = _make_pr(title="Refresh JWT handling", diff="@@ -1 +1 @@\n-a = 1\n+a = 2\n")
    assert select_reviewer_tier(kw_in_title, "correctness") == (
        "strong",
        "security_keyword_detected",
    )

    kw_in_diff = _make_pr(title="Minor tweak", diff="@@ -1 +1 @@\n+cursor.execute(q)\n")
    assert select_reviewer_tier(kw_in_diff, "correctness") == (
        "strong",
        "security_keyword_detected",
    )

    assert "sql" in SECURITY_KEYWORDS
    assert "pickle" in SECURITY_KEYWORDS
    assert "yaml.load" in SECURITY_KEYWORDS
    assert "os.system" in SECURITY_KEYWORDS
    assert len(SECURITY_KEYWORDS) == len(set(SECURITY_KEYWORDS))


def test_compute_summary_fields_empty_and_mixed():
    assert compute_summary_fields([]) == {
        "total_input_tokens": 0,
        "total_output_tokens": 0,
        "total_cost_usd": 0.0,
        "baseline_strong_cost_usd": 0.0,
        "cost_savings_pct": 0.0,
        "total_latency_ms": 0,
        "span_count": 0,
    }

    spans = [
        TraceSpan(
            span_id="s1",
            thread_id="t1",
            node="triage",
            status="triaged",
            model="gpt-4o-mini",
            tier="fast",
            input_tokens=1000,
            output_tokens=200,
            cost_usd=0.001,
            baseline_strong_cost_usd=0.01,
            latency_ms=300,
            started_at="2026-12-24T00:00:01Z",
        ),
        TraceSpan(
            span_id="s2",
            thread_id="t1",
            node="review_security",
            status="reviewed",
            model="gpt-4o",
            tier="strong",
            input_tokens=2000,
            output_tokens=500,
            cost_usd=0.01,
            baseline_strong_cost_usd=0.01,
            latency_ms=900,
            started_at="2026-12-24T00:00:02Z",
        ),
    ]
    summary = compute_summary_fields(spans)
    assert summary["total_input_tokens"] == 3000
    assert summary["total_output_tokens"] == 700
    assert summary["total_cost_usd"] == pytest.approx(0.011)
    assert summary["baseline_strong_cost_usd"] == pytest.approx(0.02)
    assert summary["cost_savings_pct"] == 45.0
    assert summary["total_latency_ms"] == 1200
    assert summary["span_count"] == 2


async def test_memory_trace_store_lifecycle():
    store = MemoryTraceStore()
    await store.upsert_trace("t1", "https://github.com/a/b/pull/1", "live", "running")
    first = await store.get_trace("t1")
    assert first is not None
    created_at_initial = first.created_at

    await store.upsert_trace("t2", "https://github.com/a/b/pull/2", "replay", "completed")
    await store.upsert_trace("t1", "https://github.com/a/b/pull/1", "live", "approved")

    # Add spans out of order and upsert duplicate span_id.
    await store.add_span(
        TraceSpan(
            span_id="s2",
            thread_id="t1",
            node="review_security",
            status="reviewed",
            input_tokens=500,
            output_tokens=100,
            cost_usd=0.002,
            baseline_strong_cost_usd=0.002,
            latency_ms=400,
            started_at="2026-12-24T00:00:05Z",
        )
    )
    await store.add_span(
        TraceSpan(
            span_id="s1",
            thread_id="t1",
            node="triage",
            status="triaged",
            input_tokens=100,
            output_tokens=50,
            cost_usd=0.0005,
            baseline_strong_cost_usd=0.003,
            latency_ms=100,
            started_at="2026-12-24T00:00:01Z",
        )
    )
    await store.add_span(
        TraceSpan(
            span_id="s1",
            thread_id="t1",
            node="triage",
            status="triaged",
            input_tokens=200,
            output_tokens=50,
            cost_usd=0.001,
            baseline_strong_cost_usd=0.003,
            latency_ms=150,
            started_at="2026-12-24T00:00:01Z",
        )
    )

    listed = await store.list_traces(limit=10)
    assert [item.thread_id for item in listed] == ["t2", "t1"]
    assert all(item.spans == [] for item in listed)
    assert listed[1].span_count == 2
    assert listed[1].cost_savings_pct == 40.0

    assert len(await store.list_traces(limit=1)) == 1
    assert await store.list_traces(limit=0) == []

    detail = await store.get_trace("t1")
    assert detail is not None
    assert detail.created_at == created_at_initial
    assert detail.status == "approved"
    assert [s.span_id for s in detail.spans] == ["s1", "s2"]
    assert detail.total_input_tokens == 700
    assert detail.total_latency_ms == 550

    assert await store.get_trace("missing") is None


def _make_mock_pool(cursor: AsyncMock) -> MagicMock:
    cur_cm = MagicMock()
    cur_cm.__aenter__ = AsyncMock(return_value=cursor)
    cur_cm.__aexit__ = AsyncMock(return_value=None)

    conn = MagicMock()
    conn.cursor = MagicMock(return_value=cur_cm)

    conn_cm = MagicMock()
    conn_cm.__aenter__ = AsyncMock(return_value=conn)
    conn_cm.__aexit__ = AsyncMock(return_value=None)

    pool = MagicMock()
    pool.connection = MagicMock(return_value=conn_cm)
    return pool


async def test_postgres_trace_store_schema_and_queries():
    cursor = AsyncMock()
    pool = _make_mock_pool(cursor)
    store = PostgresTraceStore(pool)

    await store.ensure_schema()
    schema_sql = cursor.execute.call_args.args[0]
    assert "CREATE TABLE IF NOT EXISTS workflow_traces" in schema_sql
    assert "CREATE TABLE IF NOT EXISTS trace_spans" in schema_sql
    assert "checkpoints" not in schema_sql.lower()

    cursor.execute.reset_mock()
    await store.upsert_trace("t1", "https://github.com/a/b/pull/1", "live", "running")
    sql, params = cursor.execute.call_args.args
    assert "INSERT INTO workflow_traces" in sql
    assert "%s" in sql
    assert params == ("t1", "https://github.com/a/b/pull/1", "live", "running")

    span = TraceSpan(
        span_id="s1",
        thread_id="t1",
        node="triage",
        status="triaged",
        model="gpt-4o-mini",
        tier="fast",
        prompt_version="triage-v1",
        input_tokens=100,
        output_tokens=40,
        cost_usd=0.0005,
        baseline_strong_cost_usd=0.002,
        latency_ms=250,
        sandbox_exit_code=None,
        input_summary="diff",
        output_summary="plan",
        started_at="2026-12-24T00:00:00Z",
    )
    cursor.execute.reset_mock()
    await store.add_span(span)
    sql, params = cursor.execute.call_args.args
    assert "INSERT INTO trace_spans" in sql
    assert params[0] == "s1"
    assert params[1] == "t1"
    assert params[4] == "gpt-4o-mini"

    now_dt = datetime(2026, 12, 24, 0, 0, 0, tzinfo=timezone.utc)
    trace_row = ("t1", "https://github.com/a/b/pull/1", "live", "approved", now_dt)
    span_row = (
        "s1",
        "t1",
        "triage",
        "triaged",
        "gpt-4o-mini",
        "fast",
        "triage-v1",
        100,
        40,
        0.0005,
        0.002,
        250,
        None,
        "diff",
        "plan",
        now_dt,
    )

    cursor.fetchall.side_effect = [[trace_row], [span_row]]
    listed = await store.list_traces(limit=20)
    assert len(listed) == 1
    assert listed[0].thread_id == "t1"
    assert listed[0].spans == []
    assert listed[0].cost_savings_pct == 75.0
    assert listed[0].created_at == "2026-12-24T00:00:00Z"

    cursor.fetchone.return_value = trace_row
    cursor.fetchall.side_effect = [[span_row]]
    detail = await store.get_trace("t1")
    assert detail is not None
    assert len(detail.spans) == 1
    assert detail.spans[0].node == "triage"

    cursor.fetchone.return_value = None
    assert await store.get_trace("unknown") is None


async def test_memory_rate_limiter_concurrent_and_daily_windows():
    now = [1_000.0]
    limiter = MemoryRateLimiter(
        daily_limit=3,
        max_concurrent=2,
        window_sec=100,
        _clock=lambda: now[0],
    )

    assert (await limiter.acquire_start("1.1.1.1")).allowed is True
    assert (await limiter.acquire_start("1.1.1.1")).allowed is True

    blocked_conc = await limiter.acquire_start("1.1.1.1")
    assert blocked_conc.allowed is False
    assert blocked_conc.reason == "max_concurrent_exceeded"
    assert blocked_conc.retry_after_sec > 0

    # Other IP unaffected.
    assert (await limiter.acquire_start("2.2.2.2")).allowed is True

    await limiter.release_concurrent("1.1.1.1")
    now[0] = 1_020.0
    assert (await limiter.acquire_start("1.1.1.1")).allowed is True

    await limiter.release_concurrent("1.1.1.1")
    await limiter.release_concurrent("1.1.1.1")
    # Extra release clamps cleanly at 0.
    await limiter.release_concurrent("1.1.1.1")

    # Daily limit (3) hit even though 0 active.
    blocked_daily = await limiter.acquire_start("1.1.1.1")
    assert blocked_daily.allowed is False
    assert blocked_daily.reason == "daily_limit_exceeded"
    assert blocked_daily.retry_after_sec == 80

    # Advance past oldest timestamp window (1000 + 100 = 1100).
    now[0] = 1_101.0
    assert (await limiter.acquire_start("1.1.1.1")).allowed is True


class _FakeAsyncRedisLua:
    def __init__(self) -> None:
        self.counters: dict[str, int] = {}
        self.zsets: dict[str, dict[str, float]] = {}
        self.ttls: dict[str, int] = {}
        self.calls: list[tuple] = []

    async def eval(self, script: str, numkeys: int, *keys_and_args):
        self.calls.append((script, numkeys, keys_and_args))
        keys = keys_and_args[:numkeys]
        args = keys_and_args[numkeys:]

        if script == _ACQUIRE_LUA:
            assert numkeys == 2
            conc_key, win_key = keys
            max_conc, conc_ttl, daily_limit, window_sec, now, member, conc_retry = args
            current_conc = self.counters.get(conc_key, 0)
            if current_conc >= int(max_conc):
                return [0, int(conc_retry), b"max_concurrent_exceeded"]

            cutoff = float(now) - float(window_sec)
            bucket = self.zsets.setdefault(win_key, {})
            for m in [k for k, v in bucket.items() if v <= cutoff]:
                bucket.pop(m, None)
            if len(bucket) >= int(daily_limit):
                retry_after = int(window_sec)
                if bucket:
                    oldest_score = min(bucket.values())
                    retry_after = max(1, math.ceil((oldest_score + float(window_sec)) - float(now)))
                return [0, retry_after, b"daily_limit_exceeded"]

            self.counters[conc_key] = current_conc + 1
            self.ttls[conc_key] = int(conc_ttl)
            bucket[str(member)] = float(now)
            self.ttls[win_key] = int(window_sec)
            return [1, 0, b""]

        if script == _RELEASE_LUA:
            assert numkeys == 1
            (conc_key,) = keys
            val = self.counters.get(conc_key, 0) - 1
            if val <= 0:
                self.counters.pop(conc_key, None)
                return 0
            self.counters[conc_key] = val
            return val

        raise AssertionError("Unexpected Lua script passed to eval()")


async def test_redis_rate_limiter_atomic_lua_scripts():
    fake = _FakeAsyncRedisLua()
    now = [5_000.0]
    limiter = RedisRateLimiter(
        redis_client=fake,
        daily_limit=2,
        max_concurrent=1,
        window_sec=60,
        _clock=lambda: now[0],
    )

    d1 = await limiter.acquire_start("9.9.9.9")
    assert d1.allowed is True
    assert d1.retry_after_sec == 0
    assert d1.reason == ""
    assert fake.ttls["prg:rl:conc:9.9.9.9"] == CONCURRENT_TTL_SEC
    assert fake.ttls["prg:rl:win:9.9.9.9"] == 60

    # Verify exact Lua args passed for acquire_start.
    script, numkeys, ka = fake.calls[0]
    assert script == _ACQUIRE_LUA
    assert numkeys == 2
    assert ka[:2] == ("prg:rl:conc:9.9.9.9", "prg:rl:win:9.9.9.9")
    assert ka[2:6] == (1, CONCURRENT_TTL_SEC, 2, 60)
    assert ka[8] == CONCURRENT_RETRY_AFTER_SEC

    # Concurrent limit exceeded -> atomically rejected without bumping counter.
    d_conc = await limiter.acquire_start("9.9.9.9")
    assert d_conc.allowed is False
    assert d_conc.retry_after_sec == CONCURRENT_RETRY_AFTER_SEC
    assert d_conc.reason == "max_concurrent_exceeded"
    assert fake.counters["prg:rl:conc:9.9.9.9"] == 1

    # Release decrements atomically and deletes key when <= 0.
    await limiter.release_concurrent("9.9.9.9")
    assert "prg:rl:conc:9.9.9.9" not in fake.counters
    assert fake.calls[-1][0] == _RELEASE_LUA
    assert fake.calls[-1][1] == 1
    assert fake.calls[-1][2] == ("prg:rl:conc:9.9.9.9",)

    # Second release clamps cleanly at 0.
    await limiter.release_concurrent("9.9.9.9")
    assert "prg:rl:conc:9.9.9.9" not in fake.counters

    now[0] = 5_010.0
    assert (await limiter.acquire_start("9.9.9.9")).allowed is True
    await limiter.release_concurrent("9.9.9.9")

    # Daily limit hit -> atomically rejected with accurate retry_after and 0 active count.
    d_daily = await limiter.acquire_start("9.9.9.9")
    assert d_daily.allowed is False
    assert d_daily.reason == "daily_limit_exceeded"
    assert d_daily.retry_after_sec == 50
    assert "prg:rl:conc:9.9.9.9" not in fake.counters

    # After oldest entry expires, allowed again.
    now[0] = 5_061.0
    assert (await limiter.acquire_start("9.9.9.9")).allowed is True


async def test_redis_rate_limiter_lua_script_contains_atomic_guards():
    assert 'redis.call("GET", conc_key)' in _ACQUIRE_LUA
    assert 'redis.call("ZREMRANGEBYSCORE"' in _ACQUIRE_LUA
    assert 'redis.call("ZCARD"' in _ACQUIRE_LUA
    assert 'redis.call("INCR", conc_key)' in _ACQUIRE_LUA
    assert 'redis.call("EXPIRE", conc_key, conc_ttl)' in _ACQUIRE_LUA
    assert 'redis.call("ZADD", win_key' in _ACQUIRE_LUA
    assert 'redis.call("DECR", conc_key)' in _RELEASE_LUA
    assert 'redis.call("DEL", conc_key)' in _RELEASE_LUA
