"""PR Guardian deterministic evaluation suite (dataset, scorer, runner)."""

from evals.scorer import (
    EvalCase,
    EvalCaseResult,
    EvalComparison,
    EvalMetrics,
    EvalReport,
    EvalVariantSummary,
    ExpectedBug,
    aggregate_report,
    finding_matches_bug,
    is_finding_grounded,
    score_case,
)

__all__ = [
    "EvalCase",
    "EvalCaseResult",
    "EvalComparison",
    "EvalMetrics",
    "EvalReport",
    "EvalVariantSummary",
    "ExpectedBug",
    "aggregate_report",
    "finding_matches_bug",
    "is_finding_grounded",
    "score_case",
]
