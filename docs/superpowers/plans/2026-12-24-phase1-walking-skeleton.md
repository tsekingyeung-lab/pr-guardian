# Phase 1: Walking Skeleton Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build an end-to-end Walking Skeleton where a user pastes a public GitHub PR URL into a Next.js UI, FastAPI fetches the PR diff, streams a single-agent structured review over SSE, and renders findings live in the browser.

**Architecture:** A FastAPI backend (`backend/`) fetches public PR diffs via GitHub's REST API, passes them to an async single-agent reviewer with a clean LLM provider interface, and streams SSE events (`status`, `token`, `result`, `error`) to a minimal Next.js App Router frontend (`frontend/`).

**Tech Stack:** Python 3.11+, FastAPI, `httpx`, Pydantic v2, `pytest`, Next.js (TypeScript), Tailwind CSS.

**Spec:** `docs/superpowers/specs/2026-12-24-pr-guardian-design.md`

## Global Constraints

- Python 3.11+ required for backend; TypeScript + Next.js (App Router) for frontend.
- V1 targets public GitHub PR URLs and Python repositories first.
- Never execute untrusted PR code on the host machine (Phase 1 performs read-only diff review; sandbox execution arrives in Phase 3).
- All backend logic must be unit-testable with `pytest` without requiring live GitHub or LLM API keys.

## Review Focus

- **Malformed GitHub PR URLs:** Input like `https://example.com/foo` or `https://github.com/owner/repo` (missing `/pull/<num>`) must return a clear `400` / `error` event rather than crashing.
- **GitHub API 404 / Rate Limit (403/429):** Missing or rate-limited public PRs must surface an actionable error message to the SSE stream.
- **Oversized Diffs:** PRs exceeding a configurable max character/line limit (e.g., `100_000` chars) must be rejected or truncated cleanly with a warning instead of blowing up LLM context.
- **LLM / Network Failure Mid-Stream:** Exceptions during LLM streaming must emit an SSE `error` event and close cleanly without hanging the client.
- **Empty / No-Code Diffs:** PRs with empty diffs (e.g., binary-only or empty commits) must return an empty findings result cleanly instead of failing JSON parsing.

---

### Task 1: Backend Scaffold & GitHub PR Diff Fetcher

**Files:**
- Create: `backend/pyproject.toml`
- Create: `backend/app/__init__.py`
- Create: `backend/app/github_client.py`
- Create: `backend/tests/test_github_client.py`

**Interfaces:**
- Consumes: Standard library `re`, `httpx.AsyncClient`, `pydantic.BaseModel`.
- Produces:
  - `parse_pr_url(url: str) -> tuple[str, str, int]` (raises `ValueError` on invalid URL)
  - `PRData(BaseModel)` with fields: `owner: str`, `repo: str`, `number: int`, `title: str`, `diff: str`, `truncated: bool`
  - `fetch_pr_data(url: str, client: httpx.AsyncClient | None = None, max_diff_chars: int = 100_000) -> PRData` (raises `GitHubFetchError`)

- [ ] **Step 1: Create `backend/pyproject.toml` with dependencies (`fastapi`, `uvicorn[standard]`, `httpx`, `pydantic`, `pydantic-settings`, `openai`, `pytest`, `pytest-asyncio`) and pytest config**

- [ ] **Step 2: Write failing tests in `backend/tests/test_github_client.py`**

