# PR Guardian

Stateful, multi-agent GitHub PR review and sandbox-verified patch system built with **LangGraph**, **Tree-sitter AST context retrieval**, **offline Docker verification**, **cost-aware LLM routing**, **human-in-the-loop (HITL) checkpoints**, and a **3-tab Next.js observability UI**.

## Architecture

```mermaid
flowchart LR
    PR["GitHub PR URL"] --> AST["Tree-sitter AST Context\n(symbols, callers, tests)"]
    AST --> T["Triage Agent\n(fast tier)"]
    T --> RC["Correctness Reviewer\n(smart routed)"]
    T --> RS["Security Reviewer\n(strong tier)"]
    RC --> EG["Aggregate & Evidence Gate"]
    RS --> EG
    EG --> H1["HITL #1:\nSelect Findings"]
    H1 --> P["Patcher Agent\n(strong tier)"]
    P --> SB["Offline Docker Sandbox\n(git apply · ruff · pytest)"]
    SB -- "failed (<=2 auto-retries)" --> P
    SB -- "pass / cap / unavailable" --> H2["HITL #2:\nApprove / Revise / Abort"]
    H2 -- "reject + feedback" --> P
    H2 -- "approve" --> OUT["Verified Patch & Summary"]
    AST -. "trace_span SSE" .-> TS["TraceStore\n(Postgres / Memory)"]
    P -. "cost & latency" .-> TS
    SB -. "exit code" .-> TS
    TS --> EV["Trace History & Eval Dashboard"]
```

## Key Engineering Highlights

- **Stateful Multi-Agent LangGraph Workflow:** Parallel correctness/security fan-out/fan-in, deterministic deduplication, two `interrupt()`/`Command(resume=...)` HITL breakpoints, and bounded patch revision loops (`MAX_PATCH_REVISIONS = 3`), persisted in memory or PostgreSQL (`langgraph-checkpoint-postgres`).
- **Mandatory Evidence Gate:** Reviewer findings are dropped unless both `file_path` and a verbatim snippet from `evidence` match the actual unified PR diff—eliminating hallucinated paths and quotes before humans see them.
- **Tree-sitter Python AST Context (`24,000`-char budget):** Shallow-clones public GitHub PRs into isolated per-thread workspaces, extracts enclosing modified `function`/`class`/`method` definitions, cross-file callers (capped at 5 per symbol), and related test files. Automatically cleans up workspaces on completion, `/start` errors, and startup stale sweeps.
- **Offline Docker Sandbox Self-Repair:** Applies candidate patches inside an unprivileged, network-isolated container (`git apply`, `ruff check --select E9,F63,F7,F82`, `python -m pytest -q --maxfail=3`). Auto-retries failed patches up to `MAX_SANDBOX_RETRIES = 2` without consuming human `patch_revision` counts, cleanly handles `pytest` exit code 5 (`passed_no_tests`) and `ModuleNotFoundError` (`missing_dependency`), and degrades safely to `sandbox_unavailable` when Docker or the sandbox image is absent—never executing untrusted code on the host.
- **Smart Tier Routing & Real-Time Observability:** Routes triage to `gpt-4o-mini` (`fast`), security review and patching to `gpt-4o` (`strong`), and correctness review dynamically based on diff size (`SMALL_DIFF_THRESHOLD = 2_000`) and security keywords. Streams live `trace_span` SSE events with token counts, USD cost, baseline strong cost, savings %, and sandbox exit codes into `TraceStore` (`MemoryTraceStore` / `PostgresTraceStore`).
- **Zero-Cost Interactive Replay:** Ships 4 curated Python PR fixtures (`sqli-auth-bypass`, `none-deref-autoretry`, `missing-dep-boto3`, `clean-refactor-zero-fp`) that execute the real LangGraph state machine with zero LLM, Git, or Docker calls—exempt from live rate limiting.
- **25-Case Eval Benchmark & Rate Limiting:** Automated harness scoring recall, false-positive rate, evidence grounding, patch pass rate, latency, and cost savings across 20 bug PRs and 5 clean negative PRs. Live `/api/workflows/start` requests are guarded by a sliding-window + concurrent-run limiter (`RedisRateLimiter` / `MemoryRateLimiter`).

## Security Boundaries

