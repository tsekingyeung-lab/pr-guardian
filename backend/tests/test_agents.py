import pytest

from app.github_client import PRData
from app.workflow.agents import (
    deduplicate_findings,
    run_patcher_agent,
    run_reviewer_agent,
    run_triage_agent,
)
from app.workflow.state import (
    ASTContext,
    ASTSymbolContext,
    CallerReference,
    Finding,
    PatchProposal,
    RelatedTestFile,
    TriagePlan,
)


class FakeLLMClient:
    """In-memory fake matching LLMJsonClient protocol."""

    def __init__(self, responses: list[str]):
        self.responses = list(responses)
        self.calls: list[dict[str, str]] = []

    async def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        tier: str = "strong",
    ) -> str:
        self.calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "tier": tier,
            }
        )
        return self.responses.pop(0)


def _sample_pr() -> PRData:
    return PRData(
        owner="acme",
        repo="widget",
        number=42,
        title="Add token validation helper",
        diff=(
            "diff --git a/app/auth.py b/app/auth.py\n"
            "index 1111111..2222222 100644\n"
            "--- a/app/auth.py\n"
            "+++ b/app/auth.py\n"
            "@@ -1,3 +1,6 @@\n"
            " def verify(token):\n"
            "-    return True\n"
            "+    if token == 'admin':\n"
            "+        return True\n"
            "+    return eval(token)\n"
        ),
        truncated=False,
    )


def _sample_triage() -> TriagePlan:
    return TriagePlan(
        summary="Updates auth token verification",
        focus_files=["app/auth.py"],
        risk_areas=["authentication", "code execution"],
    )


def _sample_finding(
    finding_id: str = "correctness-1",
    agent: str = "correctness",
    file_path: str = "app/auth.py",
    line: int | None = 4,
    severity: str = "high",
    title: str = "Unsafe eval",
) -> Finding:
    return Finding(
        id=finding_id,
        agent=agent,  # type: ignore[arg-type]
        file_path=file_path,
        line=line,
        severity=severity,  # type: ignore[arg-type]
        title=title,
        evidence="return eval(token)",
        explanation="Arbitrary code execution on untrusted token.",
        suggestion="Replace eval with constant-time HMAC verification.",
    )


async def test_run_triage_agent_parses_fenced_json_and_uses_fast_tier():
    llm = FakeLLMClient(
        [
            'Here is the plan:\n```json\n'
            '{"summary": "Changes auth logic", '
            '"focus_files": ["app/auth.py"], '
            '"risk_areas": ["security"]}\n```'
        ]
    )
    pr = _sample_pr()

    plan = await run_triage_agent(pr, llm)

    assert isinstance(plan, TriagePlan)
    assert plan.summary == "Changes auth logic"
    assert plan.focus_files == ["app/auth.py"]
    assert plan.risk_areas == ["security"]
    assert len(llm.calls) == 1
    assert llm.calls[0]["tier"] == "fast"
    assert pr.title in llm.calls[0]["user_prompt"]
    assert pr.diff in llm.calls[0]["user_prompt"]


async def test_run_triage_agent_invalid_json_raises_value_error():
    llm = FakeLLMClient(["not json at all"])

    with pytest.raises(ValueError, match="Triage agent returned invalid JSON"):
        await run_triage_agent(_sample_pr(), llm)


async def test_run_triage_agent_schema_mismatch_raises_value_error():
    llm = FakeLLMClient(['{"summary": "missing required fields"}'])

    with pytest.raises(ValueError, match="Triage agent returned invalid JSON"):
        await run_triage_agent(_sample_pr(), llm)


async def test_run_reviewer_agent_evidence_gate_deterministic_ids_and_strong_tier():
    payload = """{
        "findings": [
            {
                "file_path": "app/auth.py",
                "line": 4,
                "severity": "high",
                "title": "Code injection via eval",
                "evidence": "+    return eval(token)",
                "explanation": "eval executes arbitrary code",
                "suggestion": "Use hmac.compare_digest"
            },
            {
                "file_path": "app/auth.py",
                "line": 2,
                "severity": "medium",
                "title": "Ungrounded missing evidence",
                "evidence": "   ",
                "explanation": "Should be dropped",
                "suggestion": "N/A"
            },
            {
                "file_path": "",
                "line": 1,
                "severity": "low",
                "title": "Ungrounded missing file",
                "evidence": "some snippet",
                "explanation": "Should be dropped",
                "suggestion": "N/A"
            },
            {
                "file_path": "app/auth.py",
                "line": 2,
                "severity": "medium",
                "title": "Hardcoded admin token",
                "evidence": "+    if token == 'admin':",
                "explanation": "Hardcoded credential bypasses real auth",
                "suggestion": "Load secret from environment"
            }
        ]
    }"""
    llm = FakeLLMClient([payload])

    findings = await run_reviewer_agent(_sample_pr(), _sample_triage(), "security", llm)

    assert len(llm.calls) == 1
    assert llm.calls[0]["tier"] == "strong"
    assert "security" in llm.calls[0]["system_prompt"].lower()
    assert len(findings) == 2
    assert [f.id for f in findings] == ["security-1", "security-2"]
    assert all(f.agent == "security" for f in findings)
    assert findings[0].title == "Code injection via eval"
    assert findings[1].title == "Hardcoded admin token"