```python
import httpx
import pytest
from app.github_client import GitHubFetchError, fetch_pr_data, parse_pr_url


def test_parse_pr_url_valid():
    assert parse_pr_url("https://github.com/fastapi/fastapi/pull/1234") == ("fastapi", "fastapi", 1234)


@pytest.mark.parametrize("bad_url", [
    "https://example.com/a/b/pull/1",
    "https://github.com/fastapi/fastapi",
    "not-a-url",
])
def test_parse_pr_url_invalid(bad_url: str):
    with pytest.raises(ValueError):
        parse_pr_url(bad_url)


@pytest.mark.asyncio
async def test_fetch_pr_data_truncates_oversized_diff():
    big_diff = "a" * 200
    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("Accept") == "application/vnd.github.v3.diff":
            return httpx.Response(200, text=big_diff)
        return httpx.Response(200, json={"title": "Big PR"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        data = await fetch_pr_data("https://github.com/o/r/pull/1", client=client, max_diff_chars=50)
    assert data.title == "Big PR"
    assert data.truncated is True
    assert len(data.diff) == 50


@pytest.mark.asyncio
async def test_fetch_pr_data_raises_on_404():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "Not Found"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(GitHubFetchError, match="404"):
            await fetch_pr_data("https://github.com/o/r/pull/999", client=client)
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `cd backend && pytest tests/test_github_client.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'app'`)

- [ ] **Step 4: Implement `parse_pr_url`, `PRData`, `GitHubFetchError`, and `fetch_pr_data` in `backend/app/github_client.py`**

Fetch PR JSON metadata (`GET /repos/{owner}/{repo}/pulls/{number}`) and unified diff (`Accept: application/vnd.github.v3.diff`), raising `GitHubFetchError` on HTTP >= 400 (including 403/429 rate-limit message) and truncating `diff` when `len(diff) > max_diff_chars`.

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd backend && pytest tests/test_github_client.py -v`
Expected: PASS (all cases)

- [ ] **Step 6: Commit**

```bash
git add backend/pyproject.toml backend/app/__init__.py backend/app/github_client.py backend/tests/test_github_client.py
git commit -m "feat(phase1): add GitHub PR URL parser and diff fetcher"
```

---

### Task 2: Single Reviewer Agent & Structured Output

**Files:**
- Create: `backend/app/reviewer.py`
- Create: `backend/tests/test_reviewer.py`

**Interfaces:**
- Consumes: `PRData` from `app.github_client`.
- Produces:
  - `ReviewFinding(BaseModel)`: `file_path: str`, `line: int | None`, `severity: Literal["high", "medium", "low"]`, `title: str`, `explanation: str`, `suggestion: str`
  - `ReviewResult(BaseModel)`: `summary: str`, `findings: list[ReviewFinding]`
  - `LLMStreamClient(Protocol)`: `async def stream_review(self, prompt: str) -> AsyncIterator[str]`
  - `stream_pr_review(pr: PRData, llm: LLMStreamClient) -> AsyncIterator[dict[str, Any]]` yielding `{"event": "token", "data": str}` and final `{"event": "result", "data": ReviewResult}`.

- [ ] **Step 1: Write failing tests in `backend/tests/test_reviewer.py`**

```python
import pytest
from app.github_client import PRData
from app.reviewer import ReviewResult, stream_pr_review


class FakeLLM:
    def __init__(self, chunks: list[str]):
        self._chunks = chunks

    async def stream_review(self, prompt: str):
        for c in self._chunks:
            yield c


@pytest.mark.asyncio
async def test_stream_pr_review_empty_diff_skips_llm():
    pr = PRData(owner="o", repo="r", number=1, title="Empty", diff="   ", truncated=False)
    llm = FakeLLM(["should not be called"])
    events = [e async for e in stream_pr_review(pr, llm)]
    assert len(events) == 1
    assert events[0]["event"] == "result"
    assert events[0]["data"].findings == []


@pytest.mark.asyncio
async def test_stream_pr_review_parses_structured_json():
    payload = '{"summary": "Looks okay", "findings": [{"file_path": "a.py", "line": 10, "severity": "high", "title": "Null check", "explanation": "May be None", "suggestion": "Check is not None"}]}'
    pr = PRData(owner="o", repo="r", number=1, title="Fix", diff="+ x = y.z", truncated=False)
    events = [e async for e in stream_pr_review(pr, FakeLLM([payload[:20], payload[20:]]))]
    token_events = [e for e in events if e["event"] == "token"]
    result_events = [e for e in events if e["event"] == "result"]
    assert len(token_events) == 2
    assert len(result_events) == 1
    assert isinstance(result_events[0]["data"], ReviewResult)
    assert result_events[0]["data"].findings[0].severity == "high"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && pytest tests/test_reviewer.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'app.reviewer'`)

