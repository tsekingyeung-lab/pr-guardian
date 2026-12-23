from typing import Any, Literal

from app.github_client import PRData
from app.observability.models import calculate_cost_usd
from app.observability.routing import select_reviewer_tier
from app.replay.fixtures import REPLAY_FIXTURES, ReplayCaseMeta, ReplayFixture
from app.workflow.agents import deduplicate_findings
from app.workflow.graph import AgentHandlers
from app.workflow.state import (
    ASTContext,
    Finding,
    LLMJsonClient,
    PatchProposal,
    SandboxResult,
    TriagePlan,
)

_FAST_MODEL = "gpt-4o-mini"
_STRONG_MODEL = "gpt-4o"


def list_replay_cases() -> list[ReplayCaseMeta]:
    """Return metadata for all curated replay fixtures."""
    return [fixture.meta for fixture in REPLAY_FIXTURES.values()]


def get_replay_case(case_id: str) -> ReplayCaseMeta:
    """Return metadata for a single replay case or raise KeyError."""
    return REPLAY_FIXTURES[case_id].meta


def _llm_span_meta(
    tier: Literal["fast", "strong"],
    prompt_version: str,
    input_tokens: int,
    output_tokens: int,
    latency_ms: int,
    routing_reason: str | None = None,
) -> dict[str, Any]:
    model = _FAST_MODEL if tier == "fast" else _STRONG_MODEL
    meta: dict[str, Any] = {
        "model": model,
        "tier": tier,
        "prompt_version": prompt_version,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_usd": calculate_cost_usd(model, input_tokens, output_tokens),
        "baseline_strong_cost_usd": calculate_cost_usd(
            _STRONG_MODEL, input_tokens, output_tokens
        ),
        "latency_ms": latency_ms,
    }
    if routing_reason is not None:
        meta["routing_reason"] = routing_reason
    return meta


def _build_span_meta_map(fixture: ReplayFixture) -> dict[str, dict[str, Any]]:
    corr_tier, corr_reason = select_reviewer_tier(fixture.pr, "correctness")
    sec_tier, sec_reason = select_reviewer_tier(fixture.pr, "security")

    span_meta: dict[str, dict[str, Any]] = {
        "extract_context": {
            "model": None,
            "tier": None,
            "prompt_version": None,
            "input_tokens": 0,
            "output_tokens": 0,
            "cost_usd": 0.0,
            "baseline_strong_cost_usd": 0.0,
            "latency_ms": 145,
        },
        "triage": _llm_span_meta(
            tier="fast",
            prompt_version="triage-v1",
            input_tokens=820,
            output_tokens=165,
            latency_ms=420,
        ),
        "review_correctness": _llm_span_meta(
            tier=corr_tier,
            prompt_version="review-correctness-v1",
            input_tokens=1_240,
            output_tokens=290 if fixture.correctness_findings else 110,
            latency_ms=680 if corr_tier == "fast" else 1_190,
            routing_reason=corr_reason,
        ),
        "review_security": _llm_span_meta(
            tier=sec_tier,
            prompt_version="review-security-v1",
            input_tokens=1_310,
            output_tokens=310 if fixture.security_findings else 120,
            latency_ms=1_260,
            routing_reason=sec_reason,
        ),
        "aggregate_findings": {
            "model": None,
            "tier": None,
            "prompt_version": None,
            "input_tokens": 0,
            "output_tokens": 0,
            "cost_usd": 0.0,
            "baseline_strong_cost_usd": 0.0,
            "latency_ms": 12,
        },
    }

    if fixture.initial_patch is not None:
        span_meta["patcher"] = _llm_span_meta(
            tier="strong",
            prompt_version="patcher-v1",
            input_tokens=1_580,
            output_tokens=340,
            latency_ms=1_640,
        )
    if fixture.retry_patch is not None:
        span_meta["patcher_retry_1"] = _llm_span_meta(
            tier="strong",
            prompt_version="patcher-v1",
            input_tokens=1_890,
            output_tokens=385,
            latency_ms=1_820,
        )

    if fixture.sandbox_results:
        first_sb = fixture.sandbox_results[0]
        span_meta["sandbox_verify"] = {
            "model": None,
            "tier": None,
            "prompt_version": None,
            "input_tokens": 0,
            "output_tokens": 0,
            "cost_usd": 0.0,
            "baseline_strong_cost_usd": 0.0,
            "latency_ms": 2_310 if first_sb.status == "passed" else 1_940,
            "sandbox_exit_code": next(
                (s.exit_code for s in reversed(first_sb.steps) if s.exit_code is not None),
                None,
            ),
        }
    if len(fixture.sandbox_results) > 1:
        second_sb = fixture.sandbox_results[1]
        span_meta["sandbox_verify_retry_1"] = {
            "model": None,
            "tier": None,
            "prompt_version": None,
            "input_tokens": 0,
            "output_tokens": 0,
            "cost_usd": 0.0,
            "baseline_strong_cost_usd": 0.0,
            "latency_ms": 2_180,
            "sandbox_exit_code": next(
                (s.exit_code for s in reversed(second_sb.steps) if s.exit_code is not None),
                None,
            ),
        }

    return span_meta


