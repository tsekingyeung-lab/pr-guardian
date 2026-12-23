import json

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.replay.engine import (
    build_replay_handlers,
    get_replay_case,
    get_replay_span_meta,
    list_replay_cases,
)
from app.replay.fixtures import REPLAY_FIXTURES
from app.workflow.agents import (
    _evidence_matches_diff,
    _extract_diff_files,
    run_reviewer_agent,
)
from app.workflow.graph import build_pr_graph


class _FailIfCalledLLM:
    async def complete_json(self, system_prompt: str, user_prompt: str, tier: str = "strong") -> str:
        raise AssertionError("Replay mode must not invoke an external LLM.")


class _StaticLLM:
    def __init__(self, payload: dict):
        self._payload = json.dumps(payload)

    async def complete_json(self, system_prompt: str, user_prompt: str, tier: str = "strong") -> str:
        return self._payload


def test_replay_cases_metadata_and_lookup():
    cases = list_replay_cases()
    ids = [c.id for c in cases]
    assert ids == [
        "sqli-auth-bypass",
        "none-deref-autoretry",
        "missing-dep-boto3",
        "clean-refactor-zero-fp",
    ]
    for cid in ids:
        assert get_replay_case(cid).id == cid
    with pytest.raises(KeyError):
        get_replay_case("nonexistent-case")


async def test_all_fixture_findings_pass_evidence_gate():
    for case_id, fixture in REPLAY_FIXTURES.items():
        diff_files = _extract_diff_files(fixture.pr.diff)
        diff_lines = {
            line.lstrip("+- \t").strip()
            for line in fixture.pr.diff.splitlines()
            if line.lstrip("+- \t").strip()
        }
        for role, findings in (
            ("correctness", fixture.correctness_findings),
            ("security", fixture.security_findings),
        ):
            for finding in findings:
                assert finding.file_path in diff_files, f"{case_id}: {finding.file_path}"
                assert _evidence_matches_diff(finding.evidence, diff_lines, fixture.pr.diff), (
                    f"{case_id}: evidence not in diff"
                )
            # Also verify through the real run_reviewer_agent Evidence Gate.
            llm = _StaticLLM(
                {
                    "findings": [
                        {
                            "file_path": f.file_path,
                            "line": f.line,
                            "severity": f.severity,
                            "title": f.title,
                            "evidence": f.evidence,
                            "explanation": f.explanation,
                            "suggestion": f.suggestion,
                        }
                        for f in findings
                    ]
                }
            )
            grounded = await run_reviewer_agent(fixture.pr, fixture.triage, role, llm)
            assert len(grounded) == len(findings), f"{case_id}/{role} dropped by Evidence Gate"


async def test_sqli_auth_bypass_replay_end_to_end():
    meta, pr, handlers, span_meta = build_replay_handlers("sqli-auth-bypass")
    assert meta.expected_outcome == "sandbox_passed"
    assert span_meta["review_security"]["tier"] == "strong"
    assert span_meta["review_correctness"]["tier"] == "strong"  # sql/execute keyword
    assert span_meta["sandbox_verify"]["sandbox_exit_code"] == 0

    graph = build_pr_graph(_FailIfCalledLLM(), MemorySaver(), handlers=handlers)
    cfg = {"configurable": {"thread_id": "replay-sqli"}}

    res1 = await graph.ainvoke(
        {"thread_id": "replay-sqli", "pr_url": meta.pr_url, "pr_data": pr.model_dump()},
        config=cfg,
    )
    assert res1["__interrupt__"][0].value["breakpoint"] == "select_findings"
    finding_ids = [f["id"] for f in res1["deduped_findings"]]
    assert finding_ids == ["security-1"]

    res2 = await graph.ainvoke(
        Command(resume={"action": "continue", "selected_finding_ids": finding_ids}),
        config=cfg,
    )
    assert res2["__interrupt__"][0].value["breakpoint"] == "approve_patch"
    assert res2["sandbox_result"]["status"] == "passed"
    assert res2["sandbox_result"]["attempts"] == 1
    assert res2["patch_revision"] == 1

    res3 = await graph.ainvoke(Command(resume={"decision": "approve"}), config=cfg)
    assert res3["status"] == "approved"


