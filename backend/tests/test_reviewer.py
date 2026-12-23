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
    payload = (
        '```json\n'
        '{"summary": "Looks okay", "findings": [{"file_path": "a.py", "line": 10, '
        '"severity": "high", "title": "Null check", "explanation": "May be None", '
        '"suggestion": "Check is not None"}]}\n'
        '```'
    )
    pr = PRData(owner="o", repo="r", number=1, title="Fix", diff="+ x = y.z", truncated=False)
    events = [e async for e in stream_pr_review(pr, FakeLLM([payload[:25], payload[25:]]))]
    token_events = [e for e in events if e["event"] == "token"]
    result_events = [e for e in events if e["event"] == "result"]
    assert len(token_events) == 2
    assert len(result_events) == 1
    assert isinstance(result_events[0]["data"], ReviewResult)
    assert result_events[0]["data"].findings[0].severity == "high"
