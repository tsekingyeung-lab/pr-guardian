from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.observability.models import (
    LLMCompletion,
    LLMUsage,
    TraceSpan,
    WorkflowTraceSummary,
    calculate_cost_usd,
)
from app.workflow.state import OpenAIJsonClient, invoke_llm_json


def test_calculate_cost_usd_prefix_matching_and_fallback():
    # gpt-4o-mini-2024-07-18 must match gpt-4o-mini, NOT gpt-4o.
    mini_cost = calculate_cost_usd("gpt-4o-mini-2024-07-18", 1_000_000, 1_000_000)
    assert mini_cost == pytest.approx(0.75)

    strong_cost = calculate_cost_usd("gpt-4o-2024-08-06", 1_000_000, 1_000_000)
    assert strong_cost == pytest.approx(12.50)

    sonnet_cost = calculate_cost_usd("claude-3-5-sonnet-20241022", 1_000_000, 1_000_000)
    assert sonnet_cost == pytest.approx(18.00)

    fallback_cost = calculate_cost_usd("my-custom-model", 1_000_000, 1_000_000)
    assert fallback_cost == pytest.approx(4.00)

    # Negative counts clamped to zero.
    assert calculate_cost_usd("gpt-4o", -100, -50) == 0.0


def test_trace_models_defaults_and_serialization():
    span = TraceSpan(
        span_id="s1",
        thread_id="t1",
        node="triage",
        status="triaged",
        model="gpt-4o-mini",
        tier="fast",
        prompt_version="triage-v1",
        input_tokens=100,
        output_tokens=50,
        cost_usd=0.000045,
        baseline_strong_cost_usd=0.00075,
        latency_ms=120,
        started_at="2026-12-24T00:00:00Z",
    )
    summary = WorkflowTraceSummary(
        thread_id="t1",
        pr_url="https://github.com/o/r/pull/1",
        status="approved",
        created_at="2026-12-24T00:00:00Z",
        spans=[span],
    )
    assert summary.mode == "live"
    assert summary.spans[0].node == "triage"


async def test_openai_json_client_defaults_to_gpt4o_and_tracks_usage(monkeypatch):
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.delenv("OPENAI_FAST_MODEL", raising=False)
    client = OpenAIJsonClient(api_key="sk-test")
    assert client._fast_model == "gpt-4o-mini"
    assert client._strong_model == "gpt-4o"

    fake_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": true}'))],
        usage=SimpleNamespace(prompt_tokens=2_000, completion_tokens=1_000),
    )
    fake_sdk = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=AsyncMock(return_value=fake_resp))
        )
    )
    monkeypatch.setattr(client, "_get_client", lambda: fake_sdk)

    completion = await client.complete_json_with_usage("sys", "user", tier="fast")
    assert completion.content == '{"ok": true}'
    assert completion.usage.model == "gpt-4o-mini"
    assert completion.usage.tier == "fast"
    assert completion.usage.input_tokens == 2_000
    assert completion.usage.output_tokens == 1_000
    # mini: (2000 * 0.15 + 1000 * 0.60) / 1e6 = 0.0009
    assert completion.usage.cost_usd == pytest.approx(0.0009)
    # baseline gpt-4o: (2000 * 2.50 + 1000 * 10.00) / 1e6 = 0.015
    assert completion.usage.baseline_strong_cost_usd == pytest.approx(0.015)

    # complete_json remains backward-compatible.
    raw = await client.complete_json("sys", "user", tier="strong")
    assert raw == '{"ok": true}'


async def test_invoke_llm_json_prefers_usage_and_falls_back():
    class UsageClient:
        async def complete_json(self, sys_p, usr_p, tier="strong"):
            return "ignored"

        async def complete_json_with_usage(self, sys_p, usr_p, tier="strong"):
            return LLMCompletion(
                content='{"v": 1}',
                usage=LLMUsage(
                    model="gpt-4o-mini",
                    tier=tier,
                    input_tokens=10,
                    output_tokens=20,
                    cost_usd=0.0001,
                    baseline_strong_cost_usd=0.001,
                ),
            )

    class LegacyClient:
        async def complete_json(self, sys_p, usr_p, tier="strong"):
            return '{"v": 2}'

    c1 = await invoke_llm_json(UsageClient(), "s", "u", tier="fast")
    assert c1.content == '{"v": 1}'
    assert c1.usage.input_tokens == 10
    assert c1.usage.model == "gpt-4o-mini"

    c2 = await invoke_llm_json(LegacyClient(), "s", "u", tier="strong")
    assert c2.content == '{"v": 2}'
    assert c2.usage.input_tokens == 0
    assert c2.usage.output_tokens == 0
    assert c2.usage.cost_usd == 0.0
    assert c2.usage.tier == "strong"
