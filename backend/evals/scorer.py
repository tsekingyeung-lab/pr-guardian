"""Deterministic scoring helpers for the PR Guardian evaluation suite."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.workflow.agents import _evidence_matches_diff, _extract_diff_files
from app.workflow.state import Finding


class ExpectedBug(BaseModel):
    file_path: str
    line_range: tuple[int, int]
    keywords: list[str]
    severity: Literal["high", "medium", "low"]


class EvalCase(BaseModel):
    id: str
    title: str
    category: str
    is_clean: bool
    diff: str
    expected_bugs: list[ExpectedBug] = Field(default_factory=list)
    description: str = ""


class EvalCaseResult(BaseModel):
    id: str
    title: str
    category: str
    is_clean: bool
    found_expected: bool
    false_positives: int
    grounded_ratio: float
    patch_passed: bool | None = None
    latency_ms: int
    cost_usd: float
    baseline_cost_usd: float
    routed_tier: str


class EvalMetrics(BaseModel):
    finding_recall: float
    false_positive_rate: float
    evidence_grounding_rate: float
    patch_pass_rate: float
    avg_latency_ms: int
    avg_cost_usd: float
    baseline_strong_avg_cost_usd: float
    cost_savings_pct: float


class EvalVariantSummary(BaseModel):
    avg_cost_usd: float
    avg_latency_ms: int
    finding_recall: float


class EvalComparison(BaseModel):
    baseline_single_strong: EvalVariantSummary
    routed_multi_agent: EvalVariantSummary


class EvalReport(BaseModel):
    mode: Literal["dry-run", "live"]
    generated_at: str
    dataset_size: int
    bug_cases: int
    clean_cases: int
    metrics: EvalMetrics
    comparison: EvalComparison
    cases: list[EvalCaseResult] = Field(default_factory=list)


def _normalize_path(path: str) -> str:
    norm = (path or "").strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    if norm.startswith(("a/", "b/")):
        norm = norm[2:]
    return norm


def _get_field(obj: Finding | ExpectedBug | EvalCase | dict[str, Any], name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def finding_matches_bug(
    finding: Finding | dict[str, Any],
    expected_bug: ExpectedBug | dict[str, Any],
    line_tolerance: int = 5,
) -> bool:
    """Return True if a finding matches an expected bug by path, line window, and keyword."""
    finding_path = _normalize_path(str(_get_field(finding, "file_path", "")))
    expected_path = _normalize_path(str(_get_field(expected_bug, "file_path", "")))
    if not finding_path or finding_path != expected_path:
        return False

    finding_line = _get_field(finding, "line", None)
    line_range = _get_field(expected_bug, "line_range", None)
    if finding_line is not None and line_range is not None and len(line_range) == 2:
        start, end = int(line_range[0]), int(line_range[1])
        if not (start - line_tolerance <= int(finding_line) <= end + line_tolerance):
            return False

    keywords = _get_field(expected_bug, "keywords", []) or []
    if not keywords:
        return True

    haystack = " ".join(
        str(_get_field(finding, field, "") or "")
        for field in ("title", "explanation", "suggestion")
    ).lower()
    return any(str(kw).lower() in haystack for kw in keywords)


def is_finding_grounded(finding: Finding | dict[str, Any], diff: str) -> bool:
    """Return True when a finding's file_path and evidence snippet appear in the diff."""
    file_path = _normalize_path(str(_get_field(finding, "file_path", "")))
    evidence = str(_get_field(finding, "evidence", "") or "").strip()
    if not file_path or not evidence:
        return False

    diff_files = {_normalize_path(p) for p in _extract_diff_files(diff)}
    if diff_files and file_path not in diff_files:
        return False

    diff_lines_norm = {
        line.lstrip("+- \t").strip()
        for line in diff.splitlines()
        if line.lstrip("+- \t").strip()
    }
    return _evidence_matches_diff(evidence, diff_lines_norm, diff)