- [ ] **Step 3: Implement `ReviewFinding`, `ReviewResult`, `LLMStreamClient`, `OpenAIStreamClient`, and `stream_pr_review` in `backend/app/reviewer.py`**

Short-circuit when `pr.diff.strip() == ""` returning an empty `ReviewResult`. Otherwise stream chunks from `llm.stream_review(prompt)`, yield `token` events, and parse the accumulated JSON (stripping optional markdown code fences) into `ReviewResult`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && pytest tests/test_reviewer.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/reviewer.py backend/tests/test_reviewer.py
git commit -m "feat(phase1): add streaming single-agent PR reviewer"
```

---

### Task 3: FastAPI SSE Endpoint

**Files:**
- Create: `backend/app/main.py`
- Create: `backend/tests/test_api.py`

**Interfaces:**
- Consumes: `fetch_pr_data` (`app.github_client`), `stream_pr_review` (`app.reviewer`).
- Produces:
  - `GET /health` -> `{"status": "ok"}`
  - `POST /api/reviews/stream` accepting `{"pr_url": str}` and returning `StreamingResponse(..., media_type="text/event-stream")` with SSE frames (`event: status|token|result|error\ndata: <json>\n\n`).

- [ ] **Step 1: Write failing tests in `backend/tests/test_api.py`**

Test `GET /health` returns 200, `POST /api/reviews/stream` with invalid `pr_url` emits an `error` SSE event, and a mocked valid run emits `status`, `token`, and `result` SSE events, while an unexpected exception mid-stream emits an `error` event cleanly.

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && pytest tests/test_api.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'app.main'`)

- [ ] **Step 3: Implement `backend/app/main.py`**

Wire CORS (allowing `http://localhost:3000`), dependency-injectable `get_llm_client` & `get_pr_fetcher` for clean testing, and `POST /api/reviews/stream` catching `ValueError`, `GitHubFetchError`, and generic `Exception` to emit clean SSE `error` events.

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && pytest tests/ -v`
Expected: PASS (all backend tests)

- [ ] **Step 5: Commit**

```bash
git add backend/app/main.py backend/tests/test_api.py
git commit -m "feat(phase1): add FastAPI SSE review streaming endpoint"
```

---

### Task 4: Minimal Next.js Frontend

**Files:**
- Create: `frontend/package.json` (via `create-next-app` or manual minimal setup with TypeScript + Tailwind)
- Create: `frontend/src/lib/sse.ts`
- Create: `frontend/src/app/page.tsx`

**Interfaces:**
- Consumes: `POST http://localhost:8000/api/reviews/stream` SSE events (`status`, `token`, `result`, `error`).
- Produces: Interactive page with PR URL input, "Start Review" button, live status indicator, raw streaming token preview, and structured findings cards.

- [ ] **Step 1: Initialize Next.js (TypeScript + Tailwind) in `frontend/`**

- [ ] **Step 2: Implement `parseSSEStream` helper in `frontend/src/lib/sse.ts`**

Reads `response.body.getReader()`, splits on `\n\n`, parses `event:` and `data:` lines into typed events.

- [ ] **Step 3: Implement `frontend/src/app/page.tsx`**

Form for `pr_url` (with a one-click sample public PR button), triggers `POST /api/reviews/stream`, displays live status, streaming output, error banner, and structured findings cards (`severity` badge, `file_path:line`, `title`, `explanation`, `suggestion`).

- [ ] **Step 4: Verify TypeScript & production build**

Run: `cd frontend && npm run build`
Expected: Build succeeds with 0 TypeScript or Next.js errors.

- [ ] **Step 5: Commit**

```bash
git add frontend/
git commit -m "feat(phase1): add Next.js SSE streaming review UI"
```
