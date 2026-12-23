from contextlib import asynccontextmanager
from typing import Any, Literal
from unittest.mock import AsyncMock, patch

import pytest
from langgraph.types import Command

from app.github_client import PRData
from app.workflow.checkpointer import (
    create_memory_checkpointer,
    create_postgres_checkpointer,
)
from app.workflow.graph import AgentHandlers, build_pr_graph
from app.workflow.state import (
    ASTContext,
    ASTSymbolContext,
    Finding,
    MAX_PATCH_REVISIONS,
    MAX_SANDBOX_RETRIES,
    PatchProposal,
    SandboxResult,
    TriagePlan,
)


class FakeLLM:
    async def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        tier: Literal["fast", "strong"] = "strong",
    ) -> str:
        return "{}"


def _sample_pr(diff: str = "@@ -1,1 +1,2 @@\n+print('hi')\n") -> PRData:
    return PRData(
        owner="octocat",
        repo="hello-world",
        number=42,
        title="Add greeting",
        diff=diff,
    )


def _sample_findings(role: Literal["correctness", "security"]) -> list[Finding]:
    if role == "correctness":
        return [
            Finding(
                id="c-1",
                agent="correctness",
                file_path="app.py",
                line=2,
                severity="high",
                title="Unhandled None value",
                evidence="x.foo()",
                explanation="x may be None.",
                suggestion="Guard against None.",
            )
        ]
    return [
        Finding(
            id="s-1",
            agent="security",
            file_path="auth.py",
            line=10,
            severity="high",
            title="Missing input validation",
            evidence="eval(user_input)",
            explanation="Allows code execution.",
            suggestion="Remove eval.",
        )
    ]


def _make_handlers(
    *,
    findings_by_role: dict[str, list[Finding]] | None = None,
    record: dict[str, Any] | None = None,
) -> AgentHandlers:
    rec = record if record is not None else {}
    rec.setdefault("triage_calls", 0)
    rec.setdefault("review_roles", [])
    rec.setdefault("dedupe_calls", 0)
    rec.setdefault("patch_calls", [])

    async def triage(pr: PRData, llm: Any) -> TriagePlan:
        rec["triage_calls"] += 1
        return TriagePlan(
            summary=f"Triage for {pr.owner}/{pr.repo}#{pr.number}",
            focus_files=["app.py", "auth.py"],
            risk_areas=["correctness", "security"],
        )

    async def review(
        pr: PRData,
        triage_plan: TriagePlan,
        role: Literal["correctness", "security"],
        llm: Any,
    ) -> list[Finding]:
        rec["review_roles"].append(role)
        if findings_by_role is not None:
            return list(findings_by_role.get(role, []))
        return _sample_findings(role)

    def deduplicate(findings: list[Finding]) -> list[Finding]:
        rec["dedupe_calls"] += 1
        return findings

    async def patch_fn(
        pr: PRData,
        selected_findings: list[Finding],
        llm: Any,
        previous_patch: PatchProposal | None = None,
        human_feedback: str | None = None,
        revision: int = 1,
    ) -> PatchProposal:
        rec["patch_calls"].append(
            {
                "selected_ids": [f.id for f in selected_findings],
                "previous_patch": previous_patch,
                "human_feedback": human_feedback,
                "revision": revision,
            }
        )
        return PatchProposal(
            unified_diff=f"--- a/app.py\n+++ b/app.py\n# rev {revision}\n",
            explanation=f"Patch revision {revision}",
            addressed_finding_ids=[f.id for f in selected_findings],
            revision=revision,
        )

    return AgentHandlers(
        triage=triage,
        review=review,
        deduplicate=deduplicate,
        patch=patch_fn,
    )


def _initial_state(pr: PRData, thread_id: str = "t-1") -> dict[str, Any]:
    return {
        "thread_id": thread_id,
        "pr_url": f"https://github.com/{pr.owner}/{pr.repo}/pull/{pr.number}",
        "pr_data": pr.model_dump(),
        "raw_findings": [],
        "patch_revision": 0,
    }


def _config(thread_id: str = "t-1") -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id}}


