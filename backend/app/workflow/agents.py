import json
import re
from typing import Literal

from pydantic import BaseModel, ValidationError

from app.github_client import PRData
from app.observability.models import LLMUsage
from app.observability.routing import select_reviewer_tier
from app.workflow.state import (
    ASTContext,
    Finding,
    LLMJsonClient,
    PatchProposal,
    TriagePlan,
    extract_json_payload,
    invoke_llm_json,
)

ReviewerRole = Literal["correctness", "security"]

TRIAGE_PROMPT_VERSION = "triage-v1"
REVIEWER_CORRECTNESS_PROMPT_VERSION = "reviewer-correctness-v1"
REVIEWER_SECURITY_PROMPT_VERSION = "reviewer-security-v1"
PATCHER_PROMPT_VERSION = "patcher-v1"

_SEVERITY_RANK: dict[str, int] = {"high": 3, "medium": 2, "low": 1}

_TRIAGE_SYSTEM_PROMPT = (
    "You are a senior code review triage engineer. Analyze the pull request diff "
    "and produce a concise triage plan as a JSON object with keys: "
    '"summary" (string), "focus_files" (list of file paths), and '
    '"risk_areas" (list of short risk descriptions). '
    "Respond with JSON only."
)

_REVIEWER_SYSTEM_PROMPTS: dict[ReviewerRole, str] = {
    "correctness": (
        "You are a strict correctness code reviewer. Focus on logic bugs, regressions, "
        "broken invariants, incorrect error handling, and behavioral mismatches. "
        "Every finding MUST cite an exact file_path and a verbatim diff snippet in evidence. "
        'Respond with JSON only: {"findings": [{"file_path": str, "line": int|null, '
        '"severity": "high"|"medium"|"low", "title": str, "evidence": str, '
        '"explanation": str, "suggestion": str}]}.'
    ),
    "security": (
        "You are a strict security and edge-case code reviewer. Focus on vulnerabilities, "
        "injection risks, auth/authz flaws, secrets exposure, unsafe defaults, and boundary "
        "edge cases. Every finding MUST cite an exact file_path and a verbatim diff snippet "
        'in evidence. Respond with JSON only: {"findings": [{"file_path": str, '
        '"line": int|null, "severity": "high"|"medium"|"low", "title": str, '
        '"evidence": str, "explanation": str, "suggestion": str}]}.'
    ),
}

_PATCHER_SYSTEM_PROMPT = (
    "You are a staff software engineer producing minimal, accurate unified diffs "
    "to resolve selected pull request review findings. "
    "Respond with JSON only as an object with keys: "
    '"unified_diff" (string), "explanation" (string), and '
    '"addressed_finding_ids" (list of finding ID strings).'
)


class _CandidateFinding(BaseModel):
    file_path: str
    line: int | None = None
    severity: Literal["high", "medium", "low"]
    title: str
    evidence: str
    explanation: str
    suggestion: str


def _format_pr_context(pr: PRData) -> str:
    note = "\n[Note: diff was truncated due to size limit.]" if pr.truncated else ""
    return f"PR: {pr.owner}/{pr.repo}#{pr.number} - {pr.title}{note}\n\nDiff:\n{pr.diff}"


def _format_ast_context(ast_context: ASTContext | None) -> str:
    if ast_context is None:
        return ""
    if not (
        ast_context.modified_symbols
        or ast_context.callers
        or ast_context.related_tests
    ):
        return ""

    parts: list[str] = ["AST Context:"]
    if ast_context.truncated:
        parts.append("[Note: AST context was truncated to fit budget.]")
    if ast_context.modified_symbols:
        parts.append("Modified Symbols:")
        for sym in ast_context.modified_symbols:
            parts.append(
                f"- {sym.kind} {sym.symbol_name} ({sym.file_path}:{sym.start_line}-{sym.end_line})\n"
                f"{sym.source}"
            )
    if ast_context.callers:
        parts.append("Cross-File Callers:")
        for ref in ast_context.callers:
            parts.append(
                f"- {ref.symbol_name} at {ref.file_path}:{ref.line}: {ref.snippet}"
            )
    if ast_context.related_tests:
        parts.append("Related Test Files:")
        for test in ast_context.related_tests:
            line = f"- {test.file_path} ({test.reason})"
            if test.excerpt:
                line += f"\n{test.excerpt}"
            parts.append(line)
    return "\n\n".join(parts)