async def test_run_reviewer_agent_accepts_list_payload_and_correctness_role():
    payload = """```json
    [
        {
            "file_path": "app/auth.py",
            "line": 3,
            "severity": "medium",
            "title": "Wrong fallback",
            "evidence": "return True",
            "explanation": "May accept invalid token",
            "suggestion": "Return False by default"
        }
    ]
    ```"""
    llm = FakeLLMClient([payload])

    findings = await run_reviewer_agent(_sample_pr(), _sample_triage(), "correctness", llm)

    assert len(llm.calls) == 1
    assert llm.calls[0]["tier"] == "strong"
    assert "correctness" in llm.calls[0]["system_prompt"].lower()
    assert len(findings) == 1
    assert findings[0].id == "correctness-1"
    assert findings[0].agent == "correctness"


async def test_run_reviewer_agent_invalid_json_raises_value_error():
    llm = FakeLLMClient(["{broken json"])

    with pytest.raises(ValueError):
        await run_reviewer_agent(_sample_pr(), _sample_triage(), "correctness", llm)


async def test_run_reviewer_agent_evidence_gate_rejects_fabricated_path_and_snippet():
    payload = """{
        "findings": [
            {
                "file_path": "app/nonexistent.py",
                "line": 1,
                "severity": "high",
                "title": "Hallucinated file",
                "evidence": "return eval(token)",
                "explanation": "File is not in diff",
                "suggestion": "Drop me"
            },
            {
                "file_path": "app/auth.py",
                "line": 2,
                "severity": "high",
                "title": "Hallucinated snippet",
                "evidence": "os.system(user_input)",
                "explanation": "Snippet is not in diff",
                "suggestion": "Drop me"
            },
            {
                "file_path": "app/auth.py",
                "line": 4,
                "severity": "high",
                "title": "Real eval issue",
                "evidence": "return eval(token)",
                "explanation": "Real finding in diff",
                "suggestion": "Remove eval"
            }
        ]
    }"""
    llm = FakeLLMClient([payload])

    findings = await run_reviewer_agent(_sample_pr(), _sample_triage(), "security", llm)

    assert len(findings) == 1
    assert findings[0].title == "Real eval issue"
    assert findings[0].id == "security-1"


def test_deduplicate_findings_keeps_highest_severity_and_sorts():
    f_low = _sample_finding(
        finding_id="correctness-2",
        agent="correctness",
        file_path="app/auth.py",
        line=4,
        severity="low",
        title="Unsafe eval",
    )
    f_high = _sample_finding(
        finding_id="security-1",
        agent="security",
        file_path=" app/auth.py ",
        line=4,
        severity="high",
        title="unsafe eval ",
    )
    f_med_b = _sample_finding(
        finding_id="security-2",
        agent="security",
        file_path="app/utils.py",
        line=10,
        severity="medium",
        title="Missing timeout",
    )
    f_med_a = _sample_finding(
        finding_id="correctness-1",
        agent="correctness",
        file_path="app/utils.py",
        line=11,
        severity="medium",
        title="Unchecked None",
    )
    f_low_other = _sample_finding(
        finding_id="correctness-3",
        agent="correctness",
        file_path="app/config.py",
        line=1,
        severity="low",
        title="Unused variable",
    )

    result = deduplicate_findings([f_low, f_med_b, f_low_other, f_high, f_med_a])

    assert [f.id for f in result] == [
        "security-1",
        "correctness-1",
        "security-2",
        "correctness-3",
    ]
    assert result[0].severity == "high"


async def test_run_patcher_agent_initial_defaults_addressed_ids_and_uses_strong_tier():
    llm = FakeLLMClient(
        [
            '{"unified_diff": "--- a/app/auth.py\\n+++ b/app/auth.py\\n@@ -1 +1 @@\\n-eval(token)\\n+False", '
            '"explanation": "Removes unsafe eval.", '
            '"addressed_finding_ids": []}'
        ]
    )
    selected = [_sample_finding("security-1", "security")]

    patch = await run_patcher_agent(_sample_pr(), selected, llm)

    assert isinstance(patch, PatchProposal)
    assert llm.calls[0]["tier"] == "strong"
    assert patch.revision == 1
    assert patch.addressed_finding_ids == ["security-1"]
    assert "-eval(token)" in patch.unified_diff


