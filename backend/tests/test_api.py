import json

import httpx
import pytest
from app.github_client import PRData
from app.main import app, get_llm_client, get_pr_fetcher


class FakeLLM:
    def __init__(self, chunks: list[str], fail_after: bool = False):
        self._chunks = chunks
        self._fail_after = fail_after

    async def stream_review(self, prompt: str):
        for c in self._chunks:
            yield c
        if self._fail_after:
            raise RuntimeError("LLM connection dropped")


def _parse_sse_events(body: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in body.strip().split("\n\n"):
        if not block.strip():
            continue
        ev = "message"
        data_str = "{}"
        for line in block.splitlines():
            if line.startswith("event:"):
                ev = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_str = line[len("data:") :].strip()
        events.append((ev, json.loads(data_str)))
    return events


@pytest.mark.asyncio
async def test_health_endpoint():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_stream_review_invalid_url_emits_error_event():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post("/api/reviews/stream", json={"pr_url": "not-a-valid-url"})
    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "no-cache"
    assert resp.headers.get("x-accel-buffering") == "no"
    events = _parse_sse_events(resp.text)
    assert events[-1][0] == "error"
    assert "Invalid GitHub PR URL" in events[-1][1]["message"]


@pytest.mark.asyncio
async def test_stream_review_emits_status_token_and_result():
    payload = '{"summary": "Clean PR", "findings": []}'

    async def fake_fetcher(url: str) -> PRData:
        return PRData(owner="o", repo="r", number=1, title="Test PR", diff="+ a = 1", truncated=False)

    app.dependency_overrides[get_pr_fetcher] = lambda: fake_fetcher
    app.dependency_overrides[get_llm_client] = lambda: FakeLLM([payload[:10], payload[10:]])

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/api/reviews/stream",
                json={"pr_url": "https://github.com/o/r/pull/1"},
            )
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "no-cache"
    assert resp.headers.get("x-accel-buffering") == "no"
    events = _parse_sse_events(resp.text)
    names = [name for name, _ in events]
    assert "status" in names
    assert "token" in names
    assert names[-1] == "result"
    assert events[-1][1]["summary"] == "Clean PR"


@pytest.mark.asyncio
async def test_stream_review_mid_stream_failure_emits_error():
    async def fake_fetcher(url: str) -> PRData:
        return PRData(owner="o", repo="r", number=1, title="Test PR", diff="+ a = 1", truncated=False)

    app.dependency_overrides[get_pr_fetcher] = lambda: fake_fetcher
    app.dependency_overrides[get_llm_client] = lambda: FakeLLM(["partial"], fail_after=True)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/api/reviews/stream",
                json={"pr_url": "https://github.com/o/r/pull/1"},
            )
    finally:
        app.dependency_overrides.clear()

    events = _parse_sse_events(resp.text)
    assert events[-1][0] == "error"
    assert "LLM connection dropped" in events[-1][1]["message"]