async def test_happy_path_two_breakpoints_and_approve():
    rec: dict[str, Any] = {}
    graph = build_pr_graph(
        FakeLLM(),
        create_memory_checkpointer(),
        handlers=_make_handlers(record=rec),
    )
    cfg = _config("happy")
    pr = _sample_pr()

    out1 = await graph.ainvoke(_initial_state(pr, "happy"), config=cfg)
    assert "__interrupt__" in out1
    bp1 = out1["__interrupt__"][0].value
    assert bp1["breakpoint"] == "select_findings"
    assert bp1["triage"]["focus_files"] == ["app.py", "auth.py"]
    assert {f["id"] for f in bp1["findings"]} == {"c-1", "s-1"}
    assert set(rec["review_roles"]) == {"correctness", "security"}
    assert rec["triage_calls"] == 1
    assert rec["dedupe_calls"] == 1

    # Include an invalid ID and duplicate ID to verify filtering + unique order preservation.
    out2 = await graph.ainvoke(
        Command(resume={"selected_finding_ids": ["s-1", "does-not-exist", "s-1", "c-1"]}),
        config=cfg,
    )
    assert "__interrupt__" in out2
    bp2 = out2["__interrupt__"][0].value
    assert bp2["breakpoint"] == "approve_patch"
    assert bp2["revision"] == 1
    assert bp2["max_revisions"] == MAX_PATCH_REVISIONS
    assert bp2["patch"]["addressed_finding_ids"] == ["s-1", "c-1"]
    assert rec["patch_calls"][0]["selected_ids"] == ["s-1", "c-1"]
    assert rec["patch_calls"][0]["previous_patch"] is None
    assert rec["patch_calls"][0]["human_feedback"] is None
    assert rec["patch_calls"][0]["revision"] == 1

    out3 = await graph.ainvoke(Command(resume={"decision": "approve"}), config=cfg)
    assert "__interrupt__" not in out3
    assert out3["decision"] == "approve"
    assert out3["status"] == "approved"
    assert out3["selected_finding_ids"] == ["s-1", "c-1"]


async def test_reject_with_feedback_loops_to_patcher_then_approves():
    rec: dict[str, Any] = {}
    graph = build_pr_graph(
        FakeLLM(),
        create_memory_checkpointer(),
        handlers=_make_handlers(record=rec),
    )
    cfg = _config("feedback")
    await graph.ainvoke(_initial_state(_sample_pr(), "feedback"), config=cfg)

    out2 = await graph.ainvoke(
        Command(resume={"selected_finding_ids": ["c-1"]}),
        config=cfg,
    )
    assert out2["__interrupt__"][0].value["revision"] == 1

    out3 = await graph.ainvoke(
        Command(resume={"decision": "reject", "feedback": "Keep helper pure."}),
        config=cfg,
    )
    assert "__interrupt__" in out3
    bp2_rev2 = out3["__interrupt__"][0].value
    assert bp2_rev2["breakpoint"] == "approve_patch"
    assert bp2_rev2["revision"] == 2
    assert len(rec["patch_calls"]) == 2
    second_call = rec["patch_calls"][1]
    assert second_call["revision"] == 2
    assert second_call["human_feedback"] == "Keep helper pure."
    assert second_call["previous_patch"] is not None
    assert second_call["previous_patch"].revision == 1
    assert out3["human_feedback"] is None

    out4 = await graph.ainvoke(Command(resume={"decision": "approve"}), config=cfg)
    assert "__interrupt__" not in out4
    assert out4["decision"] == "approve"
    assert out4["status"] == "approved"
    assert out4["patch_revision"] == 2


async def test_max_revisions_cap_stops_loop():
    rec: dict[str, Any] = {}
    graph = build_pr_graph(
        FakeLLM(),
        create_memory_checkpointer(),
        handlers=_make_handlers(record=rec),
    )
    cfg = _config("max-rev")
    await graph.ainvoke(_initial_state(_sample_pr(), "max-rev"), config=cfg)
    out = await graph.ainvoke(
        Command(resume={"selected_finding_ids": ["c-1"]}),
        config=cfg,
    )

    for expected_rev in range(1, MAX_PATCH_REVISIONS):
        assert out["__interrupt__"][0].value["revision"] == expected_rev
        out = await graph.ainvoke(
            Command(resume={"decision": "reject", "feedback": f"fix {expected_rev}"}),
            config=cfg,
        )

    assert out["__interrupt__"][0].value["revision"] == MAX_PATCH_REVISIONS
    final = await graph.ainvoke(
        Command(resume={"decision": "reject", "feedback": "still bad"}),
        config=cfg,
    )
    assert "__interrupt__" not in final
    assert final["decision"] == "reject"
    assert final["status"] == "max_revisions_reached"
    assert final["patch_revision"] == MAX_PATCH_REVISIONS
    assert len(rec["patch_calls"]) == MAX_PATCH_REVISIONS


