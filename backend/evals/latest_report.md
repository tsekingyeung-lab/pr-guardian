# PR Guardian Evaluation Report

- **Mode:** `dry-run`
- **Generated at:** `2026-12-23T19:19:53Z`
- **Dataset:** 25 cases (20 bug PRs, 5 clean PRs)

> **DRY-RUN PIPELINE VERIFICATION REPORT**
>
> This report was generated with **deterministic simulated outputs** (no live LLM API calls, no API key required).
> It verifies the dataset integrity, Evidence Gate grounding checks, deterministic scorer, and report schema.
> To measure real model performance with live agents, run:
>
> ```powershell
> cd C:\Users\Administrator\.gemini\antigravity\scratch\pr-guardian\backend
> $env:OPENAI_API_KEY="sk-..."
> .\.venv\Scripts\python.exe -m evals.run_eval --mode live
> ```

## Summary Metrics

| Metric | Value |
| --- | ---: |
| Finding Recall | 85.0% |
| False Positive Rate | 0.0% |
| Evidence Grounding Rate | 100.0% |
| Patch Pass Rate | 82.3% |
| Average Latency | 1497 ms |
| Average Cost (Routed) | $0.006264 |
| Average Cost (Baseline Strong) | $0.012599 |
| Cost Savings | 50.3% |

## Baseline (Single Strong) vs. Routed (Multi-Agent)

| Variant | Avg Cost (USD) | Avg Latency (ms) | Finding Recall |
| --- | ---: | ---: | ---: |
| Baseline Single Strong | $0.012599 | 1916 | 80.0% |
| Routed Multi-Agent | $0.006264 | 1497 | 85.0% |

## Per-Case Results

| ID | Category | Type | Outcome | Grounded | Patch | Tier | Latency (ms) | Cost (USD) |
| --- | --- | --- | --- | ---: | --- | --- | ---: | ---: |
| bug-01 | sql_injection | bug | found | 100% | pass | strong | 1740 | $0.009737 |
| bug-02 | command_injection | bug | found | 100% | pass | strong | 1850 | $0.010276 |
| bug-03 | path_traversal | bug | found | 100% | pass | strong | 1960 | $0.010815 |
| bug-04 | code_injection | bug | found | 100% | pass | strong | 2070 | $0.010953 |
| bug-05 | ssrf | bug | found | 100% | fail | strong | 2180 | $0.010471 |
| bug-06 | hardcoded_secret | bug | found | 100% | pass | strong | 1740 | $0.010260 |
| bug-07 | weak_password_hash | bug | found | 100% | pass | strong | 1850 | $0.010397 |
| bug-08 | insecure_yaml | bug | found | 100% | pass | strong | 1960 | $0.010937 |
| bug-09 | insecure_deserialization | bug | found | 100% | pass | strong | 2070 | $0.010455 |
| bug-10 | none_dereference | bug | found | 100% | fail | fast | 1290 | $0.005281 |
| bug-11 | off_by_one | bug | missed | 100% | N/A | fast | 960 | $0.000499 |
| bug-12 | division_by_zero | bug | found | 100% | pass | fast | 1470 | $0.005563 |
| bug-13 | mutable_default_arg | bug | found | 100% | pass | fast | 1200 | $0.005243 |
| bug-14 | resource_leak | bug | found | 100% | pass | fast | 1290 | $0.005406 |
| bug-15 | missing_timeout | bug | found | 100% | pass | fast | 1380 | $0.005569 |
| bug-16 | bare_except | bug | found | 100% | pass | fast | 1470 | $0.005286 |
| bug-17 | regex_redos | bug | missed | 100% | N/A | strong | 1430 | $0.005121 |
| bug-18 | open_redirect | bug | found | 100% | pass | strong | 1960 | $0.010560 |
| bug-19 | missing_auth_check | bug | found | 100% | fail | strong | 2070 | $0.010697 |
| bug-20 | race_condition | bug | missed | 100% | N/A | fast | 1050 | $0.000556 |
| clean-01 | parameterized_sql | clean | clean (0 FP) | 100% | N/A | fast | 780 | $0.000468 |
| clean-02 | safe_pathlib | clean | clean (0 FP) | 100% | N/A | fast | 870 | $0.000479 |
| clean-03 | type_hints_refactor | clean | clean (0 FP) | 100% | N/A | fast | 960 | $0.000517 |
| clean-04 | docstrings_and_logging | clean | clean (0 FP) | 100% | N/A | fast | 1050 | $0.000556 |
| clean-05 | idiomatic_context_manager | clean | clean (0 FP) | 100% | N/A | fast | 780 | $0.000486 |
