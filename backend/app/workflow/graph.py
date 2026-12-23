from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from app.github_client import PRData
from app.reviewer import _is_non_reviewable_diff
from app.workflow.state import (
    Finding,
    LLMJsonClient,
    MAX_PATCH_REVISIONS,
    PatchProposal,
    TriagePlan,
    WorkflowState,
)


@dataclass(frozen=True)
class AgentHandlers:
    triage: Callable[[PRData, LLMJsonClient], Awaitable[TriagePlan]]
    review: Callable[
        [PRData, TriagePlan, Literal["correctness", "security"], LLMJsonClient],
        Awaitable[list[Finding]],
    ]
    deduplicate: Callable[[list[Finding]], list[Finding]]
    patch: Callable[..., Awaitable[PatchProposal]]


def _default_handlers() -> AgentHandlers:
    from app.workflow.agents import (
        deduplicate_findings,
        run_patcher_agent,
        run_reviewer_agent,
        run_triage_agent,
    )

    return AgentHandlers(
        triage=run_triage_agent,
        review=run_reviewer_agent,
        deduplicate=deduplicate_findings,
        patch=run_patcher_agent,
    )


def build_pr_graph(
    llm: LLMJsonClient,
    checkpointer: BaseCheckpointSaver,
    handlers: AgentHandlers | None = None,
) -> CompiledStateGraph:
    """Build and compile the stateful PR Guardian review & patch LangGraph."""
    h = handlers if handlers is not None else _default_handlers()

    async def triage_node(state: WorkflowState) -> dict[str, Any]:
        pr = PRData.model_validate(state["pr_data"])
        if _is_non_reviewable_diff(pr.diff):
            return {"deduped_findings": [], "status": "completed_no_findings"}
        triage_plan = await h.triage(pr, llm)
        return {"triage": triage_plan.model_dump(), "status": "triaged"}

    def route_after_triage(state: WorkflowState) -> str | list[str]:
        if state.get("status") == "completed_no_findings":
            return END
        return ["review_correctness", "review_security"]

    def make_review_node(role: Literal["correctness", "security"]):
        async def review_node(state: WorkflowState) -> dict[str, Any]:
            pr = PRData.model_validate(state["pr_data"])
            triage_plan = TriagePlan.model_validate(state["triage"])
            findings = await h.review(pr, triage_plan, role, llm)
            return {"raw_findings": [f.model_dump() for f in findings]}

        return review_node

    async def aggregate_findings_node(state: WorkflowState) -> dict[str, Any]:
        raw = [Finding.model_validate(item) for item in state.get("raw_findings", [])]
        deduped = h.deduplicate(raw)
        if not deduped:
            return {"deduped_findings": [], "status": "completed_no_findings"}
        return {
            "deduped_findings": [f.model_dump() for f in deduped],
            "status": "reviewed",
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
        pr = PRData.model_validate(state["pr_data"])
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
        proposal = await h.patch(
            pr,
            selected_findings,
            llm,
            previous_patch=previous_patch,
            human_feedback=state.get("human_feedback"),
            revision=revision,
        )
        return {
            "patch": proposal.model_dump(),
            "patch_revision": revision,
            "human_feedback": None,
            "status": "patch_generated",
        }

    async def hitl_approve_patch_node(state: WorkflowState) -> dict[str, Any]:
        revision = state.get("patch_revision", 1)
        resume_val = interrupt(
            {
                "breakpoint": "approve_patch",
                "patch": state.get("patch"),
                "revision": revision,
                "max_revisions": MAX_PATCH_REVISIONS,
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
                "status": "revision_requested",
            }
        raise ValueError(f"Unsupported patch decision: {decision!r}")

    def route_after_approve(state: WorkflowState) -> str:
        if state.get("status") == "revision_requested":
            return "patcher"
        return END

    graph = StateGraph(WorkflowState)
    graph.add_node("triage", triage_node)
    graph.add_node("review_correctness", make_review_node("correctness"))
    graph.add_node("review_security", make_review_node("security"))
    graph.add_node("aggregate_findings", aggregate_findings_node)
    graph.add_node("hitl_select_findings", hitl_select_findings_node)
    graph.add_node("patcher", patcher_node)
    graph.add_node("hitl_approve_patch", hitl_approve_patch_node)

    graph.add_edge(START, "triage")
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
    graph.add_edge("patcher", "hitl_approve_patch")
    graph.add_conditional_edges(
        "hitl_approve_patch",
        route_after_approve,
        ["patcher", END],
    )

    return graph.compile(checkpointer=checkpointer)