async def run_triage_agent_with_usage(
    pr: PRData,
    llm: LLMJsonClient,
    ast_context: ASTContext | None = None,
) -> tuple[TriagePlan, LLMUsage, str, str]:
    """Analyze a PR diff with the fast LLM tier and return plan + usage metadata."""
    sections = [_format_pr_context(pr)]
    ast_text = _format_ast_context(ast_context)
    if ast_text:
        sections.append(ast_text)
    user_prompt = "\n\n".join(sections)
    completion = await invoke_llm_json(llm, _TRIAGE_SYSTEM_PROMPT, user_prompt, tier="fast")
    try:
        data = json.loads(extract_json_payload(completion.content))
        if not isinstance(data, dict):
            raise ValueError("Expected a JSON object.")
        plan = TriagePlan.model_validate(data)
    except (json.JSONDecodeError, ValidationError, ValueError) as exc:
        raise ValueError(f"Triage agent returned invalid JSON: {exc}") from exc
    return plan, completion.usage, TRIAGE_PROMPT_VERSION, "triage_always_fast"


async def run_triage_agent(
    pr: PRData,
    llm: LLMJsonClient,
    ast_context: ASTContext | None = None,
) -> TriagePlan:
    """Analyze a PR diff with the fast LLM tier and produce a TriagePlan."""
    plan, _usage, _pv, _reason = await run_triage_agent_with_usage(
        pr, llm, ast_context=ast_context
    )
    return plan


def _extract_diff_files(diff: str) -> set[str]:
    files: set[str] = set()
    for line in diff.splitlines():
        m_git = re.match(r"^diff --git a/(.+?) b/(.+)$", line)
        if m_git:
            files.add(m_git.group(1).strip())
            files.add(m_git.group(2).strip())
            continue
        if line.startswith(("+++ b/", "--- a/")):
            files.add(line[6:].strip())
    return files


def _evidence_matches_diff(evidence: str, diff_lines_norm: set[str], raw_diff: str) -> bool:
    ev_strip = evidence.strip()
    if ev_strip in raw_diff:
        return True
    for line in ev_strip.splitlines():
        norm = line.lstrip("+- \t").strip()
        if norm and norm in diff_lines_norm:
            return True
    return False


async def run_reviewer_agent_with_usage(
    pr: PRData,
    triage: TriagePlan,
    role: ReviewerRole,
    llm: LLMJsonClient,
    ast_context: ASTContext | None = None,
) -> tuple[list[Finding], LLMUsage, str, str]:
    """Run a specialist reviewer with tier routing, Evidence Gate, and usage metadata."""
    system_prompt = _REVIEWER_SYSTEM_PROMPTS[role]
    prompt_version = (
        REVIEWER_CORRECTNESS_PROMPT_VERSION
        if role == "correctness"
        else REVIEWER_SECURITY_PROMPT_VERSION
    )
    tier, routing_reason = select_reviewer_tier(pr, role)
    sections = [
        f"Triage Plan:\n{triage.model_dump_json(indent=2)}",
        _format_pr_context(pr),
    ]
    ast_text = _format_ast_context(ast_context)
    if ast_text:
        sections.append(ast_text)
    user_prompt = "\n\n".join(sections)
    completion = await invoke_llm_json(llm, system_prompt, user_prompt, tier=tier)
    try:
        parsed = json.loads(extract_json_payload(completion.content))
        if isinstance(parsed, dict):
            candidates_raw = parsed.get("findings")
            if not isinstance(candidates_raw, list):
                raise ValueError('Expected JSON object with a "findings" list.')
        elif isinstance(parsed, list):
            candidates_raw = parsed
        else:
            raise ValueError("Expected a JSON object or list of findings.")

        candidates = [_CandidateFinding.model_validate(item) for item in candidates_raw]
    except (json.JSONDecodeError, ValidationError, ValueError) as exc:
        raise ValueError(f"Reviewer agent ({role}) returned invalid JSON: {exc}") from exc

    diff_files = _extract_diff_files(pr.diff)
    diff_lines_norm = {
        line.lstrip("+- \t").strip()
        for line in pr.diff.splitlines()
        if line.lstrip("+- \t").strip()
    }

    grounded: list[Finding] = []
    for cand in candidates:
        fp = cand.file_path.strip()
        ev = cand.evidence.strip()
        # Evidence Gate: drop ungrounded findings lacking file path, diff match, or verbatim evidence.
        if not fp or not ev:
            continue
        if diff_files and fp not in diff_files:
            continue
        if not _evidence_matches_diff(ev, diff_lines_norm, pr.diff):
            continue
        grounded.append(
            Finding(
                id=f"{role}-{len(grounded) + 1}",
                agent=role,
                file_path=cand.file_path,
                line=cand.line,
                severity=cand.severity,
                title=cand.title,
                evidence=cand.evidence,
                explanation=cand.explanation,
                suggestion=cand.suggestion,
            )
        )
    return grounded, completion.usage, prompt_version, routing_reason