async def test_none_deref_autoretry_loop_passes_on_attempt_2():
    meta, pr, handlers, span_meta = build_replay_handlers("none-deref-autoretry")
    assert meta.expected_outcome == "sandbox_passed_after_retry"
    assert span_meta["sandbox_verify"]["sandbox_exit_code"] == 1
    assert span_meta["sandbox_verify_retry_1"]["sandbox_exit_code"] == 0
    assert get_replay_span_meta("none-deref-autoretry", "sandbox_verify", attempt=2)["sandbox_exit_code"] == 0

    graph = build_pr_graph(_FailIfCalledLLM(), MemorySaver(), handlers=handlers)
    cfg = {"configurable": {"thread_id": "replay-autoretry"}}

    res1 = await graph.ainvoke(
        {"thread_id": "replay-autoretry", "pr_url": meta.pr_url, "pr_data": pr.model_dump()},
        config=cfg,
    )
    finding_ids = [f["id"] for f in res1["deduped_findings"]]
    assert finding_ids == ["correctness-1"]

    res2 = await graph.ainvoke(
        Command(resume={"action": "continue", "selected_finding_ids": finding_ids}),
        config=cfg,
    )
    assert res2["__interrupt__"][0].value["breakpoint"] == "approve_patch"
    assert res2["sandbox_result"]["status"] == "passed"
    assert res2["sandbox_result"]["attempts"] == 2
    assert res2["sandbox_retries"] == 1
    # Auto-retry must not consume a human revision.
    assert res2["patch_revision"] == 1
    assert "subtotal.quantize" in res2["patch"]["unified_diff"]

    res3 = await graph.ainvoke(Command(resume={"decision": "approve"}), config=cfg)
    assert res3["status"] == "approved"


async def test_missing_dep_boto3_replay_reports_missing_dependency():
    meta, pr, handlers, _ = build_replay_handlers("missing-dep-boto3")
    assert meta.expected_outcome == "missing_dependency"

    graph = build_pr_graph(_FailIfCalledLLM(), MemorySaver(), handlers=handlers)
    cfg = {"configurable": {"thread_id": "replay-boto3"}}

    res1 = await graph.ainvoke(
        {"thread_id": "replay-boto3", "pr_url": meta.pr_url, "pr_data": pr.model_dump()},
        config=cfg,
    )
    finding_ids = [f["id"] for f in res1["deduped_findings"]]
    assert finding_ids == ["security-1"]

    res2 = await graph.ainvoke(
        Command(resume={"action": "continue", "selected_finding_ids": finding_ids}),
        config=cfg,
    )
    assert res2["__interrupt__"][0].value["breakpoint"] == "approve_patch"
    assert res2["sandbox_result"]["status"] == "missing_dependency"
    assert res2["sandbox_result"]["missing_module"] == "boto3"

    res3 = await graph.ainvoke(Command(resume={"decision": "approve"}), config=cfg)
    assert res3["status"] == "approved"


async def test_clean_refactor_zero_fp_completes_with_no_findings():
    meta, pr, handlers, span_meta = build_replay_handlers("clean-refactor-zero-fp")
    assert meta.expected_outcome == "completed_no_findings"
    # Small low-risk diff routes correctness reviewer to the fast tier.
    assert span_meta["review_correctness"]["tier"] == "fast"
    assert span_meta["review_correctness"]["cost_usd"] < span_meta["review_correctness"]["baseline_strong_cost_usd"]
    assert span_meta["review_security"]["tier"] == "strong"

    graph = build_pr_graph(_FailIfCalledLLM(), MemorySaver(), handlers=handlers)
    cfg = {"configurable": {"thread_id": "replay-clean"}}

    res = await graph.ainvoke(
        {"thread_id": "replay-clean", "pr_url": meta.pr_url, "pr_data": pr.model_dump()},
        config=cfg,
    )
    assert "__interrupt__" not in res
    assert res["status"] == "completed_no_findings"
    assert res["deduped_findings"] == []
