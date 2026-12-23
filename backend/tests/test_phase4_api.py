import json

import httpx
import pytest

from app.github_client import PRData
from app.main import app
from app.observability.rate_limiter import MemoryRateLimiter
from app.observability.routes import get_trace_store
from app.observability.trace_store import MemoryTraceStore
from app.workflow.checkpointer import create_memory_checkpointer
from app.workflow.routes import (
    get_rate_limiter,
    get_workflow_checkpointer,
    get_workflow_fetcher,
    get_workflow_llm,
)


class DummyLLM:
    async def complete_json(self, system_prompt: str, user_prompt: str, tier: str = "strong") -> str:
        return "{}"


def _parse_sse(body: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in body.strip().split("\n\n"):
        if not block.strip():
            continue
        ev = "message"
        data_str = "{}"
        for line in block.splitlines():
            if line.startswith("event:"):
                ev = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_str = line[len("data:") :].strip()
        events.append((ev, json.loads(data_str)))
    return events


@pytest.mark.asyncio
async def test_replay_cases_list_and_unknown_case_404():
    saver = create_memory_checkpointer()
    store = MemoryTraceStore()
    app.dependency_overrides[get_workflow_checkpointer] = lambda: saver
    app.dependency_overrides[get_workflow_llm] = lambda: DummyLLM()
    app.dependency_overrides[get_trace_store] = lambda: store

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            r = await client.get("/api/replay/cases")
            assert r.status_code == 200
            cases = r.json()["cases"]
            ids = {c["id"] for c in cases}
            assert ids == {
                "sqli-auth-bypass",
                "none-deref-autoretry",
                "missing-dep-boto3",
                "clean-refactor-zero-fp",
            }

            r_missing = await client.post(
                "/api/replay/start",
                json={"case_id": "does-not-exist"},
            )
            assert r_missing.status_code == 404
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_replay_none_deref_autoretry_emits_spans_and_persists_trace():
    saver = create_memory_checkpointer()
    store = MemoryTraceStore()
    app.dependency_overrides[get_workflow_checkpointer] = lambda: saver
    app.dependency_overrides[get_workflow_llm] = lambda: DummyLLM()
    app.dependency_overrides[get_trace_store] = lambda: store

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            # 1. Start replay -> pauses at select_findings
            r_start = await client.post(
                "/api/replay/start",
                json={"case_id": "none-deref-autoretry"},
            )
            assert r_start.status_code == 200
            start_events = _parse_sse(r_start.text)
            thread_id = start_events[0][1]["thread_id"]
            start_spans = [d for ev, d in start_events if ev == "trace_span"]
            assert {s["node"] for s in start_spans} >= {
                "extract_context",
                "triage",
                "review_correctness",
                "review_security",
                "aggregate_findings",
            }
            assert start_events[-1][0] == "interrupt"
            bp1 = start_events[-1][1]
            assert bp1["breakpoint"] == "select_findings"
            finding_ids = [f["id"] for f in bp1["payload"]["findings"]]
            assert len(finding_ids) >= 1

            # 2. Resume Breakpoint 1 -> auto-retry fails attempt 1, passes attempt 2 -> BP2
            r_sel = await client.post(
                f"/api/replay/{thread_id}/resume",
                json={
                    "breakpoint": "select_findings",
                    "selected_finding_ids": finding_ids,
                    "action": "continue",
                },
            )
            assert r_sel.status_code == 200
            sel_events = _parse_sse(r_sel.text)
            sel_spans = [d for ev, d in sel_events if ev == "trace_span"]
            patch_spans = [s for s in sel_spans if s["node"] == "patcher"]
            sb_spans = [s for s in sel_spans if s["node"] == "sandbox_verify"]
            assert len(patch_spans) == 2
            assert len(sb_spans) == 2
            assert sel_events[-1][0] == "interrupt"
            assert sel_events[-1][1]["breakpoint"] == "approve_patch"
            assert sel_events[-1][1]["payload"]["sandbox_result"]["status"] == "passed"
            assert sel_events[-1][1]["payload"]["sandbox_result"]["attempts"] == 2

            # 3. Approve -> completes
            r_app = await client.post(
                f"/api/replay/{thread_id}/resume",
                json={"breakpoint": "approve_patch", "decision": "approve"},
            )
            assert r_app.status_code == 200
            app_events = _parse_sse(r_app.text)
            assert app_events[-1][0] == "complete"
            assert app_events[-1][1]["status"] == "approved"

            # 4. Trace list & detail APIs reflect full replay trace
            r_list = await client.get("/api/traces")
            assert r_list.status_code == 200
            traces = r_list.json()["traces"]
            assert len(traces) == 1
            assert traces[0]["thread_id"] == thread_id
            assert traces[0]["mode"] == "replay"
            assert traces[0]["status"] == "approved"
            assert traces[0]["span_count"] >= 9
            assert traces[0]["cost_savings_pct"] > 0

            r_detail = await client.get(f"/api/traces/{thread_id}")
            assert r_detail.status_code == 200
            detail = r_detail.json()
            assert len(detail["spans"]) == traces[0]["span_count"]
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_replay_clean_refactor_zero_fp():
    saver = create_memory_checkpointer()
    store = MemoryTraceStore()
    app.dependency_overrides[get_workflow_checkpointer] = lambda: saver
    app.dependency_overrides[get_workflow_llm] = lambda: DummyLLM()
    app.dependency_overrides[get_trace_store] = lambda: store

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            r = await client.post(
                "/api/replay/start",
                json={"case_id": "clean-refactor-zero-fp"},
            )
            assert r.status_code == 200
            events = _parse_sse(r.text)
            assert events[-1][0] == "complete"
            assert events[-1][1]["status"] == "completed_no_findings"
            assert events[-1][1]["state"]["deduped_findings"] == []
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_evals_latest_and_trace_404():
    store = MemoryTraceStore()
    app.dependency_overrides[get_trace_store] = lambda: store

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            r_eval = await client.get("/api/evals/latest")
            assert r_eval.status_code == 200
            report = r_eval.json()
            assert report["dataset_size"] == 25
            assert report["bug_cases"] == 20
            assert report["clean_cases"] == 5
            assert len(report["cases"]) == 25
            assert "finding_recall" in report["metrics"]
            assert "baseline_single_strong" in report["comparison"]
            assert "routed_multi_agent" in report["comparison"]

            r_404 = await client.get("/api/traces/does-not-exist")
            assert r_404.status_code == 404
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_rate_limiter_blocks_live_start_with_429_but_allows_replay():
    saver = create_memory_checkpointer()
    store = MemoryTraceStore()
    limiter = MemoryRateLimiter(daily_limit=1, max_concurrent=1, window_sec=3600)

    async def fake_fetcher(url: str) -> PRData:
        return PRData(
            owner="o",
            repo="r",
            number=1,
            title="Test",
            diff="",
        )

    app.dependency_overrides[get_workflow_checkpointer] = lambda: saver
    app.dependency_overrides[get_workflow_llm] = lambda: DummyLLM()
    app.dependency_overrides[get_trace_store] = lambda: store
    app.dependency_overrides[get_rate_limiter] = lambda: limiter
    app.dependency_overrides[get_workflow_fetcher] = lambda: fake_fetcher

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            # First live start allowed
            r1 = await client.post(
                "/api/workflows/start",
                json={"pr_url": "https://github.com/o/r/pull/1"},
            )
            assert r1.status_code == 200

            # Second live start hits daily limit -> 429 with Retry-After
            r2 = await client.post(
                "/api/workflows/start",
                json={"pr_url": "https://github.com/o/r/pull/1"},
            )
            assert r2.status_code == 429
            assert "retry-after" in {k.lower() for k in r2.headers.keys()}
            assert int(r2.headers["Retry-After"]) >= 1

            # Replay remains completely unblocked (exempt from rate limiting)
            r_replay = await client.post(
                "/api/replay/start",
                json={"case_id": "clean-refactor-zero-fp"},
            )
            assert r_replay.status_code == 200
            events = _parse_sse(r_replay.text)
            assert events[-1][0] == "complete"
    finally:
        app.dependency_overrides.clear()