async def run_reviewer_agent(
    pr: PRData,
    triage: TriagePlan,
    role: ReviewerRole,
    llm: LLMJsonClient,
    ast_context: ASTContext | None = None,
) -> list[Finding]:
    """Run a specialist reviewer agent and enforce the mandatory Evidence Gate."""
    findings, _usage, _pv, _reason = await run_reviewer_agent_with_usage(
        pr, triage, role, llm, ast_context=ast_context
    )
    return findings


def deduplicate_findings(findings: list[Finding]) -> list[Finding]:
    """Deduplicate findings by (file_path, line, title), keeping highest severity."""
    best: dict[tuple[str, int | None, str], Finding] = {}
    for finding in findings:
        key = (finding.file_path.strip(), finding.line, finding.title.strip().lower())
        existing = best.get(key)
        if existing is None or _SEVERITY_RANK[finding.severity] > _SEVERITY_RANK[existing.severity]:
            best[key] = finding
    return sorted(best.values(), key=lambda f: (-_SEVERITY_RANK[f.severity], f.id))


async def run_patcher_agent_with_usage(
    pr: PRData,
    selected_findings: list[Finding],
    llm: LLMJsonClient,
    previous_patch: PatchProposal | None = None,
    human_feedback: str | None = None,
    revision: int = 1,
    ast_context: ASTContext | None = None,
    sandbox_error_log: str | None = None,
) -> tuple[PatchProposal, LLMUsage, str, str]:
    """Generate or revise a unified diff patch and return proposal + usage metadata."""
    findings_json = json.dumps([f.model_dump() for f in selected_findings], indent=2)
    sections = [
        _format_pr_context(pr),
        f"Selected Findings:\n{findings_json}",
    ]
    ast_text = _format_ast_context(ast_context)
    if ast_text:
        sections.append(ast_text)
    if previous_patch is not None:
        sections.append(f"Previous Patch (revision {previous_patch.revision}):\n{previous_patch.unified_diff}")
    if human_feedback:
        sections.append(f"Human Feedback:\n{human_feedback}")
    if sandbox_error_log:
        sections.append(
            "Sandbox Verification Failure Log (fix these errors in your patch):\n"
            f"{sandbox_error_log}"
        )
    user_prompt = "\n\n".join(sections)

    completion = await invoke_llm_json(llm, _PATCHER_SYSTEM_PROMPT, user_prompt, tier="strong")
    try:
        data = json.loads(extract_json_payload(completion.content))
        if not isinstance(data, dict):
            raise ValueError("Expected a JSON object.")
        if data.get("addressed_finding_ids") is None or data.get("addressed_finding_ids") == []:
            data["addressed_finding_ids"] = [f.id for f in selected_findings]
        data["revision"] = revision
        proposal = PatchProposal.model_validate(data)
    except (json.JSONDecodeError, ValidationError, ValueError) as exc:
        raise ValueError(f"Patcher agent returned invalid JSON: {exc}") from exc
    return proposal, completion.usage, PATCHER_PROMPT_VERSION, "patcher_always_strong"


async def run_patcher_agent(
    pr: PRData,
    selected_findings: list[Finding],
    llm: LLMJsonClient,
    previous_patch: PatchProposal | None = None,
    human_feedback: str | None = None,
    revision: int = 1,
    ast_context: ASTContext | None = None,
    sandbox_error_log: str | None = None,
) -> PatchProposal:
    """Generate or revise a unified diff patch addressing selected findings."""
    proposal, _usage, _pv, _reason = await run_patcher_agent_with_usage(
        pr,
        selected_findings,
        llm,
        previous_patch=previous_patch,
        human_feedback=human_feedback,
        revision=revision,
        ast_context=ast_context,
        sandbox_error_log=sandbox_error_log,
    )
    return proposal
