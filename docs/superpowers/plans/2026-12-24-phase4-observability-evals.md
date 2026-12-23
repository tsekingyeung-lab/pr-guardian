# Phase 4: Observability, Smart Routing, Interactive Replay, Rate Limiting & Evals Plan

**Goal:** Add first-class LLM cost/latency tracing, fast/strong tier cost savings measurement, zero-cost interactive replay demos, Redis-backed rate limiting, a 25-case eval benchmark, and a 3-tab Next.js portfolio dashboard.

**Base Branch:** `feat/phase3-ast-sandbox` (`a7bc631`)
**Feature Branch:** `feat/phase4-observability-evals`

## Step 0 — Foundation & Shared Contracts
- Add `redis>=5.2.0` to `backend/pyproject.toml` and sync `backend/uv.lock`.
- Update `docker-compose.yml`: bind Postgres to `127.0.0.1:5432:5432` and add `redis:7-alpine` (`pr-guardian-redis`) on `127.0.0.1:6379:6379` with healthcheck.
- Add `backend/app/observability/models.py`: `MODEL_PRICING_PER_1M`, `DEFAULT_MODEL_PRICING`, `calculate_cost_usd`, `LLMUsage`, `LLMCompletion`, `TraceSpan`, `WorkflowTraceSummary`.
- Create empty `backend/app/observability/__init__.py` and `backend/app/replay/__init__.py`.
- Update `backend/app/workflow/state.py`:
  - Add `trace_spans: Annotated[list[dict[str, Any]], operator.add]` to `WorkflowState`.
  - Default `OpenAIJsonClient._strong_model` to `gpt-4o` (`OPENAI_MODEL`).
  - Add `OpenAIJsonClient.complete_json_with_usage(...) -> LLMCompletion` and keep `complete_json(...) -> str` backward-compatible.
  - Add `invoke_llm_json(...) -> LLMCompletion` with fallback for legacy clients.

## Parallel Workstreams
1. **Frontend 3-Tab UI (`frontend/`)**: `TraceTimeline`, `TraceHistoryTab`, `EvalDashboardTab`, Replay/Live toggle & live `trace_span` streaming in `page.tsx`.
2. **Observability & Rate Limiting (`backend/app/observability/`)**: trace store + SSE `trace_span` emission + Redis/in-memory sliding-window limiter.
3. **Interactive Replay Engine (`backend/app/replay/`)**: curated zero-cost replay cases and `/api/replay/*` SSE routes.
4. **Eval Benchmark (`backend/evals/` / `/api/evals/latest`)**: 25-case benchmark comparing baseline single-strong vs routed multi-agent cost, latency, recall, FP rate, grounding, and patch pass rate.

## Final Integration & Verification
- Wire trace spans through `agents.py`, `graph.py`, `routes.py`, `main.py`, and mount replay/trace/eval endpoints.
- Run full `pytest` suite (0 warnings) and `npm run build` (exit 0).
