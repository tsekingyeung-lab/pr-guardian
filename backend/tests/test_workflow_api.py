import json

import httpx
import pytest

from app.github_client import PRData
from app.main import app
from app.workflow.checkpointer import create_memory_checkpointer
from app.workflow.graph import AgentHandlers, _default_handlers
from app.workflow.routes import (
    get_workflow_checkpointer,
    get_workflow_fetcher,
    get_workflow_handlers,
    get_workflow_llm,
    get_workspace_manager,
)
from app.workflow.state import (
    ASTContext,
    Finding,
    PatchProposal,
    SandboxResult,
    TriagePlan,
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


def _make_fake_handlers(patch_calls: list[dict]) -> AgentHandlers:
    async def triage(pr: PRData, llm):
        return TriagePlan(
            summary="Modifies auth helper",
            focus_files=["auth.py"],
            risk_areas=["input validation"],
        )

    async def review(pr: PRData, triage_plan: TriagePlan, role: str, llm):
        if role == "correctness":
            return [
                Finding(
                    id="correctness-1",
                    agent="correctness",
                    file_path="auth.py",
                    line=12,
                    severity="high",
                    title="Possible None dereference",
                    evidence="user.token.strip()",
                    explanation="user may be None",
                    suggestion="Guard with if user is None",
                )
            ]
        return []

    def dedup(findings: list[Finding]) -> list[Finding]:
        return findings

    async def patch(pr, selected, llm, previous_patch=None, human_feedback=None, revision=1):
        patch_calls.append(
            {
                "selected_ids": [f.id for f in selected],
                "previous_patch": previous_patch,
                "human_feedback": human_feedback,
                "revision": revision,
            }
        )
        return PatchProposal(
            unified_diff=f"--- a/auth.py\n+++ b/auth.py\n@@ -12 +12 @@\n+rev={revision}",
            explanation=f"Revision {revision}",
            addressed_finding_ids=[f.id for f in selected],
            revision=revision,
        )

    return AgentHandlers(triage=triage, review=review, deduplicate=dedup, patch=patch)


def test_default_handlers_resolve_agents_module():
    handlers = _default_handlers()
    assert callable(handlers.triage)
    assert callable(handlers.review)
    assert callable(handlers.deduplicate)
    assert callable(handlers.patch)
    assert callable(handlers.extract_context)
    assert callable(handlers.verify_sandbox)


@pytest.mark.asyncio
async def test_workflow_api_full_hitl_revision_and_approve_flow():
    saver = create_memory_checkpointer()
    patch_calls: list[dict] = []

    async def fake_fetcher(url: str) -> PRData:
        return PRData(
            owner="o",
            repo="r",
            number=7,
            title="Fix auth",
            diff="@@ -10,3 +10,3 @@\n+user.token.strip()",
            truncated=False,
        )

    app.dependency_overrides[get_workflow_checkpointer] = lambda: saver
    app.dependency_overrides[get_workflow_llm] = lambda: DummyLLM()
    app.dependency_overrides[get_workflow_fetcher] = lambda: fake_fetcher
    app.dependency_overrides[get_workflow_handlers] = lambda: _make_fake_handlers(patch_calls)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            # 1. Start workflow -> pauses at select_findings
            r_start = await client.post(
                "/api/workflows/start",
                json={"pr_url": "https://github.com/o/r/pull/7"},
            )
            assert r_start.status_code == 200
            start_events = _parse_sse(r_start.text)
            assert start_events[0][0] == "thread"
            thread_id = start_events[0][1]["thread_id"]
            assert start_events[-1][0] == "interrupt"
            assert start_events[-1][1]["breakpoint"] == "select_findings"

            # 2. Inspect state via GET
            r_get = await client.get(f"/api/workflows/{thread_id}")
            assert r_get.status_code == 200
            assert r_get.json()["interrupt"]["breakpoint"] == "select_findings"

            # 3. Wrong breakpoint returns 409 Conflict
            r_conflict = await client.post(
                f"/api/workflows/{thread_id}/resume",
                json={"breakpoint": "approve_patch", "decision": "approve"},
            )
            assert r_conflict.status_code == 409

            # 4. Resume Breakpoint 1 -> pauses at approve_patch rev 1
            r_sel = await client.post(
                f"/api/workflows/{thread_id}/resume",
                json={
                    "breakpoint": "select_findings",
                    "selected_finding_ids": ["correctness-1"],
                    "action": "continue",
                },
            )
            assert r_sel.status_code == 200
            sel_events = _parse_sse(r_sel.text)
            assert sel_events[-1][0] == "interrupt"
            assert sel_events[-1][1]["breakpoint"] == "approve_patch"
            assert sel_events[-1][1]["payload"]["revision"] == 1

            # 5. Reject with feedback -> loops to patcher rev 2
            r_rej = await client.post(
                f"/api/workflows/{thread_id}/resume",
                json={
                    "breakpoint": "approve_patch",
                    "decision": "reject",
                    "feedback": "Return 401 instead of raising",
                },
            )
            assert r_rej.status_code == 200
            rej_events = _parse_sse(r_rej.text)
            assert rej_events[-1][0] == "interrupt"
            assert rej_events[-1][1]["breakpoint"] == "approve_patch"
            assert rej_events[-1][1]["payload"]["revision"] == 2
            assert patch_calls[1]["human_feedback"] == "Return 401 instead of raising"

            # 6. Approve rev 2 -> completes
            r_app = await client.post(
                f"/api/workflows/{thread_id}/resume",
                json={"breakpoint": "approve_patch", "decision": "approve"},
            )
            assert r_app.status_code == 200
            app_events = _parse_sse(r_app.text)
            assert app_events[-1][0] == "complete"
            assert app_events[-1][1]["status"] == "approved"

            # 7. Resuming completed thread returns 409 Conflict
            r_done = await client.post(
                f"/api/workflows/{thread_id}/resume",
                json={"breakpoint": "approve_patch", "decision": "approve"},
            )
            assert r_done.status_code == 409
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_workflow_api_404_and_invalid_url():
    saver = create_memory_checkpointer()
    app.dependency_overrides[get_workflow_checkpointer] = lambda: saver
    app.dependency_overrides[get_workflow_llm] = lambda: DummyLLM()

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            r_get = await client.get("/api/workflows/does-not-exist")
            assert r_get.status_code == 404

            r_res = await client.post(
                "/api/workflows/does-not-exist/resume",
                json={"breakpoint": "select_findings", "selected_finding_ids": []},
            )
            assert r_res.status_code == 404

            r_bad = await client.post(
                "/api/workflows/start",
                json={"pr_url": "not-a-github-pr"},
            )
            assert r_bad.status_code == 200
            events = _parse_sse(r_bad.text)
            assert events[-1][0] == "error"
            assert "Invalid GitHub PR URL" in events[-1][1]["message"]
    finally:
        app.dependency_overrides.clear()


def test_extract_json_payload_preserves_embedded_triple_backticks():
    from app.workflow.state import extract_json_payload

    raw = '{"explanation": "Use:\\n```python\\nx = 1\\n```", "summary": "ok"}'
    parsed = json.loads(extract_json_payload(raw))
    assert parsed["summary"] == "ok"
    assert "```python" in parsed["explanation"]


@pytest.mark.asyncio
async def test_workflow_api_concurrent_resume_returns_409_and_hides_internal_errors():
    import asyncio

    saver = create_memory_checkpointer()
    gate = asyncio.Event()
    started = asyncio.Event()

    async def triage(pr: PRData, llm):
        return TriagePlan(summary="ok", focus_files=["a.py"], risk_areas=["logic"])

    async def review(pr: PRData, triage_plan: TriagePlan, role: str, llm):
        if role == "correctness":
            return [
                Finding(
                    id="correctness-1",
                    agent="correctness",
                    file_path="a.py",
                    line=1,
                    severity="high",
                    title="Bug",
                    evidence="x = 1",
                    explanation="exp",
                    suggestion="fix",
                )
            ]
        return []

    def dedup(findings: list[Finding]) -> list[Finding]:
        return findings

    async def slow_patch(pr, selected, llm, previous_patch=None, human_feedback=None, revision=1):
        started.set()
        await gate.wait()
        raise RuntimeError("SECRET_DB_PASSWORD_LEAK")

    async def fake_fetcher(url: str) -> PRData:
        return PRData(owner="o", repo="r", number=9, title="T", diff="@@ -1 +1 @@\n+x = 1")

    app.dependency_overrides[get_workflow_checkpointer] = lambda: saver
    app.dependency_overrides[get_workflow_llm] = lambda: DummyLLM()
    app.dependency_overrides[get_workflow_fetcher] = lambda: fake_fetcher
    app.dependency_overrides[get_workflow_handlers] = lambda: AgentHandlers(
        triage=triage, review=review, deduplicate=dedup, patch=slow_patch
    )

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            r_start = await client.post(
                "/api/workflows/start",
                json={"pr_url": "https://github.com/o/r/pull/9"},
            )
            thread_id = _parse_sse(r_start.text)[0][1]["thread_id"]

            async def first_resume():
                return await client.post(
                    f"/api/workflows/{thread_id}/resume",
                    json={
                        "breakpoint": "select_findings",
                        "selected_finding_ids": ["correctness-1"],
                        "action": "continue",
                    },
                )

            task1 = asyncio.create_task(first_resume())
            await started.wait()

            # Concurrent second resume while first is running -> 409 Conflict
            r_race = await client.post(
                f"/api/workflows/{thread_id}/resume",
                json={
                    "breakpoint": "select_findings",
                    "selected_finding_ids": ["correctness-1"],
                    "action": "continue",
                },
            )
            assert r_race.status_code == 409

            # Release first resume -> internal error must NOT leak raw exception text
            gate.set()
            r_err = await task1
            events = _parse_sse(r_err.text)
            assert events[-1][0] == "error"
            assert "SECRET_DB_PASSWORD_LEAK" not in events[-1][1]["message"]
            assert "internal error" in events[-1][1]["message"].lower()
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_workflow_api_emits_phase3_events_and_cleans_workspace_only_on_complete():
    class FakeWorkspaceManager:
        def __init__(self):
            self.cleaned: list[str] = []

        def cleanup(self, thread_id: str) -> None:
            self.cleaned.append(thread_id)

    saver = create_memory_checkpointer()
    fake_wm = FakeWorkspaceManager()
    patch_calls: list[dict] = []
    base = _make_fake_handlers(patch_calls)

    async def extract_context(thread_id: str, pr: PRData):
        return f"/tmp/{thread_id}", ASTContext(total_chars=42)

    async def verify_sandbox(thread_id: str, pr: PRData, patch: PatchProposal, ast_context):
        return SandboxResult(status="passed", attempts=1, message="All checks passed")

    handlers = AgentHandlers(
        triage=base.triage,
        review=base.review,
        deduplicate=base.deduplicate,
        patch=base.patch,
        extract_context=extract_context,
        verify_sandbox=verify_sandbox,
    )

    async def fake_fetcher(url: str) -> PRData:
        return PRData(owner="o", repo="r", number=12, title="Phase 3 PR", diff="@@ -1 +1 @@\n+user.token.strip()")

    app.dependency_overrides[get_workflow_checkpointer] = lambda: saver
    app.dependency_overrides[get_workflow_llm] = lambda: DummyLLM()
    app.dependency_overrides[get_workflow_fetcher] = lambda: fake_fetcher
    app.dependency_overrides[get_workflow_handlers] = lambda: handlers
    app.dependency_overrides[get_workspace_manager] = lambda: fake_wm

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            r_start = await client.post(
                "/api/workflows/start",
                json={"pr_url": "https://github.com/o/r/pull/12"},
            )
            events = _parse_sse(r_start.text)
            thread_id = events[0][1]["thread_id"]
            node_events = {d["node"]: d for ev, d in events if ev == "node"}
            assert node_events["extract_context"]["status"] == "context_extracted"
            assert events[-1][0] == "interrupt"
            assert events[-1][1]["payload"]["ast_context"]["total_chars"] == 42
            assert fake_wm.cleaned == []

            r_sel = await client.post(
                f"/api/workflows/{thread_id}/resume",
                json={
                    "breakpoint": "select_findings",
                    "selected_finding_ids": ["correctness-1"],
                    "action": "continue",
                },
            )
            sel_events = _parse_sse(r_sel.text)
            sel_nodes = {d["node"]: d for ev, d in sel_events if ev == "node"}
            assert sel_nodes["sandbox_verify"]["status"] == "sandbox_verified"
            assert sel_events[-1][0] == "interrupt"
            assert sel_events[-1][1]["payload"]["sandbox_result"]["status"] == "passed"
            assert fake_wm.cleaned == []

            r_app = await client.post(
                f"/api/workflows/{thread_id}/resume",
                json={"breakpoint": "approve_patch", "decision": "approve"},
            )
            app_events = _parse_sse(r_app.text)
            assert app_events[-1][0] == "complete"
            assert app_events[-1][1]["state"]["sandbox_result"]["status"] == "passed"
            assert fake_wm.cleaned == [thread_id]
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_workflow_api_cleans_workspace_on_start_error_after_clone():
    class FakeWorkspaceManager:
        def __init__(self):
            self.cleaned: list[str] = []

        def cleanup(self, thread_id: str) -> None:
            self.cleaned.append(thread_id)

    saver = create_memory_checkpointer()
    fake_wm = FakeWorkspaceManager()
    base = _make_fake_handlers([])

    async def extract_context(thread_id: str, pr: PRData):
        return f"/tmp/{thread_id}", ASTContext(total_chars=10)

    async def failing_triage(pr: PRData, llm):
        raise RuntimeError("boom in triage")

    handlers = AgentHandlers(
        triage=failing_triage,
        review=base.review,
        deduplicate=base.deduplicate,
        patch=base.patch,
        extract_context=extract_context,
    )

    async def fake_fetcher(url: str) -> PRData:
        return PRData(
            owner="o",
            repo="r",
            number=13,
            title="Fail after clone",
            diff="@@ -1 +1 @@\n+x = 1",
        )

    app.dependency_overrides[get_workflow_checkpointer] = lambda: saver
    app.dependency_overrides[get_workflow_llm] = lambda: DummyLLM()
    app.dependency_overrides[get_workflow_fetcher] = lambda: fake_fetcher
    app.dependency_overrides[get_workflow_handlers] = lambda: handlers
    app.dependency_overrides[get_workspace_manager] = lambda: fake_wm

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            r_start = await client.post(
                "/api/workflows/start",
                json={"pr_url": "https://github.com/o/r/pull/13"},
            )
            events = _parse_sse(r_start.text)
            thread_id = events[0][1]["thread_id"]
            assert events[-1][0] == "error"
            assert "boom in triage" not in events[-1][1]["message"]
            assert fake_wm.cleaned == [thread_id]
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_app_lifespan_calls_cleanup_stale_on_startup(monkeypatch):
    from unittest.mock import MagicMock

    import app.main as main_mod

    fake_wm = MagicMock()
    monkeypatch.setattr(main_mod, "WorkspaceManager", lambda: fake_wm)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    async with main_mod.lifespan(app):
        assert app.state.workspace_manager is fake_wm
        fake_wm.cleanup_stale.assert_called_once_with()