async def test_abort_at_breakpoint_1():
    rec: dict[str, Any] = {}
    graph = build_pr_graph(
        FakeLLM(),
        create_memory_checkpointer(),
        handlers=_make_handlers(record=rec),
    )
    cfg = _config("abort-1")
    await graph.ainvoke(_initial_state(_sample_pr(), "abort-1"), config=cfg)

    out = await graph.ainvoke(Command(resume={"action": "abort"}), config=cfg)
    assert "__interrupt__" not in out
    assert out["decision"] == "abort"
    assert out["status"] == "aborted"
    assert rec["patch_calls"] == []


async def test_empty_selection_at_breakpoint_1_completes_no_fixes():
    rec: dict[str, Any] = {}
    graph = build_pr_graph(
        FakeLLM(),
        create_memory_checkpointer(),
        handlers=_make_handlers(record=rec),
    )
    cfg = _config("empty-select")
    await graph.ainvoke(_initial_state(_sample_pr(), "empty-select"), config=cfg)

    out = await graph.ainvoke(
        Command(resume={"selected_finding_ids": ["nonexistent"]}),
        config=cfg,
    )
    assert "__interrupt__" not in out
    assert out["selected_finding_ids"] == []
    assert out["status"] == "completed_no_fixes"
    assert rec["patch_calls"] == []


async def test_abort_at_breakpoint_2():
    rec: dict[str, Any] = {}
    graph = build_pr_graph(
        FakeLLM(),
        create_memory_checkpointer(),
        handlers=_make_handlers(record=rec),
    )
    cfg = _config("abort-2")
    await graph.ainvoke(_initial_state(_sample_pr(), "abort-2"), config=cfg)
    await graph.ainvoke(
        Command(resume={"selected_finding_ids": ["s-1"]}),
        config=cfg,
    )

    out = await graph.ainvoke(Command(resume={"decision": "abort"}), config=cfg)
    assert "__interrupt__" not in out
    assert out["decision"] == "abort"
    assert out["status"] == "aborted"
    assert len(rec["patch_calls"]) == 1


async def test_zero_findings_short_circuits_both_breakpoints():
    rec: dict[str, Any] = {}
    graph = build_pr_graph(
        FakeLLM(),
        create_memory_checkpointer(),
        handlers=_make_handlers(
            findings_by_role={"correctness": [], "security": []},
            record=rec,
        ),
    )
    cfg = _config("no-findings")
    out = await graph.ainvoke(_initial_state(_sample_pr(), "no-findings"), config=cfg)
    assert "__interrupt__" not in out
    assert out["deduped_findings"] == []
    assert out["status"] == "completed_no_findings"
    assert set(rec["review_roles"]) == {"correctness", "security"}
    assert rec["patch_calls"] == []


@pytest.mark.parametrize(
    "diff",
    [
        "",
        "   \n\t  ",
        "diff --git a/logo.png b/logo.png\nBinary files a/logo.png and b/logo.png differ\n",
    ],
)
async def test_non_reviewable_diff_short_circuits_triage_and_reviewers(diff: str):
    rec: dict[str, Any] = {}
    graph = build_pr_graph(
        FakeLLM(),
        create_memory_checkpointer(),
        handlers=_make_handlers(record=rec),
    )
    cfg = _config(f"non-reviewable-{hash(diff)}")
    out = await graph.ainvoke(_initial_state(_sample_pr(diff=diff)), config=cfg)
    assert "__interrupt__" not in out
    assert out["deduped_findings"] == []
    assert out["status"] == "completed_no_findings"
    assert rec["triage_calls"] == 0
    assert rec["review_roles"] == []
    assert rec["dedupe_calls"] == 0
    assert rec["patch_calls"] == []


async def test_create_postgres_checkpointer_uses_pool_and_calls_setup():
    fake_pool = AsyncMock()
    fake_saver = AsyncMock()

    with (
        patch("app.workflow.checkpointer.AsyncConnectionPool", return_value=fake_pool) as mock_pool_cls,
        patch("app.workflow.checkpointer.AsyncPostgresSaver", return_value=fake_saver) as mock_saver_cls,
    ):
        async with create_postgres_checkpointer("postgresql://user:pass@localhost/db") as saver:
            assert saver is fake_saver
            mock_pool_cls.assert_called_once()
            assert mock_pool_cls.call_args.kwargs["conninfo"] == "postgresql://user:pass@localhost/db"
            mock_saver_cls.assert_called_once_with(fake_pool)
            fake_pool.open.assert_awaited_once()
            fake_saver.setup.assert_awaited_once()
        fake_pool.close.assert_awaited_once()


