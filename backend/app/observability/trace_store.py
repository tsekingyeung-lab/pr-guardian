from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Literal, Protocol

from psycopg_pool import AsyncConnectionPool

from app.observability.models import TraceSpan, WorkflowTraceSummary

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS workflow_traces (
    thread_id TEXT PRIMARY KEY,
    pr_url TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'live',
    status TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS trace_spans (
    span_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES workflow_traces(thread_id) ON DELETE CASCADE,
    node TEXT NOT NULL,
    status TEXT NOT NULL,
    model TEXT,
    tier TEXT,
    prompt_version TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
    baseline_strong_cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    sandbox_exit_code INTEGER,
    input_summary TEXT NOT NULL DEFAULT '',
    output_summary TEXT NOT NULL DEFAULT '',
    started_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_trace_spans_thread_id ON trace_spans(thread_id);
CREATE INDEX IF NOT EXISTS idx_workflow_traces_created_at ON workflow_traces(created_at DESC);
"""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _to_iso_str(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(value)


def compute_summary_fields(spans: list[TraceSpan]) -> dict[str, Any]:
    """Aggregate token, cost, savings, and latency totals from a list of spans."""
    total_input_tokens = sum(s.input_tokens for s in spans)
    total_output_tokens = sum(s.output_tokens for s in spans)
    total_cost_usd = round(sum(s.cost_usd for s in spans), 6)
    baseline_strong_cost_usd = round(
        sum(s.baseline_strong_cost_usd for s in spans), 6
    )
    cost_savings_pct = (
        round((baseline_strong_cost_usd - total_cost_usd) / baseline_strong_cost_usd * 100, 1)
        if baseline_strong_cost_usd > 0
        else 0.0
    )
    total_latency_ms = sum(s.latency_ms for s in spans)
    return {
        "total_input_tokens": total_input_tokens,
        "total_output_tokens": total_output_tokens,
        "total_cost_usd": total_cost_usd,
        "baseline_strong_cost_usd": baseline_strong_cost_usd,
        "cost_savings_pct": cost_savings_pct,
        "total_latency_ms": total_latency_ms,
        "span_count": len(spans),
    }


class TraceStore(Protocol):
    async def upsert_trace(
        self,
        thread_id: str,
        pr_url: str,
        mode: Literal["live", "replay"],
        status: str,
    ) -> None: ...

    async def add_span(self, span: TraceSpan) -> None: ...

    async def list_traces(self, limit: int = 50) -> list[WorkflowTraceSummary]: ...

    async def get_trace(self, thread_id: str) -> WorkflowTraceSummary | None: ...


class MemoryTraceStore:
    """In-memory TraceStore implementation for tests and local runs."""

    def __init__(self) -> None:
        self._traces: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []
        self._spans: dict[str, list[TraceSpan]] = {}

    async def upsert_trace(
        self,
        thread_id: str,
        pr_url: str,
        mode: Literal["live", "replay"],
        status: str,
    ) -> None:
        existing = self._traces.get(thread_id)
        if existing is None:
            self._traces[thread_id] = {
                "thread_id": thread_id,
                "pr_url": pr_url,
                "mode": mode,
                "status": status,
                "created_at": _utc_now_iso(),
            }
            self._order.append(thread_id)
        else:
            existing["pr_url"] = pr_url
            existing["mode"] = mode
            existing["status"] = status

    async def add_span(self, span: TraceSpan) -> None:
        bucket = self._spans.setdefault(span.thread_id, [])
        for idx, existing in enumerate(bucket):
            if existing.span_id == span.span_id:
                bucket[idx] = span
                return
        bucket.append(span)

    async def list_traces(self, limit: int = 50) -> list[WorkflowTraceSummary]:
        if limit <= 0:
            return []
        newest_first = list(reversed(self._order))[:limit]
        summaries: list[WorkflowTraceSummary] = []
        for thread_id in newest_first:
            meta = self._traces[thread_id]
            spans = self._spans.get(thread_id, [])
            summaries.append(
                WorkflowTraceSummary(
                    **meta,
                    **compute_summary_fields(spans),
                    spans=[],
                )
            )
        return summaries

    async def get_trace(self, thread_id: str) -> WorkflowTraceSummary | None:
        meta = self._traces.get(thread_id)
        if meta is None:
            return None
        spans = sorted(
            self._spans.get(thread_id, []),
            key=lambda s: s.started_at,
        )
        return WorkflowTraceSummary(
            **meta,
            **compute_summary_fields(spans),
            spans=spans,
        )


def _row_to_span(row: tuple[Any, ...]) -> TraceSpan:
    return TraceSpan(
        span_id=row[0],
        thread_id=row[1],
        node=row[2],
        status=row[3],
        model=row[4],
        tier=row[5],
        prompt_version=row[6],
        input_tokens=int(row[7] or 0),
        output_tokens=int(row[8] or 0),
        cost_usd=float(row[9] or 0.0),
        baseline_strong_cost_usd=float(row[10] or 0.0),
        latency_ms=int(row[11] or 0),
        sandbox_exit_code=row[12],
        input_summary=row[13] or "",
        output_summary=row[14] or "",
        started_at=_to_iso_str(row[15]),
    )


class PostgresTraceStore:
    """PostgreSQL-backed TraceStore using workflow_traces and trace_spans tables."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def ensure_schema(self) -> None:
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(_SCHEMA_SQL)

    async def upsert_trace(
        self,
        thread_id: str,
        pr_url: str,
        mode: Literal["live", "replay"],
        status: str,
    ) -> None:
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO workflow_traces (thread_id, pr_url, mode, status)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (thread_id) DO UPDATE SET
                        pr_url = EXCLUDED.pr_url,
                        mode = EXCLUDED.mode,
                        status = EXCLUDED.status,
                        updated_at = NOW()
                    """,
                    (thread_id, pr_url, mode, status),
                )

    async def add_span(self, span: TraceSpan) -> None:
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO trace_spans (
                        span_id, thread_id, node, status, model, tier,
                        prompt_version, input_tokens, output_tokens, cost_usd,
                        baseline_strong_cost_usd, latency_ms, sandbox_exit_code,
                        input_summary, output_summary, started_at
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s,
                        %s, %s, %s
                    )
                    ON CONFLICT (span_id) DO UPDATE SET
                        node = EXCLUDED.node,
                        status = EXCLUDED.status,
                        model = EXCLUDED.model,
                        tier = EXCLUDED.tier,
                        prompt_version = EXCLUDED.prompt_version,
                        input_tokens = EXCLUDED.input_tokens,
                        output_tokens = EXCLUDED.output_tokens,
                        cost_usd = EXCLUDED.cost_usd,
                        baseline_strong_cost_usd = EXCLUDED.baseline_strong_cost_usd,
                        latency_ms = EXCLUDED.latency_ms,
                        sandbox_exit_code = EXCLUDED.sandbox_exit_code,
                        input_summary = EXCLUDED.input_summary,
                        output_summary = EXCLUDED.output_summary,
                        started_at = EXCLUDED.started_at
                    """,
                    (
                        span.span_id,
                        span.thread_id,
                        span.node,
                        span.status,
                        span.model,
                        span.tier,
                        span.prompt_version,
                        span.input_tokens,
                        span.output_tokens,
                        span.cost_usd,
                        span.baseline_strong_cost_usd,
                        span.latency_ms,
                        span.sandbox_exit_code,
                        span.input_summary,
                        span.output_summary,
                        span.started_at,
                    ),
                )

    async def list_traces(self, limit: int = 50) -> list[WorkflowTraceSummary]:
        if limit <= 0:
            return []
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT thread_id, pr_url, mode, status, created_at
                    FROM workflow_traces
                    ORDER BY created_at DESC
                    LIMIT %s
                    """,
                    (limit,),
                )
                trace_rows = await cur.fetchall()
                if not trace_rows:
                    return []
                thread_ids = [row[0] for row in trace_rows]
                await cur.execute(
                    """
                    SELECT span_id, thread_id, node, status, model, tier,
                           prompt_version, input_tokens, output_tokens, cost_usd,
                           baseline_strong_cost_usd, latency_ms, sandbox_exit_code,
                           input_summary, output_summary, started_at
                    FROM trace_spans
                    WHERE thread_id = ANY(%s)
                    ORDER BY started_at ASC
                    """,
                    (thread_ids,),
                )
                span_rows = await cur.fetchall()

        spans_by_thread: dict[str, list[TraceSpan]] = {}
        for row in span_rows:
            span = _row_to_span(row)
            spans_by_thread.setdefault(span.thread_id, []).append(span)

        summaries: list[WorkflowTraceSummary] = []
        for row in trace_rows:
            tid, pr_url, mode, status, created_at = row
            spans = spans_by_thread.get(tid, [])
            summaries.append(
                WorkflowTraceSummary(
                    thread_id=tid,
                    pr_url=pr_url,
                    mode=mode,
                    status=status,
                    created_at=_to_iso_str(created_at),
                    **compute_summary_fields(spans),
                    spans=[],
                )
            )
        return summaries

    async def get_trace(self, thread_id: str) -> WorkflowTraceSummary | None:
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT thread_id, pr_url, mode, status, created_at
                    FROM workflow_traces
                    WHERE thread_id = %s
                    """,
                    (thread_id,),
                )
                trace_row = await cur.fetchone()
                if trace_row is None:
                    return None
                await cur.execute(
                    """
                    SELECT span_id, thread_id, node, status, model, tier,
                           prompt_version, input_tokens, output_tokens, cost_usd,
                           baseline_strong_cost_usd, latency_ms, sandbox_exit_code,
                           input_summary, output_summary, started_at
                    FROM trace_spans
                    WHERE thread_id = %s
                    ORDER BY started_at ASC
                    """,
                    (thread_id,),
                )
                span_rows = await cur.fetchall()

        spans = [_row_to_span(row) for row in span_rows]
        tid, pr_url, mode, status, created_at = trace_row
        return WorkflowTraceSummary(
            thread_id=tid,
            pr_url=pr_url,
            mode=mode,
            status=status,
            created_at=_to_iso_str(created_at),
            **compute_summary_fields(spans),
            spans=spans,
        )


@asynccontextmanager
async def create_postgres_trace_store(
    database_url: str,
) -> AsyncIterator[PostgresTraceStore]:
    """Open a pooled PostgresTraceStore, ensure schema exists, and yield it."""
    pool = AsyncConnectionPool(
        conninfo=database_url,
        open=False,
        max_size=10,
        kwargs={"autocommit": True, "prepare_threshold": 0},
    )
    await pool.open()
    try:
        store = PostgresTraceStore(pool)
        await store.ensure_schema()
        yield store
    finally:
        await pool.close()
