import json
import os
import re
from collections.abc import AsyncIterator
from typing import Any, Literal, Protocol

from openai import AsyncOpenAI
from pydantic import BaseModel, ValidationError

from app.github_client import PRData


class ReviewFinding(BaseModel):
    file_path: str
    line: int | None = None
    severity: Literal["high", "medium", "low"]
    title: str
    explanation: str
    suggestion: str


class ReviewResult(BaseModel):
    summary: str
    findings: list[ReviewFinding]


class LLMStreamClient(Protocol):
    def stream_review(self, prompt: str) -> AsyncIterator[str]:
        ...


class OpenAIStreamClient:
    """Default OpenAI-compatible streaming client (configurable via env vars)."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
    ):
        self._api_key = api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "")
        self._base_url = base_url or os.getenv("OPENAI_BASE_URL") or None
        self._model = model or os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        self._client: AsyncOpenAI | None = None

    def _get_client(self) -> AsyncOpenAI:
        if self._client is None:
            effective_key = self._api_key or ("local-keyless" if self._base_url else "")
            self._client = AsyncOpenAI(
                api_key=effective_key,
                base_url=self._base_url,
                timeout=60.0,
            )
        return self._client

    async def stream_review(self, prompt: str) -> AsyncIterator[str]:
        stream = await self._get_client().chat.completions.create(
            model=self._model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are a senior software engineer reviewing a GitHub Pull Request. "
                        "Return ONLY valid JSON matching: "
                        '{"summary": str, "findings": [{"file_path": str, "line": int|null, '
                        '"severity": "high"|"medium"|"low", "title": str, '
                        '"explanation": str, "suggestion": str}]}.'
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            stream=True,
            temperature=0.1,
        )
        try:
            async for chunk in stream:
                delta = chunk.choices[0].delta.content if chunk.choices else None
                if delta:
                    yield delta
        finally:
            await stream.close()


def _extract_json_text(raw: str) -> str:
    text = raw.strip()
    fence_match = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", text, re.DOTALL | re.IGNORECASE)
    if fence_match:
        return fence_match.group(1).strip()
    return text


def _is_non_reviewable_diff(diff: str) -> bool:
    if not diff.strip():
        return True
    return "@@" not in diff and "Binary files " in diff


def _build_prompt(pr: PRData) -> str:
    note = "\n[Note: diff was truncated due to size limit.]" if pr.truncated else ""
    return (
        f"Repository: {pr.owner}/{pr.repo}\n"
        f"PR #{pr.number}: {pr.title}{note}\n\n"
        f"Diff:\n{pr.diff}"
    )


async def stream_pr_review(
    pr: PRData,
    llm: LLMStreamClient,
) -> AsyncIterator[dict[str, Any]]:
    """Stream review tokens from an LLM and yield the parsed ReviewResult."""
    if _is_non_reviewable_diff(pr.diff):
        yield {
            "event": "result",
            "data": ReviewResult(
                summary="No reviewable text diff; nothing to review.", findings=[]
            ),
        }
        return

    prompt = _build_prompt(pr)
    chunks: list[str] = []
    async for chunk in llm.stream_review(prompt):
        chunks.append(chunk)
        yield {"event": "token", "data": chunk}

    raw_json = _extract_json_text("".join(chunks))
    try:
        parsed = ReviewResult.model_validate(json.loads(raw_json))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise ValueError(f"Model returned invalid review JSON: {exc}") from exc
    yield {"event": "result", "data": parsed}
