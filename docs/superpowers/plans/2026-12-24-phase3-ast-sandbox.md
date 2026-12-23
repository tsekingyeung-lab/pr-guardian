# Phase 3: Tree-sitter AST Context & Docker Sandbox Self-Repair Plan

**Goal:** Enrich the Phase 2 multi-agent PR Guardian workflow with real repository context (Tree-sitter Python AST extraction of modified symbols, cross-file callers, and related tests within a 24,000-char budget) and isolated Docker sandbox verification (`git apply`, `ruff`, `pytest`) with bounded auto-repair retries before HITL #2.

**Base Branch:** `feat/phase2-multi-agent-hitl` (`3aad8d0`)
**Feature Branch:** `feat/phase3-ast-sandbox`

## Step 0 — Shared Contract & Setup
- Dependencies: `tree-sitter>=0.23.0`, `tree-sitter-python>=0.23.0` in `backend/pyproject.toml`.
- GitHub metadata: `PRData` gains optional `clone_url`, `head_sha`, `base_sha` with deleted-fork (`head.repo = null`) fallback to `base.repo.clone_url`.
- Shared workflow contract (`backend/app/workflow/state.py`):
  - Constants: `AST_CONTEXT_CHAR_BUDGET = 24_000`, `MAX_SANDBOX_RETRIES = 2`, `SANDBOX_ERROR_LOG_MAX_CHARS = 4_000`.
  - Models: `ASTSymbolContext`, `CallerReference`, `RelatedTestFile`, `ASTContext`, `SandboxCheckStep`, `SandboxResult`.
  - `WorkflowState` fields: `workspace_path`, `ast_context`, `sandbox_result`, `sandbox_retries`, `sandbox_error_log`.
- Sandbox image (`sandbox/Dockerfile`, `sandbox/verify.sh`):
  - Non-root `sandbox` user on `python:3.12-slim` with `git`, `pytest`, `ruff`.
  - `verify.sh` copies `/repo/.` to `/work`, applies `/patch/fix.patch`, runs `ruff check --select E9,F63,F7,F82` on modified existing `.py` files, and runs `python -m pytest -q --maxfail=3` on `RELATED_TESTS` (or positional args) or full repo.
  - Structured output markers:
    - `===STEP:<name>:START===` ... `===STEP:<name>:EXIT=<code>===` (`SKIPPED` when bypassed; `5` for pytest no tests collected).

## Parallel Workstreams
1. **Frontend UI (`frontend/`)** — `workflowApi.ts` types, `AstContextCard.tsx`, `PatchReviewPanel.tsx` sandbox report, `WorkflowStepper.tsx` & `page.tsx` stage/status alignment.
2. **AST Context Engine (`backend/app/context/`)** — shallow repo clone/workspace helper + Tree-sitter Python symbol/caller/related-test extractor respecting `AST_CONTEXT_CHAR_BUDGET`.
3. **Sandbox Runner (`backend/app/sandbox/`)** — `DockerSandboxRunner` executing `sandbox/verify.sh`, parsing step markers, detecting pytest exit code 5 and `ModuleNotFoundError`, and degrading gracefully to `sandbox_unavailable` when Docker is absent.

## Wave 3 — Integration & Verification
- Wire `extract_context` and `sandbox_verify` nodes plus bounded auto-repair loop (`MAX_SANDBOX_RETRIES = 2`) into `backend/app/workflow/graph.py` and `agents.py`.
- Emit `extract_context` / `sandbox_verify` node events and include `ast_context` & `sandbox_result` in HITL payloads and final workflow state.
- Run full backend `pytest` suite and frontend `npm run build`.