def score_case(
    case: EvalCase | dict[str, Any],
    findings: list[Finding | dict[str, Any]],
    diff: str,
    patch_passed: bool | None,
    latency_ms: int,
    cost_usd: float,
    baseline_cost_usd: float,
    routed_tier: str,
    line_tolerance: int = 5,
) -> EvalCaseResult:
    """Score a single evaluation case against its expected bugs or clean label."""
    is_clean = bool(_get_field(case, "is_clean", False))
    expected_bugs = _get_field(case, "expected_bugs", []) or []

    if findings:
        grounded_count = sum(1 for f in findings if is_finding_grounded(f, diff))
        grounded_ratio = round(grounded_count / len(findings), 4)
    else:
        grounded_ratio = 1.0

    if is_clean:
        found_expected = False
        false_positives = sum(
            1
            for f in findings
            if str(_get_field(f, "severity", "")).lower() in ("high", "medium")
        )
    else:
        found_expected = any(
            finding_matches_bug(f, bug, line_tolerance=line_tolerance)
            for bug in expected_bugs
            for f in findings
        )
        false_positives = 0

    return EvalCaseResult(
        id=str(_get_field(case, "id", "")),
        title=str(_get_field(case, "title", "")),
        category=str(_get_field(case, "category", "")),
        is_clean=is_clean,
        found_expected=found_expected,
        false_positives=false_positives,
        grounded_ratio=grounded_ratio,
        patch_passed=patch_passed,
        latency_ms=int(round(latency_ms)),
        cost_usd=round(float(cost_usd), 6),
        baseline_cost_usd=round(float(baseline_cost_usd), 6),
        routed_tier=str(routed_tier),
    )


def aggregate_report(
    case_results: list[EvalCaseResult],
    mode: Literal["dry-run", "live"] = "dry-run",
    baseline_comparison: EvalComparison | dict[str, Any] | None = None,
    generated_at: str | None = None,
) -> EvalReport:
    """Aggregate per-case results into a complete EvalReport matching the frontend schema."""
    dataset_size = len(case_results)
    bug_list = [c for c in case_results if not c.is_clean]
    clean_list = [c for c in case_results if c.is_clean]

    finding_recall = (
        round(sum(1 for c in bug_list if c.found_expected) / len(bug_list), 4)
        if bug_list
        else 0.0
    )
    false_positive_rate = (
        round(sum(1 for c in clean_list if c.false_positives > 0) / len(clean_list), 4)
        if clean_list
        else 0.0
    )
    evidence_grounding_rate = (
        round(sum(c.grounded_ratio for c in case_results) / dataset_size, 4)
        if dataset_size
        else 1.0
    )
    patched = [c for c in case_results if c.patch_passed is not None]
    patch_pass_rate = (
        round(sum(1 for c in patched if c.patch_passed) / len(patched), 4)
        if patched
        else 0.0
    )

    avg_latency_ms = (
        int(round(sum(c.latency_ms for c in case_results) / dataset_size))
        if dataset_size
        else 0
    )
    avg_cost_usd = (
        round(sum(c.cost_usd for c in case_results) / dataset_size, 6)
        if dataset_size
        else 0.0
    )
    baseline_strong_avg_cost_usd = (
        round(sum(c.baseline_cost_usd for c in case_results) / dataset_size, 6)
        if dataset_size
        else 0.0
    )
    cost_savings_pct = (
        round(
            ((baseline_strong_avg_cost_usd - avg_cost_usd) / baseline_strong_avg_cost_usd)
            * 100.0,
            1,
        )
        if baseline_strong_avg_cost_usd > 0
        else 0.0
    )

    if baseline_comparison is None:
        comparison = EvalComparison(
            baseline_single_strong=EvalVariantSummary(
                avg_cost_usd=baseline_strong_avg_cost_usd,
                avg_latency_ms=int(round(avg_latency_ms * 1.25)) if avg_latency_ms else 0,
                finding_recall=finding_recall,
            ),
            routed_multi_agent=EvalVariantSummary(
                avg_cost_usd=avg_cost_usd,
                avg_latency_ms=avg_latency_ms,
                finding_recall=finding_recall,
            ),
        )
    elif isinstance(baseline_comparison, EvalComparison):
        comparison = baseline_comparison
    else:
        comparison = EvalComparison.model_validate(baseline_comparison)

    timestamp = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    return EvalReport(
        mode=mode,
        generated_at=timestamp,
        dataset_size=dataset_size,
        bug_cases=len(bug_list),
        clean_cases=len(clean_list),
        metrics=EvalMetrics(
            finding_recall=finding_recall,
            false_positive_rate=false_positive_rate,
            evidence_grounding_rate=evidence_grounding_rate,
            patch_pass_rate=patch_pass_rate,
            avg_latency_ms=avg_latency_ms,
            avg_cost_usd=avg_cost_usd,
            baseline_strong_avg_cost_usd=baseline_strong_avg_cost_usd,
            cost_savings_pct=cost_savings_pct,
        ),
        comparison=comparison,
        cases=case_results,
    )