| Surface | Control |
| --- | --- |
| Docker execution | `--network none`, `--read-only`, `--tmpfs /work:rw,size=256m`, `--tmpfs /tmp:rw,size=64m`, `--memory 512m`, `--cpus 1.0`, `--pids-limit 128`, non-root `USER sandbox`, `:ro` mounts for `/repo` and `/patch` |
| Missing Docker / image | Checks both `docker info` and `docker image inspect`; returns `sandbox_unavailable` (`attempts=0`) without executing untrusted code on host |
| Stream disconnect / timeout | Kills container subprocess and runs `docker rm -f` on both `asyncio.TimeoutError` and `asyncio.CancelledError` |
| `sandbox/verify.sh` CLI | `--` separator before file lists in `ruff` and `pytest`; newline-delimited `/patch/related_tests.txt` avoids word-splitting |
| Host `git` checkout | Strict `https://github.com/<owner>/<repo>(.git)?` allowlist, hex `head_sha` check, `GIT_TERMINAL_PROMPT=0`, `-c credential.helper=`, `-c core.symlinks=false`, `-c core.hooksPath=<os.devnull>` |
| Path traversal | Validated `thread_id` and `Path.resolve().is_relative_to(...)` guards on workspaces and AST diff paths |
| Rate limiting | Sliding-window daily limit + concurrent cap via Redis sorted set (`REDIS_URL`) or in-memory fallback; returns HTTP `429` with `Retry-After` |
| Local DB/Redis exposure | `docker-compose.yml` binds Postgres (`5432`) and Redis (`6379`) to `127.0.0.1` only |

## Eval Benchmark Summary

> **Note:** The committed snapshot in [`backend/evals/latest_report.json`](backend/evals/latest_report.json) / [`latest_report.md`](backend/evals/latest_report.md) was generated in **`dry-run`** mode (deterministic pipeline verification without calling a live LLM API). Run `--mode live` with `OPENAI_API_KEY` set to measure live model performance.

Dataset: **25 curated Python PRs** (**20 bug PRs**, **5 clean negative PRs**).

| Metric | Routed Multi-Agent (`dry-run`) | Baseline Single Strong (`dry-run`) |
| --- | ---: | ---: |
| Finding Recall | **85.0%** (`0.85`) | 80.0% (`0.80`) |
| False Positive Rate (clean PRs) | **0.0%** (`0.00`) | — |
| Evidence Grounding Rate | **100.0%** (`1.00`) | — |
| Patch Pass Rate | **82.4%** (`0.8235`) | — |
| Avg Latency | **1,462 ms** | 1,871 ms |
| Avg Cost / PR | **$0.006051** | $0.012599 |
| Cost Savings | **52.0%** | — |

Run live benchmark:

```bash
cd backend
OPENAI_API_KEY=sk-... .\.venv\Scripts\python.exe -m evals.run_eval --mode live
```

## Quickstart

### Option 1: Zero-Docker Interactive Replay (Fastest Demo)

No API key, Docker, Postgres, or Redis required.

```bash
# Terminal 1 — Backend
cd backend
uv sync --extra dev
uv run uvicorn app.main:app --reload --port 8000

# Terminal 2 — Frontend
cd frontend
npm install
npm run dev
```

Open `http://localhost:3000`:
1. In the **Workflow** tab, pick any **Interactive Replay** scenario card (e.g., `none-deref-autoretry` to watch sandbox auto-repair + live `TraceTimeline` spans).
2. Switch to **Trace History** to inspect persisted runs and per-span cost/savings breakdowns.
3. Switch to **Eval Benchmark** to explore the 25-case comparison dashboard.

### Option 2: Full Stack (Postgres + Redis + Offline Docker Sandbox)

```bash
# 1. Start Postgres 16 & Redis 7 (bound to 127.0.0.1)
docker compose up -d

# 2. Build the offline verification sandbox image
docker build -t pr-guardian-sandbox:py312 ./sandbox

# 3. Start backend with persistence, rate limiting & live LLM routing
cd backend
DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5432/pr_guardian \
REDIS_URL=redis://127.0.0.1:6379/0 \
OPENAI_API_KEY=sk-... \
OPENAI_FAST_MODEL=gpt-4o-mini \
OPENAI_MODEL=gpt-4o \
uv run uvicorn app.main:app --reload --port 8000
```

## Running Tests & Checks

```bash
# Backend unit & integration tests (Phase 1–4)
cd backend
uv run pytest tests/ -v

# Regenerate dry-run eval report
uv run python -m evals.run_eval --mode dry-run

# Frontend typecheck & production build
cd frontend
npm run build
```
