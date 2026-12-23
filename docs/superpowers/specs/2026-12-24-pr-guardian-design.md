# PR Guardian — Stateful Multi-Agent PR Review & Verified Patch System

**Date:** 2026-12-24  
**Target Role:** AI Engineer (Application & Systems Engineering)  
**Scope:** 4–6 Week Deep MVP+ (Portfolio Flagship Project)

---

## 1. Intent & Why

### Problem Statement
1. **Shallow AI Code Reviews (High Noise):** Most LLM code review tools only read raw `git diff` without understanding the surrounding codebase (callers, AST structure, related tests). This produces noisy false positives that engineers quickly ignore.
2. **Suggestion-Only Gap:** Existing tools point out potential issues ("this might throw a NullError") without producing a tested, verified fix.
3. **Enterprise AI Adoption Barriers:** Teams hesitate to adopt autonomous coding agents due to unverified reliability, unpredictable token costs, lack of human control, and black-box execution.

### Solution
**PR Guardian** is a stateful, human-in-the-loop multi-agent system that:
- Uses **AST & symbol-level context retrieval** (`tree-sitter`) instead of naive text chunking.
- Orchestrates **specialized agents** (Context/Triage → Parallel Reviewers → Patcher/Verifier) with **LangGraph + PostgreSQL Checkpointer** for resumable state.
- Forces generated patches to pass **automated tests inside an isolated Docker sandbox** before requesting human approval.
- Enforces **two Human-in-the-Loop (HITL) breakpoints** so engineers stay in control.
- Provides **full execution observability (SSE + Postgres Trace Timeline)**, **tiered Model Routing**, and an **automated Eval benchmark** over 20–30 real historical bug PRs.

---

## 2. Goals, Non-Goals & Anti-Goals

### Goals
- End-to-end stateful PR review and verified patch generation workflow.
- Production-grade engineering practices: Evals, Model Routing, Observability/Tracing, Sandbox Isolation, and Rate-Limited Public Demo.
- Interactive Web UI supporting both **Pre-recorded Interactive Replay** (zero-cost instant demo for recruiters) and **Rate-limited Live Run** (for public GitHub PR URLs).
- Educational, incremental 4-phase build so every architectural layer is deeply understood.

### Non-Goals
- Multi-tenant SaaS billing, Stripe integration, or enterprise RBAC/SSO.
- Full GitHub App OAuth write-back to arbitrary private repositories (V1 focuses on public PR URLs and local/sandboxed patch verification + downloadable/copyable patch diff).
- Supporting every programming language in V1 (V1 targets **Python repositories** first to keep `tree-sitter` and Docker test runners rock-solid).

### Anti-Goals
- **Unbounded autonomous commits:** Never apply or push code without explicit human approval.
- **Naive ChatGPT-wrapper architecture:** No single-prompt `diff -> markdown` without context retrieval, verification, or evals.
- **Unsafe code execution:** Never execute untrusted PR code or LLM-generated patches directly on the host machine.

---

## 3. Architecture & Technical Choices

### Tech Stack
- **Backend:** Python 3.11+, FastAPI, LangGraph, PostgreSQL (state checkpointer + structured traces), Redis (rate limiting & pub/sub if needed).
- **Frontend:** Next.js (TypeScript), Tailwind CSS, SSE client for real-time node & token streaming.
- **Code Context:** `tree-sitter` (Python AST parsing, symbol & caller lookup, test file mapping).
- **Sandbox:** Ephemeral Docker containers (`--network none`, CPU/memory caps, strict execution timeout, auto-cleanup).

### Approaches Considered & Picked
1. **Orchestration:** Picked **LangGraph + PostgreSQL Checkpointer** over a pure custom async state machine. *Trade-off:* Adds framework dependency, but aligns directly with industry AI Engineer expectations and gives built-in interrupt/resume semantics, freeing time for Evals and Sandbox engineering.
2. **Context Retrieval:** Picked **`tree-sitter` AST + symbol/test tracking** over naive vector-DB chunking. *Trade-off:* Language-specific setup (Python first), but preserves call graphs and avoids broken function boundaries.
3. **Sandbox:** Picked **Docker Ephemeral Containers** over hosted cloud sandboxes (E2B/Modal). *Trade-off:* Requires local/VM Docker daemon management, but demonstrates deep systems & security boundary knowledge in interviews (abstracted behind a `SandboxRunner` interface for future portability).
4. **Demo Strategy:** Picked **Dual-Mode (Interactive Replay + Rate-limited Live Run)** over live-only. *Trade-off:* Requires seeding 3–5 curated replay traces, but guarantees recruiters get an instant, zero-cost, reliable demo.

### Multi-Agent Workflow & HITL Breakpoints
```text
[GitHub PR URL / Sample]
        │
        ▼
[1. Context & Triage Agent] ──(tree-sitter AST, callers, test files)
        │
        ▼
[2. Parallel Reviewer Agents] ──(Correctness + Security/Edge-case, line-cited findings)
        │
        ▼
  ⏸ HITL Breakpoint 1: Human selects which findings to fix
        │
        ▼
[3. Patcher & Verifier Agent] ──(Generate patch -> Docker Sandbox pytest/ruff -> Retry on fail)
        │
        ▼
  ⏸ HITL Breakpoint 2: Human reviews verified diff + test output (Approve / Reject w/ feedback / Abort)
```

### Observability, Model Routing & Evals
- **Streaming & Trace:** FastAPI SSE endpoint pushes node transitions and token chunks. Every step records `prompt_version`, `model_used`, `input_tokens`, `output_tokens`, `latency_ms`, `cost_usd`, and `sandbox_exit_code` into PostgreSQL.
- **Model Routing:** Lightweight/fast model for triage, summaries, and formatting; strong reasoning model for deep review and patch synthesis.
- **Automated Evals:** Benchmark suite of 20–30 real historical Python bug PRs measuring Finding Recall, False Positive Rate, Patch Test Pass Rate, and Average Cost per PR.

---

## 4. Incremental 4-Phase Build Plan (Educational Cadence)

1. **Phase 1 — Walking Skeleton:** Single PR diff input → Single Reviewer Agent → FastAPI SSE endpoint → Minimal Next.js UI displaying streaming review.
2. **Phase 2 — Multi-Agent State Machine & HITL:** Migrate to LangGraph + Postgres Checkpointer, split into 3 specialized roles, implement the 2 HITL interrupt/resume endpoints & UI controls.
3. **Phase 3 — AST Context & Docker Sandbox:** Add `tree-sitter` context retrieval and ephemeral Docker container test verification with self-correction retry loop.
4. **Phase 4 — Observability, Model Routing & Evals:** Build Trace Timeline UI, tiered Model Routing + cost tracking, Interactive Replay mode, rate limiting, and the 20–30 PR Eval benchmark.
