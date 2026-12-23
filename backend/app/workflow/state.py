import json
import operator
import os
import re
from typing import Annotated, Any, Literal, Protocol

from openai import AsyncOpenAI
from pydantic import BaseModel, Field
from typing_extensions import TypedDict

from app.observability.models import LLMCompletion, LLMUsage, calculate_cost_usd

MAX_PATCH_REVISIONS = 3
AST_CONTEXT_CHAR_BUDGET = 24_000
MAX_SANDBOX_RETRIES = 2
SANDBOX_ERROR_LOG_MAX_CHARS = 4_000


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


class ASTSymbolContext(BaseModel):
    file_path: str
    symbol_name: str
    kind: Literal["function", "class", "method"]
    start_line: int
    end_line: int
    source: str


class CallerReference(BaseModel):
    symbol_name: str
    file_path: str
    line: int
    snippet: str


class RelatedTestFile(BaseModel):
    file_path: str
    reason: str
    excerpt: str


class ASTContext(BaseModel):
    modified_symbols: list[ASTSymbolContext] = Field(default_factory=list)
    callers: list[CallerReference] = Field(default_factory=list)
    related_tests: list[RelatedTestFile] = Field(default_factory=list)
    total_chars: int = 0
    truncated: bool = False
    error: str | None = None


class SandboxCheckStep(BaseModel):
    name: Literal["git_apply", "ruff", "pytest"]
    status: Literal["passed", "failed", "skipped", "passed_no_tests"]
    exit_code: int | None = None
    output: str = ""


class SandboxResult(BaseModel):
    status: Literal[
        "passed",
        "passed_no_tests",
        "failed",
        "missing_dependency",
        "sandbox_unavailable",
    ]
    attempts: int = 1
    steps: list[SandboxCheckStep] = Field(default_factory=list)
    logs: str = ""
    missing_module: str | None = None
    message: str = ""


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
    workspace_path: str | None
    ast_context: dict[str, Any] | None
    sandbox_result: dict[str, Any] | None
    sandbox_retries: int
    sandbox_error_log: str | None
    trace_spans: Annotated[list[dict[str, Any]], operator.add]
    mode: Literal["live", "replay"]
    replay_case_id: str | None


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
        self._strong_model = strong_model or os.getenv("OPENAI_MODEL", "gpt-4o")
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

    async def complete_json_with_usage(
        self,
        system_prompt: str,
        user_prompt: str,
        tier: Literal["fast", "strong"] = "strong",
    ) -> LLMCompletion:
        model = self._fast_model if tier == "fast" else self._strong_model
        resp = await self._get_client().chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.1,
        )
        content = resp.choices[0].message.content or ""
        usage = getattr(resp, "usage", None)
        input_tokens = int(getattr(usage, "prompt_tokens", 0) or 0) if usage is not None else 0
        output_tokens = int(getattr(usage, "completion_tokens", 0) or 0) if usage is not None else 0
        cost_usd = calculate_cost_usd(model, input_tokens, output_tokens)
        baseline_strong_cost_usd = calculate_cost_usd(
            self._strong_model, input_tokens, output_tokens
        )
        return LLMCompletion(
            content=content,
            usage=LLMUsage(
                model=model,
                tier=tier,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost_usd=cost_usd,
                baseline_strong_cost_usd=baseline_strong_cost_usd,
            ),
        )

    async def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        tier: Literal["fast", "strong"] = "strong",
    ) -> str:
        completion = await self.complete_json_with_usage(
            system_prompt, user_prompt, tier=tier
        )
        return completion.content

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None


async def invoke_llm_json(
    llm: LLMJsonClient,
    system_prompt: str,
    user_prompt: str,
    tier: Literal["fast", "strong"] = "strong",
) -> LLMCompletion:
    """Invoke an LLM client returning content and usage, with fallback for legacy clients."""
    with_usage = getattr(llm, "complete_json_with_usage", None)
    if callable(with_usage):
        return await with_usage(system_prompt, user_prompt, tier=tier)
    content = await llm.complete_json(system_prompt, user_prompt, tier=tier)
    return LLMCompletion(
        content=content,
        usage=LLMUsage(
            model="unknown",
            tier=tier,
            input_tokens=0,
            output_tokens=0,
            cost_usd=0.0,
            baseline_strong_cost_usd=0.0,
        ),
    )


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