async def test_extract_context_feeds_ast_into_breakpoint1_and_agents():
    seen_ast: dict[str, ASTContext | None] = {}
    sample_ctx = ASTContext(
        modified_symbols=[
            ASTSymbolContext(
                file_path="app.py",
                symbol_name="greet",
                kind="function",
                start_line=1,
                end_line=2,
                source="def greet():\n    return 'hi'",
            )
        ],
        total_chars=28,
    )

    async def extract_context(thread_id: str, pr: PRData):
        return f"/tmp/{thread_id}", sample_ctx

    async def triage(pr: PRData, llm: Any, ast_context: ASTContext | None = None):
        seen_ast["triage"] = ast_context
        return TriagePlan(summary="ok", focus_files=["app.py"], risk_areas=["logic"])

    async def review(
        pr: PRData,
        triage_plan: TriagePlan,
        role: Literal["correctness", "security"],
        llm: Any,
        ast_context: ASTContext | None = None,
    ):
        seen_ast[f"review_{role}"] = ast_context
        return _sample_findings(role)

    async def patch_fn(
        pr: PRData,
        selected_findings: list[Finding],
        llm: Any,
        previous_patch: PatchProposal | None = None,
        human_feedback: str | None = None,
        revision: int = 1,
        ast_context: ASTContext | None = None,
        sandbox_error_log: str | None = None,
    ):
        seen_ast["patch"] = ast_context
        return PatchProposal(
            unified_diff="--- a/app.py\n+++ b/app.py\n",
            explanation="fix",
            addressed_finding_ids=[f.id for f in selected_findings],
            revision=revision,
        )

    async def verify_sandbox(thread_id, pr, patch, ast_context):
        return SandboxResult(status="passed", attempts=1, message="OK")

    graph = build_pr_graph(
        FakeLLM(),
        create_memory_checkpointer(),
        handlers=AgentHandlers(
            triage=triage,
            review=review,
            deduplicate=lambda fs: fs,
            patch=patch_fn,
            extract_context=extract_context,
            verify_sandbox=verify_sandbox,
        ),
    )
    cfg = _config("ctx-flow")
    out1 = await graph.ainvoke(_initial_state(_sample_pr(), "ctx-flow"), config=cfg)
    bp1 = out1["__interrupt__"][0].value
    assert bp1["ast_context"]["modified_symbols"][0]["symbol_name"] == "greet"
    assert out1["workspace_path"] == "/tmp/ctx-flow"
    assert seen_ast["triage"] == sample_ctx
    assert seen_ast["review_correctness"] == sample_ctx
    assert seen_ast["review_security"] == sample_ctx

    out2 = await graph.ainvoke(
        Command(resume={"selected_finding_ids": ["c-1"]}), config=cfg
    )
    bp2 = out2["__interrupt__"][0].value
    assert seen_ast["patch"] == sample_ctx
    assert bp2["sandbox_result"]["status"] == "passed"
    assert bp2["sandbox_result"]["attempts"] == 1


