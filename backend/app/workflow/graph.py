import inspect
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from app.github_client import PRData
from app.observability.models import LLMUsage, TraceSpan
from app.reviewer import _is_non_reviewable_diff
from app.workflow.state import (
    ASTContext,
    Finding,
    LLMJsonClient,
    MAX_PATCH_REVISIONS,
    MAX_SANDBOX_RETRIES,
    PatchProposal,
    SandboxResult,
    TriagePlan,
    WorkflowState,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _accepts_kwarg(fn: Callable[..., Any], name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == name:
            return True
    return False


def _parse_modified_py_files(unified_diff: str) -> list[str]:
    files: list[str] = []
    seen: set[str] = set()
    for line in unified_diff.splitlines():
        path: str | None = None
        if line.startswith("+++ b/"):
            path = line[6:].strip()
        elif line.startswith("+++ ") and line[4:].strip() != "/dev/null":
            raw = line[4:].strip()
            path = raw[2:] if raw.startswith("b/") else raw
        else:
            m = re.match(r"^diff --git a/.+? b/(.+)$", line)
            if m:
                path = m.group(1).strip()
        if path and path.endswith(".py") and path not in seen:
            seen.add(path)
            files.append(path)
    return files


def _build_trace_span(
    *,
    thread_id: str,
    node: str,
    status: str,
    started_at: str,
    elapsed_ms: int,
    input_summary: str = "",
    output_summary: str = "",
    usage: LLMUsage | None = None,
    prompt_version: str | None = None,
    sandbox_exit_code: int | None = None,
    meta_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "span_id": uuid.uuid4().hex[:12],
        "thread_id": thread_id,
        "node": node,
        "status": status,
        "model": usage.model if usage is not None else None,
        "tier": usage.tier if usage is not None else None,
        "prompt_version": prompt_version,
        "input_tokens": usage.input_tokens if usage is not None else 0,
        "output_tokens": usage.output_tokens if usage is not None else 0,
        "cost_usd": usage.cost_usd if usage is not None else 0.0,
        "baseline_strong_cost_usd": (
            usage.baseline_strong_cost_usd if usage is not None else 0.0
        ),
        "latency_ms": max(int(elapsed_ms), 0),
        "sandbox_exit_code": sandbox_exit_code,
        "input_summary": input_summary,
        "output_summary": output_summary,
        "started_at": started_at,
    }
    if meta_override:
        for key in (
            "model",
            "tier",
            "prompt_version",
            "input_tokens",
            "output_tokens",
            "cost_usd",
            "baseline_strong_cost_usd",
            "latency_ms",
            "sandbox_exit_code",
        ):
            if key in meta_override:
                fields[key] = meta_override[key]
    return TraceSpan(**fields).model_dump()


@dataclass(frozen=True)
class AgentHandlers:
    triage: Callable[..., Awaitable[TriagePlan]]
    review: Callable[..., Awaitable[list[Finding]]]
    deduplicate: Callable[[list[Finding]], list[Finding]]
    patch: Callable[..., Awaitable[PatchProposal]]
    extract_context: (
        Callable[[str, PRData], Awaitable[tuple[str | None, ASTContext]]] | None
    ) = None
    verify_sandbox: (
        Callable[
            [str, PRData, PatchProposal, ASTContext | None],
            Awaitable[SandboxResult],
        ]
        | None
    ) = None


def _default_handlers(workspace_manager: Any | None = None) -> AgentHandlers:
    from app.context.ast_extractor import extract_ast_context
    from app.context.workspace import WorkspaceManager
    from app.sandbox.runner import DockerSandboxRunner
    from app.workflow.agents import (
        deduplicate_findings,
        run_patcher_agent,
        run_reviewer_agent,
        run_triage_agent,
    )

    wm = workspace_manager if workspace_manager is not None else WorkspaceManager()

    async def default_extract_context(
        thread_id: str, pr: PRData
    ) -> tuple[str | None, ASTContext]:
        if not pr.clone_url:
            return None, ASTContext(error="PR metadata did not include a clone URL.")
        try:
            repo_dir = await wm.ensure_repo(
                thread_id, pr.clone_url, head_sha=pr.head_sha
            )
            ctx = extract_ast_context(repo_dir, pr.diff)
            return str(repo_dir), ctx
        except Exception as exc:
            return None, ASTContext(error=str(exc))

    async def default_verify_sandbox(
        thread_id: str,
        pr: PRData,
        patch: PatchProposal,
        ast_context: ASTContext | None,
    ) -> SandboxResult:
        if not pr.clone_url:
            return SandboxResult(
                status="sandbox_unavailable",
                attempts=0,
                message="PR clone URL unavailable; patch was not verified in a sandbox.",
            )
        try:
            repo_dir = await wm.ensure_repo(
                thread_id, pr.clone_url, head_sha=pr.head_sha
            )
        except Exception as exc:
            return SandboxResult(
                status="sandbox_unavailable",
                attempts=0,
                message=f"Repository checkout failed: {exc}",
            )
        related_tests = (
            [t.file_path for t in ast_context.related_tests]
            if ast_context and ast_context.related_tests
            else None
        )
        modified_files = _parse_modified_py_files(patch.unified_diff) or None
        runner = DockerSandboxRunner()
        return await runner.verify_patch(
            repo_dir,
            patch.unified_diff,
            related_tests=related_tests,
            modified_files=modified_files,
        )

    return AgentHandlers(
        triage=run_triage_agent,
        review=run_reviewer_agent,
        deduplicate=deduplicate_findings,
        patch=run_patcher_agent,
        extract_context=default_extract_context,
        verify_sandbox=default_verify_sandbox,
    )


def _load_ast_context(state: WorkflowState) -> ASTContext | None:
    raw = state.get("ast_context")
    if isinstance(raw, dict):
        return ASTContext.model_validate(raw)
    return None


def build_pr_graph(
    llm: LLMJsonClient,
    checkpointer: BaseCheckpointSaver,
    handlers: AgentHandlers | None = None,
    span_meta_provider: Callable[[str, int], dict[str, Any]] | None = None,
) -> CompiledStateGraph:
    """Build and compile the stateful PR Guardian review & patch LangGraph."""
    from app.workflow.agents import (
        run_patcher_agent,
        run_patcher_agent_with_usage,
        run_reviewer_agent,
        run_reviewer_agent_with_usage,
        run_triage_agent,
        run_triage_agent_with_usage,
    )

    h = handlers if handlers is not None else _default_handlers()

    def _meta(node: str, attempt: int = 1) -> dict[str, Any] | None:
        if span_meta_provider is None:
            return None
        return span_meta_provider(node, attempt)

    async def extract_context_node(state: WorkflowState) -> dict[str, Any]:
        started_at = _utc_now_iso()
        t0 = time.perf_counter()
        thread_id = state.get("thread_id", "default")
        pr = PRData.model_validate(state["pr_data"])
        if _is_non_reviewable_diff(pr.diff):
            span = _build_trace_span(
                thread_id=thread_id,
                node="extract_context",
                status="completed_no_findings",
                started_at=started_at,
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
                input_summary=f"{pr.owner}/{pr.repo}#{pr.number}",
                output_summary="Skipped non-reviewable diff",
                meta_override=_meta("extract_context"),
            )
            return {
                "deduped_findings": [],
                "status": "completed_no_findings",
                "trace_spans": [span],
            }
        if h.extract_context is None:
            ctx = ASTContext()
            ws_path = None
        else:
            ws_path, ctx = await h.extract_context(thread_id, pr)
        out_summary = (
            f"error: {ctx.error}"
            if ctx.error
            else f"{len(ctx.modified_symbols)} symbol(s), {len(ctx.callers)} caller(s), {len(ctx.related_tests)} test(s)"
        )
        span = _build_trace_span(
            thread_id=thread_id,
            node="extract_context",
            status="context_extracted",
            started_at=started_at,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
            input_summary=f"{pr.owner}/{pr.repo}#{pr.number} ({len(pr.diff)} chars)",
            output_summary=out_summary,
            meta_override=_meta("extract_context"),
        )
        return {
            "workspace_path": ws_path,
            "ast_context": ctx.model_dump(),
            "status": "context_extracted",
            "trace_spans": [span],
        }

    def route_after_extract(state: WorkflowState) -> str:
        if state.get("status") == "completed_no_findings":
            return END
        return "triage"

    async def triage_node(state: WorkflowState) -> dict[str, Any]:
        started_at = _utc_now_iso()
        t0 = time.perf_counter()
        thread_id = state.get("thread_id", "default")
        pr = PRData.model_validate(state["pr_data"])
        if _is_non_reviewable_diff(pr.diff):
            span = _build_trace_span(
                thread_id=thread_id,
                node="triage",
                status="completed_no_findings",
                started_at=started_at,
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
                output_summary="Skipped non-reviewable diff",
                meta_override=_meta("triage"),
            )
            return {
                "deduped_findings": [],
                "status": "completed_no_findings",
                "trace_spans": [span],
            }
        ast_ctx = _load_ast_context(state)
        usage: LLMUsage | None = None
        prompt_version: str | None = None
        routing_reason = ""
        if h.triage is run_triage_agent:
            triage_plan, usage, prompt_version, routing_reason = (
                await run_triage_agent_with_usage(pr, llm, ast_context=ast_ctx)
            )
        else:
            kwargs: dict[str, Any] = {}
            if _accepts_kwarg(h.triage, "ast_context"):
                kwargs["ast_context"] = ast_ctx
            triage_plan = await h.triage(pr, llm, **kwargs)
        span = _build_trace_span(
            thread_id=thread_id,
            node="triage",
            status="triaged",
            started_at=started_at,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
            input_summary=f"PR #{pr.number}: {pr.title}"
            + (f" [{routing_reason}]" if routing_reason else ""),
            output_summary=f"{triage_plan.summary} ({len(triage_plan.focus_files)} focus file(s))",
            usage=usage,
            prompt_version=prompt_version,
            meta_override=_meta("triage"),
        )
        return {
            "triage": triage_plan.model_dump(),
            "status": "triaged",
            "trace_spans": [span],
        }

    def route_after_triage(state: WorkflowState) -> str | list[str]:
        if state.get("status") == "completed_no_findings":
            return END
        return ["review_correctness", "review_security"]

    def make_review_node(role: Literal["correctness", "security"]):
        node_name = f"review_{role}"

        async def review_node(state: WorkflowState) -> dict[str, Any]:
            started_at = _utc_now_iso()
            t0 = time.perf_counter()
            thread_id = state.get("thread_id", "default")
            pr = PRData.model_validate(state["pr_data"])
            triage_plan = TriagePlan.model_validate(state["triage"])
            ast_ctx = _load_ast_context(state)
            usage: LLMUsage | None = None
            prompt_version: str | None = None
            routing_reason = ""
            if h.review is run_reviewer_agent:
                findings, usage, prompt_version, routing_reason = (
                    await run_reviewer_agent_with_usage(
                        pr, triage_plan, role, llm, ast_context=ast_ctx
                    )
                )
            else:
                kwargs: dict[str, Any] = {}
                if _accepts_kwarg(h.review, "ast_context"):
                    kwargs["ast_context"] = ast_ctx
                findings = await h.review(pr, triage_plan, role, llm, **kwargs)
            span = _build_trace_span(
                thread_id=thread_id,
                node=node_name,
                status="reviewed",
                started_at=started_at,
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
                input_summary=f"Role: {role}"
                + (f" [{routing_reason}]" if routing_reason else ""),
                output_summary=f"{len(findings)} grounded finding(s)",
                usage=usage,
                prompt_version=prompt_version,
                meta_override=_meta(node_name),
            )
            return {
                "raw_findings": [f.model_dump() for f in findings],
                "trace_spans": [span],
            }

        return review_node

    async def aggregate_findings_node(state: WorkflowState) -> dict[str, Any]:
        started_at = _utc_now_iso()
        t0 = time.perf_counter()
        thread_id = state.get("thread_id", "default")
        raw = [Finding.model_validate(item) for item in state.get("raw_findings", [])]
        deduped = h.deduplicate(raw)
        status = "completed_no_findings" if not deduped else "reviewed"
        span = _build_trace_span(
            thread_id=thread_id,
            node="aggregate_findings",
            status=status,
            started_at=started_at,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
            input_summary=f"{len(raw)} raw finding(s)",
            output_summary=f"{len(deduped)} deduplicated finding(s)",
            meta_override=_meta("aggregate_findings"),
        )
        if not deduped:
            return {
                "deduped_findings": [],
                "status": "completed_no_findings",
                "trace_spans": [span],
            }
        return {
            "deduped_findings": [f.model_dump() for f in deduped],
            "status": "reviewed",
            "trace_spans": [span],
        }

    def route_after_aggregate(state: WorkflowState) -> str:
        if state.get("status") == "completed_no_findings":
            return END
        return "hitl_select_findings"

    async def hitl_select_findings_node(state: WorkflowState) -> dict[str, Any]:
        deduped = state.get("deduped_findings", [])
        resume_val = interrupt(
            {
                "breakpoint": "select_findings",
                "triage": state.get("triage"),
                "findings": deduped,
                "ast_context": state.get("ast_context"),
            }
        )
        if resume_val.get("action") == "abort":
            return {"decision": "abort", "status": "aborted"}

        valid_ids_set = {f["id"] for f in deduped if "id" in f}
        valid_ids: list[str] = []
        seen: set[str] = set()
        for fid in resume_val.get("selected_finding_ids", []):
            if fid in valid_ids_set and fid not in seen:
                seen.add(fid)
                valid_ids.append(fid)

        if not valid_ids:
            return {"selected_finding_ids": [], "status": "completed_no_fixes"}
        return {"selected_finding_ids": valid_ids, "status": "findings_selected"}

    def route_after_select(state: WorkflowState) -> str:
        if state.get("status") == "findings_selected":
            return "patcher"
        return END

    async def patcher_node(state: WorkflowState) -> dict[str, Any]:
        started_at = _utc_now_iso()
        t0 = time.perf_counter()
        thread_id = state.get("thread_id", "default")
        pr = PRData.model_validate(state["pr_data"])
        error_log = state.get("sandbox_error_log")
        attempt = state.get("sandbox_retries", 0) + 1
        if error_log:
            # Auto-repair retries must not consume a human patch_revision.
            revision = state.get("patch_revision", 1)
        else:
            revision = state.get("patch_revision", 0) + 1
        findings_by_id = {
            f["id"]: Finding.model_validate(f)
            for f in state.get("deduped_findings", [])
            if "id" in f
        }
        selected_findings = [
            findings_by_id[fid]
            for fid in state.get("selected_finding_ids", [])
            if fid in findings_by_id
        ]
        previous_patch = (
            PatchProposal.model_validate(state["patch"]) if state.get("patch") else None
        )
        ast_ctx = _load_ast_context(state)
        usage: LLMUsage | None = None
        prompt_version: str | None = None
        if h.patch is run_patcher_agent:
            proposal, usage, prompt_version, _reason = (
                await run_patcher_agent_with_usage(
                    pr,
                    selected_findings,
                    llm,
                    previous_patch=previous_patch,
                    human_feedback=state.get("human_feedback"),
                    revision=revision,
                    ast_context=ast_ctx,
                    sandbox_error_log=error_log,
                )
            )
        else:
            kwargs: dict[str, Any] = {
                "previous_patch": previous_patch,
                "human_feedback": state.get("human_feedback"),
                "revision": revision,
            }
            if _accepts_kwarg(h.patch, "ast_context"):
                kwargs["ast_context"] = ast_ctx
            if _accepts_kwarg(h.patch, "sandbox_error_log"):
                kwargs["sandbox_error_log"] = error_log
            proposal = await h.patch(pr, selected_findings, llm, **kwargs)
        span = _build_trace_span(
            thread_id=thread_id,
            node="patcher",
            status="patch_generated",
            started_at=started_at,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
            input_summary=f"rev {revision}, attempt {attempt}, {len(selected_findings)} finding(s)",
            output_summary=proposal.explanation[:200],
            usage=usage,
            prompt_version=prompt_version,
            meta_override=_meta("patcher", attempt),
        )
        return {
            "patch": proposal.model_dump(),
            "patch_revision": revision,
            "human_feedback": None,
            "sandbox_error_log": None,
            "status": "patch_generated",
            "trace_spans": [span],
        }

    async def sandbox_verify_node(state: WorkflowState) -> dict[str, Any]:
        started_at = _utc_now_iso()
        t0 = time.perf_counter()
        pr = PRData.model_validate(state["pr_data"])
        patch = PatchProposal.model_validate(state["patch"])
        ast_ctx = _load_ast_context(state)
        thread_id = state.get("thread_id", "default")
        retries = state.get("sandbox_retries", 0)
        attempt = retries + 1

        if h.verify_sandbox is None:
            result = SandboxResult(
                status="sandbox_unavailable",
                attempts=0,
                message="Sandbox verification not configured.",
            )
        else:
            result = await h.verify_sandbox(thread_id, pr, patch, ast_ctx)

        if result.status != "sandbox_unavailable":
            result = result.model_copy(update={"attempts": attempt})

        exit_code = next(
            (s.exit_code for s in reversed(result.steps) if s.exit_code is not None),
            None,
        )
        span = _build_trace_span(
            thread_id=thread_id,
            node="sandbox_verify",
            status=result.status,
            started_at=started_at,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
            input_summary=f"attempt {attempt}, {len(patch.unified_diff)} diff chars",
            output_summary=result.message or f"Sandbox status: {result.status}",
            sandbox_exit_code=exit_code,
            meta_override=_meta("sandbox_verify", attempt),
        )

        if result.status == "failed" and retries < MAX_SANDBOX_RETRIES:
            return {
                "sandbox_result": result.model_dump(),
                "sandbox_retries": retries + 1,
                "sandbox_error_log": result.logs or result.message or "Sandbox verification failed.",
                "status": "sandbox_verified",
                "trace_spans": [span],
            }
        return {
            "sandbox_result": result.model_dump(),
            "sandbox_error_log": None,
            "status": "sandbox_verified",
            "trace_spans": [span],
        }

    def route_after_sandbox(state: WorkflowState) -> str:
        sb = state.get("sandbox_result")
        if (
            isinstance(sb, dict)
            and sb.get("status") == "failed"
            and state.get("sandbox_error_log")
        ):
            return "patcher"
        return "hitl_approve_patch"

    async def hitl_approve_patch_node(state: WorkflowState) -> dict[str, Any]:
        revision = state.get("patch_revision", 1)
        resume_val = interrupt(
            {
                "breakpoint": "approve_patch",
                "patch": state.get("patch"),
                "revision": revision,
                "max_revisions": MAX_PATCH_REVISIONS,
                "sandbox_result": state.get("sandbox_result"),
            }
        )
        decision = resume_val.get("decision")
        if decision == "approve":
            return {"decision": "approve", "status": "approved"}
        if decision == "abort":
            return {"decision": "abort", "status": "aborted"}
        if decision == "reject":
            if revision >= MAX_PATCH_REVISIONS:
                return {"decision": "reject", "status": "max_revisions_reached"}
            return {
                "decision": "reject",
                "human_feedback": resume_val.get("feedback", ""),
                "sandbox_retries": 0,
                "sandbox_error_log": None,
                "status": "revision_requested",
            }
        raise ValueError(f"Unsupported patch decision: {decision!r}")

    def route_after_approve(state: WorkflowState) -> str:
        if state.get("status") == "revision_requested":
            return "patcher"
        return END

    graph = StateGraph(WorkflowState)
    graph.add_node("extract_context", extract_context_node)
    graph.add_node("triage", triage_node)
    graph.add_node("review_correctness", make_review_node("correctness"))
    graph.add_node("review_security", make_review_node("security"))
    graph.add_node("aggregate_findings", aggregate_findings_node)
    graph.add_node("hitl_select_findings", hitl_select_findings_node)
    graph.add_node("patcher", patcher_node)
    graph.add_node("sandbox_verify", sandbox_verify_node)
    graph.add_node("hitl_approve_patch", hitl_approve_patch_node)

    graph.add_edge(START, "extract_context")
    graph.add_conditional_edges(
        "extract_context",
        route_after_extract,
        ["triage", END],
    )
    graph.add_conditional_edges(
        "triage",
        route_after_triage,
        ["review_correctness", "review_security", END],
    )
    graph.add_edge("review_correctness", "aggregate_findings")
    graph.add_edge("review_security", "aggregate_findings")
    graph.add_conditional_edges(
        "aggregate_findings",
        route_after_aggregate,
        ["hitl_select_findings", END],
    )
    graph.add_conditional_edges(
        "hitl_select_findings",
        route_after_select,
        ["patcher", END],
    )
    graph.add_edge("patcher", "sandbox_verify")
    graph.add_conditional_edges(
        "sandbox_verify",
        route_after_sandbox,
        ["patcher", "hitl_approve_patch"],
    )
    graph.add_conditional_edges(
        "hitl_approve_patch",
        route_after_approve,
        ["patcher", END],
    )

    return graph.compile(checkpointer=checkpointer)
