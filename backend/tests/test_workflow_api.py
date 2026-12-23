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
)
from app.workflow.state import Finding, PatchProposal, TriagePlan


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
