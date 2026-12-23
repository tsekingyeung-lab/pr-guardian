# Phase 2: Multi-Agent State Machine & Human-in-the-Loop (HITL) Plan

**Goal:** Upgrade the Phase 1 single-agent streaming skeleton into a stateful, resumable multi-agent LangGraph workflow with parallel reviewer fan-out/fan-in, evidence gating, two HITL interrupt/resume breakpoints, bounded patch revision loops, optional PostgreSQL checkpointing, and an interactive Next.js HITL UI.

**Spec:** `docs/superpowers/specs/2026-12-24-pr-guardian-design.md`

## Shared State & Contract (`backend/app/workflow/state.py`)
- `Finding`, `TriagePlan`, `PatchProposal`, `WorkflowState` (`raw_findings: Annotated[list[dict[str, Any]], operator.add]`)
- `LLMJsonClient` protocol + `OpenAIJsonClient` (fast/strong model tiering)
- `MAX_PATCH_REVISIONS = 3`
- `extract_json_payload(raw: str) -> str`

## Parallel Workstreams (Tribody)
1. **Subagent A — Agent Nodes (`backend/app/workflow/agents.py`, `backend/tests/test_agents.py`)**
   - `run_triage_agent`, `run_reviewer_agent` (with mandatory Evidence Gate), `deduplicate_findings`, `run_patcher_agent`.
2. **Subagent B — LangGraph State Machine (`backend/app/workflow/checkpointer.py`, `backend/app/workflow/graph.py`, `backend/tests/test_graph.py`)**
   - `create_memory_checkpointer`, `create_postgres_checkpointer`
   - `AgentHandlers` dataclass + `build_pr_graph` with fan-out/fan-in, `hitl_select_findings`, `patcher`, `hitl_approve_patch`, and bounded revision loop.
3. **Subagent C — Frontend HITL UI (`frontend/src/lib/workflowApi.ts`, `frontend/src/components/{WorkflowStepper,FindingsSelector,PatchReviewPanel}.tsx`, `frontend/src/app/page.tsx`)**
   - Full SSE workflow client, sample PR button, stepper, Breakpoint 1 findings selector, Breakpoint 2 patch diff & revision panel.

## Integration & Verification (Main Agent)
- `backend/app/workflow/routes.py` + mount in `backend/app/main.py` (`POST /api/workflows/start`, `GET /api/workflows/{thread_id}`, `POST /api/workflows/{thread_id}/resume`).
- `backend/tests/test_workflow_api.py` covering E2E SSE flow, `404`, `409`, and invalid URL.
- Full `pytest` suite + `npm run build` + fresh `pro` reviewer pass.
