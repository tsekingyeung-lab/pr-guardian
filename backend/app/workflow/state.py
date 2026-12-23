import json
import operator
import os
import re
from typing import Annotated, Any, Literal, Protocol

from openai import AsyncOpenAI
from pydantic import BaseModel
from typing_extensions import TypedDict

MAX_PATCH_REVISIONS = 3


class Finding(BaseModel):
    id: str
    agent: Literal["correctness", "security"]
    file_path: str
    line: int | None = None
    severity: Literal["high", "medium", "low"]
    title: str
    evidence: str
    explanation: str
    suggestion: str


class TriagePlan(BaseModel):
    summary: str
    focus_files: list[str]
    risk_areas: list[str]


class PatchProposal(BaseModel):
    unified_diff: str
    explanation: str
    addressed_finding_ids: list[str]
    revision: int = 1


class WorkflowState(TypedDict, total=False):
    thread_id: str
    pr_url: str
    pr_data: dict[str, Any]
    triage: dict[str, Any]
    raw_findings: Annotated[list[dict[str, Any]], operator.add]
    deduped_findings: list[dict[str, Any]]
    selected_finding_ids: list[str]
    patch: dict[str, Any] | None
    patch_revision: int
    human_feedback: str | None
    decision: Literal["approve", "reject", "abort"] | None
    status: str
    error: str | None


class LLMJsonClient(Protocol):
    async def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        tier: Literal["fast", "strong"] = "strong",
    ) -> str:
        ...


class OpenAIJsonClient:
    """OpenAI-compatible JSON completion client with fast/strong tier routing."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        fast_model: str | None = None,
        strong_model: str | None = None,
    ):
        self._api_key = api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "")
        self._base_url = base_url or os.getenv("OPENAI_BASE_URL") or None
        self._fast_model = fast_model or os.getenv("OPENAI_FAST_MODEL", "gpt-4o-mini")
        self._strong_model = strong_model or os.getenv("OPENAI_MODEL", "gpt-4o-mini")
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

    async def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        tier: Literal["fast", "strong"] = "strong",
    ) -> str:
        model = self._fast_model if tier == "fast" else self._strong_model
        resp = await self._get_client().chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.1,
        )
        return resp.choices[0].message.content or ""


    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None


def extract_json_payload(raw: str) -> str:
    """Extract raw JSON from an LLM response, preserving embedded triple backticks."""
    text = raw.strip()
    try:
        json.loads(text)
        return text
    except json.JSONDecodeError:
        pass
    outer = re.match(r"^```(?:json)?\s*\n?(.*?)\n?```$", text, re.DOTALL | re.IGNORECASE)
    if outer:
        return outer.group(1).strip()
    fence_match = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", text, re.DOTALL | re.IGNORECASE)
    if fence_match:
        return fence_match.group(1).strip()
    return text
