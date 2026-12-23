from typing import Literal

from pydantic import BaseModel, Field

MODEL_PRICING_PER_1M: dict[str, dict[str, float]] = {
    "gpt-4o-mini": {"input": 0.15, "output": 0.60},
    "gpt-4o": {"input": 2.50, "output": 10.00},
    "claude-3-5-sonnet": {"input": 3.00, "output": 15.00},
}

DEFAULT_MODEL_PRICING: dict[str, float] = {"input": 1.00, "output": 3.00}

# Longest prefixes first so gpt-4o-mini-* matches gpt-4o-mini before gpt-4o.
_PRICING_PREFIXES: tuple[str, ...] = tuple(
    sorted(MODEL_PRICING_PER_1M.keys(), key=len, reverse=True)
)


def calculate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    """Estimate USD cost for a completion using prefix-matched per-1M pricing."""
    normalized = (model or "").strip().lower()
    pricing = DEFAULT_MODEL_PRICING
    for prefix in _PRICING_PREFIXES:
        if normalized == prefix or normalized.startswith(f"{prefix}-") or normalized.startswith(prefix):
            pricing = MODEL_PRICING_PER_1M[prefix]
            break
    in_tok = max(int(input_tokens), 0)
    out_tok = max(int(output_tokens), 0)
    cost = (in_tok / 1_000_000) * pricing["input"] + (out_tok / 1_000_000) * pricing["output"]
    return round(cost, 6)


class LLMUsage(BaseModel):
    model: str
    tier: Literal["fast", "strong"]
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    baseline_strong_cost_usd: float = 0.0


class LLMCompletion(BaseModel):
    content: str
    usage: LLMUsage


class TraceSpan(BaseModel):
    span_id: str
    thread_id: str
    node: str
    status: str
    model: str | None = None
    tier: Literal["fast", "strong"] | None = None
    prompt_version: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    baseline_strong_cost_usd: float = 0.0
    latency_ms: int = 0
    sandbox_exit_code: int | None = None
    input_summary: str = ""
    output_summary: str = ""
    started_at: str


class WorkflowTraceSummary(BaseModel):
    thread_id: str
    pr_url: str
    mode: Literal["live", "replay"] = "live"
    status: str
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_cost_usd: float = 0.0
    baseline_strong_cost_usd: float = 0.0
    cost_savings_pct: float = 0.0
    total_latency_ms: int = 0
    span_count: int = 0
    created_at: str
    spans: list[TraceSpan] = Field(default_factory=list)