def get_replay_span_meta(
    case_id: str,
    node_name: str,
    attempt: int = 1,
) -> dict[str, Any]:
    """Return deterministic simulated TraceSpan metadata for a replay node."""
    fixture = REPLAY_FIXTURES[case_id]
    span_map = _build_span_meta_map(fixture)
    if attempt > 1:
        retry_key = f"{node_name}_retry_{attempt - 1}"
        if retry_key in span_map:
            return dict(span_map[retry_key])
    return dict(span_map.get(node_name, {}))


def build_replay_handlers(
    case_id: str,
) -> tuple[ReplayCaseMeta, PRData, AgentHandlers, dict[str, dict[str, Any]]]:
    """Build deterministic zero-external-call AgentHandlers for a replay fixture."""
    fixture = REPLAY_FIXTURES[case_id]
    sandbox_call_idx = 0

    async def replay_extract_context(
        thread_id: str,
        pr: PRData,
    ) -> tuple[str | None, ASTContext]:
        return f"/replay/{fixture.meta.id}", fixture.ast_context.model_copy(deep=True)

    async def replay_triage(
        pr: PRData,
        llm: LLMJsonClient,
        ast_context: ASTContext | None = None,
    ) -> TriagePlan:
        return fixture.triage.model_copy(deep=True)

    async def replay_review(
        pr: PRData,
        triage: TriagePlan,
        role: Literal["correctness", "security"],
        llm: LLMJsonClient,
        ast_context: ASTContext | None = None,
    ) -> list[Finding]:
        source = (
            fixture.correctness_findings
            if role == "correctness"
            else fixture.security_findings
        )
        return [f.model_copy(deep=True) for f in source]

    async def replay_patch(
        pr: PRData,
        selected_findings: list[Finding],
        llm: LLMJsonClient,
        previous_patch: PatchProposal | None = None,
        human_feedback: str | None = None,
        revision: int = 1,
        ast_context: ASTContext | None = None,
        sandbox_error_log: str | None = None,
    ) -> PatchProposal:
        if sandbox_error_log and fixture.retry_patch is not None:
            return fixture.retry_patch.model_copy(update={"revision": revision}, deep=True)
        if fixture.initial_patch is not None:
            return fixture.initial_patch.model_copy(update={"revision": revision}, deep=True)
        raise RuntimeError(f"Replay fixture '{fixture.meta.id}' has no patch proposal.")

    async def replay_verify_sandbox(
        thread_id: str,
        pr: PRData,
        patch: PatchProposal,
        ast_context: ASTContext | None,
    ) -> SandboxResult:
        nonlocal sandbox_call_idx
        if not fixture.sandbox_results:
            return SandboxResult(
                status="sandbox_unavailable",
                attempts=0,
                message="No sandbox steps configured for this replay case.",
            )
        idx = min(sandbox_call_idx, len(fixture.sandbox_results) - 1)
        sandbox_call_idx += 1
        return fixture.sandbox_results[idx].model_copy(deep=True)

    handlers = AgentHandlers(
        triage=replay_triage,
        review=replay_review,
        deduplicate=deduplicate_findings,
        patch=replay_patch,
        extract_context=replay_extract_context,
        verify_sandbox=replay_verify_sandbox,
    )
    span_meta = _build_span_meta_map(fixture)
    return fixture.meta, fixture.pr.model_copy(deep=True), handlers, span_meta
