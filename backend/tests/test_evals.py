"""Tests for the PR Guardian evaluation dataset, scorer, and runner."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.github_client import PRData
from app.observability.routing import select_reviewer_tier
from app.workflow.state import Finding
from evals.run_eval import (
    DEFAULT_DATASET_PATH,
    load_dataset,
    main as run_eval_main,
    render_markdown_report,
    run_dry_run,
)
from evals.scorer import (
    EvalCase,
    EvalReport,
    ExpectedBug,
    aggregate_report,
    finding_matches_bug,
    is_finding_grounded,
    score_case,
)

SAMPLE_DIFF = (
    "diff --git a/app/db/users.py b/app/db/users.py\n"
    "--- a/app/db/users.py\n"
    "+++ b/app/db/users.py\n"
    "@@ -10,2 +10,5 @@\n"
    " def get_user_by_id(conn, user_id: int):\n"
    '     return conn.execute("SELECT id FROM users WHERE id = %s", (user_id,)).fetchone()\n'
    "+\n"
    "+def get_user_by_email(conn, email: str):\n"
    "+    query = f\"SELECT id FROM users WHERE email = '{email}'\"\n"
    "+    return conn.execute(query).fetchone()\n"
)


def _make_finding(**overrides) -> Finding:
    base = {
        "id": "security-1",
        "agent": "security",
        "file_path": "app/db/users.py",
        "line": 14,
        "severity": "high",
        "title": "SQL injection in email lookup",
        "evidence": "query = f\"SELECT id FROM users WHERE email = '{email}'\"",
        "explanation": "Interpolating email directly enables SQL injection.",
        "suggestion": "Use a parameterized query with placeholders.",
    }
    base.update(overrides)
    return Finding(**base)


def test_dataset_counts_categories_and_valid_unified_diffs():
    cases = load_dataset(DEFAULT_DATASET_PATH)
    assert len(cases) == 25

    bugs = [c for c in cases if not c.is_clean]
    cleans = [c for c in cases if c.is_clean]
    assert len(bugs) == 20
    assert len(cleans) == 5

    ids = [c.id for c in cases]
    assert len(ids) == len(set(ids)), "Case IDs must be unique"

    for case in cases:
        assert "diff --git a/" in case.diff
        assert "--- a/" in case.diff
        assert "+++ b/" in case.diff
        hunk_match = re.search(r"@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@", case.diff)
        assert hunk_match is not None, f"Missing valid hunk header in {case.id}"
        if case.is_clean:
            assert case.expected_bugs == [], f"Clean case {case.id} must have no expected_bugs"
        else:
            assert len(case.expected_bugs) >= 1, f"Bug case {case.id} needs expected_bugs"
            for bug in case.expected_bugs:
                start, end = bug.line_range
                assert start <= end
                assert len(bug.keywords) >= 1
                assert f"b/{bug.file_path}" in case.diff


def test_dataset_hunk_line_counts_match_diff_body():
    cases = load_dataset(DEFAULT_DATASET_PATH)
    for case in cases:
        lines = case.diff.splitlines()
        hunk_idx = next(i for i, line in enumerate(lines) if line.startswith("@@ "))
        m = re.match(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", lines[hunk_idx])
        assert m is not None, f"Bad hunk header in {case.id}"
        expected_old = int(m.group(2)) if m.group(2) is not None else 1
        expected_new = int(m.group(4)) if m.group(4) is not None else 1

        body = lines[hunk_idx + 1 :]
        actual_old = sum(1 for l in body if l.startswith((" ", "-")))
        actual_new = sum(1 for l in body if l.startswith((" ", "+")))
        assert actual_old == expected_old, f"{case.id}: old count {actual_old} != {expected_old}"
        assert actual_new == expected_new, f"{case.id}: new count {actual_new} != {expected_new}"


def test_finding_matches_bug_tp_line_tolerance_and_keywords():
    bug = ExpectedBug(
        file_path="app/db/users.py",
        line_range=(12, 15),
        keywords=["sql", "injection"],
        severity="high",
    )

    # Exact match within range.
    assert finding_matches_bug(_make_finding(line=14), bug) is True

    # Normalized path prefix works.
    assert finding_matches_bug(_make_finding(file_path="b/app/db/users.py"), bug) is True
    assert finding_matches_bug(_make_finding(file_path="./app/db/users.py"), bug) is True

    # Line tolerance boundary (+5 / -5 allowed, +6 rejected).
    assert finding_matches_bug(_make_finding(line=20), bug, line_tolerance=5) is True
    assert finding_matches_bug(_make_finding(line=7), bug, line_tolerance=5) is True
    assert finding_matches_bug(_make_finding(line=21), bug, line_tolerance=5) is False
    assert finding_matches_bug(_make_finding(line=6), bug, line_tolerance=5) is False

    # None line still matches if path + keyword match.
    assert finding_matches_bug(_make_finding(line=None), bug) is True

    # Wrong file path -> False.
    assert finding_matches_bug(_make_finding(file_path="app/other.py"), bug) is False

    # Case-insensitive keyword match across suggestion only -> True.
    assert (
        finding_matches_bug(
            _make_finding(
                title="Query formatting issue",
                explanation="Constructs query string dynamically.",
                suggestion="Prevent SQL risks with bound parameters.",
            ),
            bug,
        )
        is True
    )

    # No matching keyword -> False.
    assert (
        finding_matches_bug(
            _make_finding(
                title="Style nit",
                explanation="Variable name could be clearer.",
                suggestion="Rename query to stmt.",
            ),
            bug,
        )
        is False
    )


def test_is_finding_grounded_checks_file_and_evidence():
    assert is_finding_grounded(_make_finding(), SAMPLE_DIFF) is True

    # Fabricated evidence fails grounding.
    hallucinated = _make_finding(evidence="os.system(user_input)")
    assert is_finding_grounded(hallucinated, SAMPLE_DIFF) is False

    # Wrong file fails grounding.
    wrong_file = _make_finding(file_path="app/not_in_diff.py")
    assert is_finding_grounded(wrong_file, SAMPLE_DIFF) is False

    # Empty evidence fails grounding.
    empty_ev = _make_finding(evidence="   ")
    assert is_finding_grounded(empty_ev, SAMPLE_DIFF) is False


def test_score_case_bug_and_clean_edge_cases():
    bug_case = EvalCase(
        id="bug-x",
        title="Lookup bug",
        category="sql_injection",
        is_clean=False,
        diff=SAMPLE_DIFF,
        expected_bugs=[
            ExpectedBug(
                file_path="app/db/users.py",
                line_range=(12, 15),
                keywords=["sql", "injection"],
                severity="high",
            )
        ],
    )

    # Mixed grounded/ungrounded findings: 1 TP, 0.5 grounding ratio.
    res_tp = score_case(
        bug_case,
        [_make_finding(), _make_finding(evidence="not in diff", title="Noise")],
        SAMPLE_DIFF,
        patch_passed=True,
        latency_ms=1100,
        cost_usd=0.002,
        baseline_cost_usd=0.005,
        routed_tier="strong",
    )
    assert res_tp.found_expected is True
    assert res_tp.false_positives == 0
    assert res_tp.grounded_ratio == pytest.approx(0.5)
    assert res_tp.patch_passed is True

    # Empty findings on bug case -> FN, grounded_ratio defaults to 1.0.
    res_fn = score_case(
        bug_case,
        [],
        SAMPLE_DIFF,
        patch_passed=None,
        latency_ms=900,
        cost_usd=0.001,
        baseline_cost_usd=0.004,
        routed_tier="fast",
    )
    assert res_fn.found_expected is False
    assert res_fn.grounded_ratio == 1.0
    assert res_fn.patch_passed is None

    # Clean case: low severity does NOT count as FP; medium & high DO count.
    clean_case = EvalCase(
        id="clean-x",
        title="Clean change",
        category="parameterized_sql",
        is_clean=True,
        diff=SAMPLE_DIFF,
        expected_bugs=[],
    )
    res_clean = score_case(
        clean_case,
        [
            _make_finding(severity="low", title="Minor style note"),
            _make_finding(severity="medium", title="Potential issue"),
            _make_finding(severity="high", title="False alarm"),
        ],
        SAMPLE_DIFF,
        patch_passed=None,
        latency_ms=800,
        cost_usd=0.0008,
        baseline_cost_usd=0.0032,
        routed_tier="fast",
    )
    assert res_clean.found_expected is False
    assert res_clean.false_positives == 2
    assert res_clean.grounded_ratio == 1.0


def test_aggregate_report_and_dry_run_schema(tmp_path: Path):
    out_json = tmp_path / "report.json"
    out_md = tmp_path / "report.md"

    exit_code = run_eval_main(
        [
            "--mode",
            "dry-run",
            "--dataset",
            str(DEFAULT_DATASET_PATH),
            "--output-json",
            str(out_json),
            "--output-md",
            str(out_md),
        ]
    )
    assert exit_code == 0
    assert out_json.exists()
    assert out_md.exists()

    payload = json.loads(out_json.read_text(encoding="utf-8"))
    report = EvalReport.model_validate(payload)

    # Exact top-level keys expected by EvalDashboardTab.tsx.
    assert set(payload.keys()) == {
        "mode",
        "generated_at",
        "dataset_size",
        "bug_cases",
        "clean_cases",
        "metrics",
        "comparison",
        "cases",
    }
    assert report.mode == "dry-run"
    assert report.dataset_size == 25
    assert report.bug_cases == 20
    assert report.clean_cases == 5
    assert len(report.cases) == 25
    assert 0.0 < report.metrics.finding_recall <= 1.0
    assert report.metrics.false_positive_rate == 0.0
    assert report.metrics.evidence_grounding_rate == 1.0
    assert 0.0 < report.metrics.patch_pass_rate <= 1.0
    assert report.metrics.cost_savings_pct > 0.0

    # Exact comparison & metrics keys.
    assert set(payload["metrics"].keys()) == {
        "finding_recall",
        "false_positive_rate",
        "evidence_grounding_rate",
        "patch_pass_rate",
        "avg_latency_ms",
        "avg_cost_usd",
        "baseline_strong_avg_cost_usd",
        "cost_savings_pct",
    }
    assert set(payload["comparison"].keys()) == {
        "baseline_single_strong",
        "routed_multi_agent",
    }
    for variant in payload["comparison"].values():
        assert set(variant.keys()) == {
            "avg_cost_usd",
            "avg_latency_ms",
            "finding_recall",
        }
    for case_dict in payload["cases"]:
        assert set(case_dict.keys()) == {
            "id",
            "title",
            "category",
            "is_clean",
            "found_expected",
            "false_positives",
            "grounded_ratio",
            "patch_passed",
            "latency_ms",
            "cost_usd",
            "baseline_cost_usd",
            "routed_tier",
        }

    # Markdown honestly labels dry-run and gives exact live command.
    md_text = out_md.read_text(encoding="utf-8")
    assert "DRY-RUN" in md_text
    assert "--mode live" in md_text
    assert "Baseline (Single Strong) vs. Routed (Multi-Agent)" in md_text


def test_aggregate_report_handles_empty_cases():
    report = aggregate_report([], mode="dry-run")
    assert report.dataset_size == 0
    assert report.metrics.finding_recall == 0.0
    assert report.metrics.false_positive_rate == 0.0
    assert report.metrics.evidence_grounding_rate == 1.0
    assert report.metrics.patch_pass_rate == 0.0
    assert report.metrics.cost_savings_pct == 0.0
    md = render_markdown_report(run_dry_run(load_dataset(DEFAULT_DATASET_PATH)))
    assert "dry-run" in md


def test_dry_run_routed_tier_matches_select_reviewer_tier():
    cases = load_dataset(DEFAULT_DATASET_PATH)
    report = run_dry_run(cases)
    by_id = {r.id: r for r in report.cases}

    for case in cases:
        pr = PRData(
            owner="eval",
            repo="benchmark",
            number=1,
            title=case.title,
            diff=case.diff,
        )
        expected_tier, _reason = select_reviewer_tier(pr, "correctness")
        assert by_id[case.id].routed_tier == expected_tier, (
            f"{case.id}: routed_tier={by_id[case.id].routed_tier} != expected={expected_tier}"
        )

    # Specifically confirm security-keyword cases flagged in review match real router.
    for cid in ("clean-01", "clean-02", "bug-14"):
        assert by_id[cid].routed_tier == "strong"