async def test_run_patcher_agent_omitted_addressed_ids_defaults_to_selected():
    llm = FakeLLMClient(
        [
            '{"unified_diff": "--- a/app/auth.py\\n+++ b/app/auth.py\\n", '
            '"explanation": "Safe fallback."}'
        ]
    )
    selected = [
        _sample_finding("security-1", "security"),
        _sample_finding("correctness-1", "correctness", line=2, title="Hardcoded admin"),
    ]

    patch = await run_patcher_agent(_sample_pr(), selected, llm)

    assert patch.addressed_finding_ids == ["security-1", "correctness-1"]
    assert patch.revision == 1


async def test_run_patcher_agent_revision_includes_previous_patch_and_feedback():
    previous = PatchProposal(
        unified_diff="--- a/app/auth.py\n+++ b/app/auth.py\n@@ -1 +1 @@\n-eval(token)\n+return False\n",
        explanation="Initial patch",
        addressed_finding_ids=["security-1"],
        revision=1,
    )
    llm = FakeLLMClient(
        [
            '```json\n'
            '{"unified_diff": "--- a/app/auth.py\\n+++ b/app/auth.py\\n+import hmac", '
            '"explanation": "Uses hmac compare_digest.", '
            '"addressed_finding_ids": ["security-1"], '
            '"revision": 99}\n```'
        ]
    )
    selected = [_sample_finding("security-1", "security")]

    patch = await run_patcher_agent(
        _sample_pr(),
        selected,
        llm,
        previous_patch=previous,
        human_feedback="Please use hmac.compare_digest instead of returning False.",
        revision=2,
    )

    prompt = llm.calls[0]["user_prompt"]
    assert previous.unified_diff in prompt
    assert "Please use hmac.compare_digest instead of returning False." in prompt
    assert patch.revision == 2
    assert patch.addressed_finding_ids == ["security-1"]


async def test_run_patcher_agent_invalid_json_raises_value_error():
    llm = FakeLLMClient(["not valid json"])

    with pytest.raises(ValueError, match="Patcher agent returned invalid JSON"):
        await run_patcher_agent(_sample_pr(), [_sample_finding()], llm)


def _sample_ast_context() -> ASTContext:
    return ASTContext(
        modified_symbols=[
            ASTSymbolContext(
                file_path="app/auth.py",
                symbol_name="verify",
                kind="function",
                start_line=1,
                end_line=4,
                source="def verify(token):\n    return eval(token)",
            )
        ],
        callers=[
            CallerReference(
                symbol_name="verify",
                file_path="app/routes.py",
                line=18,
                snippet="ok = verify(req.token)",
            )
        ],
        related_tests=[
            RelatedTestFile(
                file_path="tests/test_auth.py",
                reason="matching test filename",
                excerpt="def test_verify():\n    assert not verify('bad')",
            )
        ],
        total_chars=120,
        truncated=True,
    )


async def test_agents_inject_ast_context_and_sandbox_error_log():
    ast_ctx = _sample_ast_context()

    triage_llm = FakeLLMClient(
        ['{"summary": "Auth change", "focus_files": ["app/auth.py"], "risk_areas": ["security"]}']
    )
    await run_triage_agent(_sample_pr(), triage_llm, ast_context=ast_ctx)
    triage_prompt = triage_llm.calls[0]["user_prompt"]
    assert "AST Context:" in triage_prompt
    assert "verify" in triage_prompt
    assert "app/routes.py:18" in triage_prompt
    assert "tests/test_auth.py" in triage_prompt
    assert "truncated" in triage_prompt.lower()

    rev_llm = FakeLLMClient(['{"findings": []}'])
    await run_reviewer_agent(
        _sample_pr(), _sample_triage(), "security", rev_llm, ast_context=ast_ctx
    )
    rev_prompt = rev_llm.calls[0]["user_prompt"]
    assert "AST Context:" in rev_prompt
    assert "ok = verify(req.token)" in rev_prompt

    patch_llm = FakeLLMClient(
        [
            '{"unified_diff": "--- a/app/auth.py\\n+++ b/app/auth.py\\n", '
            '"explanation": "Fixes syntax and undefined name.", '
            '"addressed_finding_ids": ["security-1"]}'
        ]
    )
    await run_patcher_agent(
        _sample_pr(),
        [_sample_finding("security-1", "security")],
        patch_llm,
        ast_context=ast_ctx,
        sandbox_error_log="E999 SyntaxError: invalid syntax at app/auth.py:4",
    )
    patch_prompt = patch_llm.calls[0]["user_prompt"]
    assert "AST Context:" in patch_prompt
    assert "Sandbox Verification Failure Log" in patch_prompt
    assert "E999 SyntaxError: invalid syntax at app/auth.py:4" in patch_prompt