async def test_sandbox_verify_auto_retry_preserves_human_patch_revision():
    patch_calls: list[dict[str, Any]] = []
    sb_calls = 0

    async def patch_fn(
        pr,
        selected_findings,
        llm,
        previous_patch=None,
        human_feedback=None,
        revision=1,
        ast_context=None,
        sandbox_error_log=None,
    ):
        patch_calls.append(
            {
                "revision": revision,
                "sandbox_error_log": sandbox_error_log,
                "human_feedback": human_feedback,
            }
        )
        return PatchProposal(
            unified_diff=f"--- a/app.py\n+++ b/app.py\n# attempt {len(patch_calls)}\n",
            explanation="fix",
            addressed_finding_ids=[f.id for f in selected_findings],
            revision=revision,
        )

    async def verify_sandbox(thread_id, pr, patch, ast_context):
        nonlocal sb_calls
        sb_calls += 1
        if sb_calls == 1:
            return SandboxResult(
                status="failed",
                attempts=1,
                logs="FAILED test_app.py::test_greet - AssertionError",
                message="pytest failed",
            )
        return SandboxResult(status="passed", attempts=1, logs="1 passed", message="OK")

    base = _make_handlers()
    handlers = AgentHandlers(
        triage=base.triage,
        review=base.review,
        deduplicate=base.deduplicate,
        patch=patch_fn,
        verify_sandbox=verify_sandbox,
    )
    graph = build_pr_graph(FakeLLM(), create_memory_checkpointer(), handlers=handlers)
    cfg = _config("sb-retry")
    await graph.ainvoke(_initial_state(_sample_pr(), "sb-retry"), config=cfg)
    out2 = await graph.ainvoke(
        Command(resume={"selected_finding_ids": ["c-1"]}), config=cfg
    )
    bp2 = out2["__interrupt__"][0].value
    assert sb_calls == 2
    assert len(patch_calls) == 2
    assert patch_calls[0]["revision"] == 1
    assert patch_calls[0]["sandbox_error_log"] is None
    assert patch_calls[1]["revision"] == 1
    assert "AssertionError" in patch_calls[1]["sandbox_error_log"]
    assert bp2["revision"] == 1
    assert bp2["sandbox_result"]["status"] == "passed"
    assert bp2["sandbox_result"]["attempts"] == 2

    # Human reject resets sandbox_retries and increments human patch_revision to 2.
    out3 = await graph.ainvoke(
        Command(resume={"decision": "reject", "feedback": "Simplify."}), config=cfg
    )
    bp2_rev2 = out3["__interrupt__"][0].value
    assert bp2_rev2["revision"] == 2
    assert bp2_rev2["sandbox_result"]["attempts"] == 1
    assert patch_calls[2]["human_feedback"] == "Simplify."


async def test_sandbox_verify_hits_max_retries_cap_and_surfaces_failure():
    sb_calls = 0

    async def verify_sandbox(thread_id, pr, patch, ast_context):
        nonlocal sb_calls
        sb_calls += 1
        return SandboxResult(
            status="failed",
            attempts=1,
            logs=f"error attempt {sb_calls}",
            message="failed",
        )

    base = _make_handlers()
    handlers = AgentHandlers(
        triage=base.triage,
        review=base.review,
        deduplicate=base.deduplicate,
        patch=base.patch,
        verify_sandbox=verify_sandbox,
    )
    graph = build_pr_graph(FakeLLM(), create_memory_checkpointer(), handlers=handlers)
    cfg = _config("sb-cap")
    await graph.ainvoke(_initial_state(_sample_pr(), "sb-cap"), config=cfg)
    out = await graph.ainvoke(
        Command(resume={"selected_finding_ids": ["c-1"]}), config=cfg
    )
    bp2 = out["__interrupt__"][0].value
    assert sb_calls == MAX_SANDBOX_RETRIES + 1
    assert bp2["revision"] == 1
    assert bp2["sandbox_result"]["status"] == "failed"
    assert bp2["sandbox_result"]["attempts"] == MAX_SANDBOX_RETRIES + 1
    assert f"error attempt {MAX_SANDBOX_RETRIES + 1}" in bp2["sandbox_result"]["logs"]


@pytest.mark.parametrize(
    ("sb_status", "expected_attempts"),
    [
        ("sandbox_unavailable", 0),
        ("passed_no_tests", 1),
        ("missing_dependency", 1),
    ],
)
async def test_sandbox_terminal_statuses_skip_retry(sb_status: str, expected_attempts: int):
    sb_calls = 0

    async def verify_sandbox(thread_id, pr, patch, ast_context):
        nonlocal sb_calls
        sb_calls += 1
        return SandboxResult(
            status=sb_status,  # type: ignore[arg-type]
            attempts=0 if sb_status == "sandbox_unavailable" else 1,
            missing_module="boto3" if sb_status == "missing_dependency" else None,
            message=sb_status,
        )

    base = _make_handlers()
    handlers = AgentHandlers(
        triage=base.triage,
        review=base.review,
        deduplicate=base.deduplicate,
        patch=base.patch,
        verify_sandbox=verify_sandbox,
    )
    graph = build_pr_graph(FakeLLM(), create_memory_checkpointer(), handlers=handlers)
    cfg = _config(f"sb-{sb_status}")
    await graph.ainvoke(_initial_state(_sample_pr(), f"sb-{sb_status}"), config=cfg)
    out = await graph.ainvoke(
        Command(resume={"selected_finding_ids": ["c-1"]}), config=cfg
    )
    bp2 = out["__interrupt__"][0].value
    assert sb_calls == 1
    assert bp2["sandbox_result"]["status"] == sb_status
    assert bp2["sandbox_result"]["attempts"] == expected_attempts
