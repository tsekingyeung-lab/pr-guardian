"use client";

import { useCallback, useEffect, useState } from "react";
import { fetchLatestEvalReport, type EvalReport } from "@/lib/workflowApi";

type CaseFilter = "all" | "bug" | "clean";

function toPct(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return value >= 0 && value <= 1 ? value * 100 : value;
}

function formatPct(value: number): string {
  return `${toPct(value).toFixed(1)}%`;
}

function formatUsd(value: number): string {
  return `$${(Number.isFinite(value) ? value : 0).toFixed(4)}`;
}

function ComparisonBarRow({
  label,
  baselineLabel,
  baselineValue,
  routedLabel,
  routedValue,
  lowerIsBetter = false,
}: {
  label: string;
  baselineLabel: string;
  baselineValue: number;
  routedLabel: string;
  routedValue: number;
  lowerIsBetter?: boolean;
}) {
  const maxVal = Math.max(baselineValue, routedValue, 0.00001);
  const baselinePct = Math.min(100, Math.max(3, (baselineValue / maxVal) * 100));
  const routedPct = Math.min(100, Math.max(3, (routedValue / maxVal) * 100));
  const routedWins = lowerIsBetter
    ? routedValue <= baselineValue
    : routedValue >= baselineValue;

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between text-xs">
        <span className="font-medium text-slate-300">{label}</span>
        {lowerIsBetter && baselineValue > 0 && (
          <span className="text-[11px] text-emerald-300">
            {routedValue < baselineValue
              ? `${(((baselineValue - routedValue) / baselineValue) * 100).toFixed(1)}% lower`
              : "Equal / higher"}
          </span>
        )}
      </div>

      <div className="space-y-1.5">
        <div className="flex items-center gap-3 text-[11px]">
          <span className="w-36 shrink-0 text-slate-400">
            Baseline Strong
          </span>
          <div className="h-3 flex-1 overflow-hidden rounded-full bg-slate-800">
            <div
              className="h-full rounded-full bg-purple-400/80"
              style={{ width: `${baselinePct}%` }}
            />
          </div>
          <span className="w-20 shrink-0 text-right font-mono text-slate-300">
            {baselineLabel}
          </span>
        </div>

        <div className="flex items-center gap-3 text-[11px]">
          <span className="w-36 shrink-0 text-slate-200">
            Routed Multi-Agent
          </span>
          <div className="h-3 flex-1 overflow-hidden rounded-full bg-slate-800">
            <div
              className={`h-full rounded-full ${
                routedWins ? "bg-emerald-400/90" : "bg-sky-400/90"
              }`}
              style={{ width: `${routedPct}%` }}
            />
          </div>
          <span className="w-20 shrink-0 text-right font-mono font-semibold text-white">
            {routedLabel}
          </span>
        </div>
      </div>
    </div>
  );
}

export default function EvalDashboardTab() {
  const [report, setReport] = useState<EvalReport | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState<CaseFilter>("all");

  const loadReport = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError("");
    try {
      const data = await fetchLatestEvalReport(signal);
      setReport(data);
    } catch (err) {
      if (signal?.aborted) return;
      setError(
        err instanceof Error ? err.message : "Failed to load eval report"
      );
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    loadReport(controller.signal);
    return () => controller.abort();
  }, [loadReport]);

  const cases = report && Array.isArray(report.cases) ? report.cases : [];
  const filteredCases = cases.filter((c) => {
    if (filter === "bug") return !c.is_clean;
    if (filter === "clean") return c.is_clean;
    return true;
  });

  const recallPct = report ? toPct(report.metrics.finding_recall) : 0;
  const fpPct = report ? toPct(report.metrics.false_positive_rate) : 0;
  const groundPct = report
    ? toPct(report.metrics.evidence_grounding_rate)
    : 0;
  const patchPct = report ? toPct(report.metrics.patch_pass_rate) : 0;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-lg font-semibold text-white">Eval Benchmark</h2>
            {report && (
              <span
                className={`rounded-full border px-2.5 py-0.5 text-[10px] font-semibold uppercase ${
                  report.mode === "live"
                    ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                    : "border-amber-500/40 bg-amber-500/15 text-amber-300"
                }`}
              >
                {report.mode}
              </span>
            )}
          </div>
          {report && (
            <p className="mt-0.5 text-xs text-slate-400">
              {report.dataset_size} cases ({report.bug_cases} bug PRs,{" "}
              {report.clean_cases} clean PRs) · Generated{" "}
              <span className="font-mono text-slate-300">
                {report.generated_at}
              </span>
            </p>
          )}
        </div>
        <button
          type="button"
          onClick={() => loadReport()}
          disabled={loading}
          className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-50"
        >
          {loading ? "Refreshing..." : "Refresh"}
        </button>
      </div>

      {error && (
        <div className="rounded-lg border border-red-500/40 bg-red-500/10 p-4 text-sm text-red-300">
          {error}
        </div>
      )}

      {loading && !report ? (
        <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-8 text-center text-sm text-slate-400">
          Loading evaluation benchmark...
        </div>
      ) : report ? (
        <>
          {report.mode !== "live" && (
            <div className="rounded-lg border border-amber-500/50 bg-amber-500/15 p-4 text-xs leading-relaxed text-amber-200">
              <div className="font-semibold text-amber-300">
                Simulated {report.mode} report — not live LLM measurements
              </div>
              <p className="mt-1">
                The metrics, case outcomes, and baseline comparison bars below
                are deterministic{" "}
                <span className="font-mono font-semibold text-amber-100">
                  {report.mode}
                </span>{" "}
                pipeline verification outputs generated without calling an LLM.
                To run against live models, execute:{" "}
                <code className="rounded bg-slate-950/80 px-1.5 py-0.5 font-mono text-[11px] text-amber-100">
                  python -m evals.run_eval --mode live
                </code>
              </p>
            </div>
          )}

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className="rounded-lg border border-slate-800 bg-slate-900/80 p-4">
              <div className="text-[11px] font-medium uppercase tracking-wider text-slate-400">
                Finding Recall
              </div>
              <div
                className={`mt-1.5 font-mono text-2xl font-bold ${
                  recallPct >= 80
                    ? "text-emerald-300"
                    : recallPct >= 60
                    ? "text-amber-300"
                    : "text-red-300"
                }`}
              >
                {recallPct.toFixed(1)}%
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-slate-900/80 p-4">
              <div className="text-[11px] font-medium uppercase tracking-wider text-slate-400">
                False Positive Rate
              </div>
              <div
                className={`mt-1.5 font-mono text-2xl font-bold ${
                  fpPct <= 10
                    ? "text-emerald-300"
                    : fpPct <= 25
                    ? "text-amber-300"
                    : "text-red-300"
                }`}
              >
                {fpPct.toFixed(1)}%
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-slate-900/80 p-4">
              <div className="text-[11px] font-medium uppercase tracking-wider text-slate-400">
                Evidence Grounding
              </div>
              <div
                className={`mt-1.5 font-mono text-2xl font-bold ${
                  groundPct >= 85 ? "text-emerald-300" : "text-sky-300"
                }`}
              >
                {groundPct.toFixed(1)}%
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-slate-900/80 p-4">
              <div className="text-[11px] font-medium uppercase tracking-wider text-slate-400">
                Patch Pass Rate
              </div>
              <div
                className={`mt-1.5 font-mono text-2xl font-bold ${
                  patchPct >= 80
                    ? "text-emerald-300"
                    : patchPct >= 60
                    ? "text-amber-300"
                    : "text-red-300"
                }`}
              >
                {patchPct.toFixed(1)}%
              </div>
            </div>
          </div>

          <section className="space-y-4 rounded-lg border border-slate-800 bg-slate-900/80 p-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h3 className="text-sm font-semibold text-white">
                  Baseline (Single Strong) vs. Routed (Multi-Agent)
                </h3>
                <p className="text-xs text-slate-400">
                  Avg cost, latency, and recall comparison across the benchmark
                  suite.
                </p>
              </div>
              <span className="rounded-full border border-emerald-500/40 bg-emerald-500/15 px-3 py-1 text-xs font-semibold text-emerald-300">
                Cost Savings {(report.metrics.cost_savings_pct || 0).toFixed(1)}%
              </span>
            </div>

            <div className="space-y-4 pt-1">
              <ComparisonBarRow
                label="Average Cost (USD)"
                baselineLabel={formatUsd(
                  report.comparison.baseline_single_strong.avg_cost_usd
                )}
                baselineValue={
                  report.comparison.baseline_single_strong.avg_cost_usd
                }
                routedLabel={formatUsd(
                  report.comparison.routed_multi_agent.avg_cost_usd
                )}
                routedValue={report.comparison.routed_multi_agent.avg_cost_usd}
                lowerIsBetter
              />
              <ComparisonBarRow
                label="Average Latency (ms)"
                baselineLabel={`${Math.round(
                  report.comparison.baseline_single_strong.avg_latency_ms
                )}ms`}
                baselineValue={
                  report.comparison.baseline_single_strong.avg_latency_ms
                }
                routedLabel={`${Math.round(
                  report.comparison.routed_multi_agent.avg_latency_ms
                )}ms`}
                routedValue={report.comparison.routed_multi_agent.avg_latency_ms}
                lowerIsBetter
              />
              <ComparisonBarRow
                label="Finding Recall"
                baselineLabel={formatPct(
                  report.comparison.baseline_single_strong.finding_recall
                )}
                baselineValue={toPct(
                  report.comparison.baseline_single_strong.finding_recall
                )}
                routedLabel={formatPct(
                  report.comparison.routed_multi_agent.finding_recall
                )}
                routedValue={toPct(
                  report.comparison.routed_multi_agent.finding_recall
                )}
              />
            </div>
          </section>

          <section className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                Benchmark Cases ({filteredCases.length})
              </h3>
              <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-1 text-xs">
                {(
                  [
                    { id: "all", label: `All (${cases.length})` },
                    {
                      id: "bug",
                      label: `Bug PRs (${cases.filter((c) => !c.is_clean).length})`,
                    },
                    {
                      id: "clean",
                      label: `Clean PRs (${cases.filter((c) => c.is_clean).length})`,
                    },
                  ] as const
                ).map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => setFilter(item.id)}
                    className={`rounded-md px-3 py-1 font-medium transition-colors ${
                      filter === item.id
                        ? "bg-indigo-600 text-white"
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-900/70">
              <table className="min-w-full divide-y divide-slate-800 text-left text-xs">
                <thead className="bg-slate-950/70 text-[11px] uppercase tracking-wider text-slate-400">
                  <tr>
                    <th className="px-4 py-3 font-medium">Case</th>
                    <th className="px-4 py-3 font-medium">Category</th>
                    <th className="px-4 py-3 font-medium">Result</th>
                    <th className="px-4 py-3 font-medium text-right">
                      Grounding
                    </th>
                    <th className="px-4 py-3 font-medium text-center">Patch</th>
                    <th className="px-4 py-3 font-medium text-center">Tier</th>
                    <th className="px-4 py-3 font-medium text-right">
                      Latency
                    </th>
                    <th className="px-4 py-3 font-medium text-right">Cost</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/80">
                  {filteredCases.map((c, idx) => (
                    <tr
                      key={`${c.id}-${idx}`}
                      className="hover:bg-slate-800/40"
                    >
                      <td className="px-4 py-2.5">
                        <div className="font-medium text-slate-200">
                          {c.title}
                        </div>
                        <div className="font-mono text-[10px] text-slate-500">
                          {c.id}
                        </div>
                      </td>
                      <td className="px-4 py-2.5">
                        <span className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 text-[10px] text-slate-300">
                          {c.category}
                        </span>
                      </td>
                      <td className="px-4 py-2.5">
                        {c.is_clean ? (
                          <span
                            className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
                              c.false_positives === 0
                                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                                : "border-red-500/40 bg-red-500/15 text-red-300"
                            }`}
                          >
                            {c.false_positives === 0
                              ? "Clean (0 FP)"
                              : `${c.false_positives} FP`}
                          </span>
                        ) : (
                          <span
                            className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
                              c.found_expected
                                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                                : "border-red-500/40 bg-red-500/15 text-red-300"
                            }`}
                          >
                            {c.found_expected ? "Found" : "Missed"}
                          </span>
                        )}
                      </td>
                      <td className="px-4 py-2.5 text-right font-mono text-slate-300">
                        {formatPct(c.grounded_ratio)}
                      </td>
                      <td className="px-4 py-2.5 text-center">
                        {c.patch_passed === null ||
                        c.patch_passed === undefined ? (
                          <span className="text-slate-500">N/A</span>
                        ) : c.patch_passed ? (
                          <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 text-[10px] font-medium text-emerald-300">
                            Pass
                          </span>
                        ) : (
                          <span className="rounded border border-red-500/40 bg-red-500/15 px-2 py-0.5 text-[10px] font-medium text-red-300">
                            Fail
                          </span>
                        )}
                      </td>
                      <td className="px-4 py-2.5 text-center">
                        <span
                          className={`rounded-full border px-2 py-0.5 text-[10px] font-medium uppercase ${
                            c.routed_tier.toLowerCase().includes("fast")
                              ? "border-sky-500/40 bg-sky-500/15 text-sky-300"
                              : "border-purple-500/40 bg-purple-500/15 text-purple-300"
                          }`}
                        >
                          {c.routed_tier}
                        </span>
                      </td>
                      <td className="px-4 py-2.5 text-right font-mono text-slate-300">
                        {Math.round(c.latency_ms)}ms
                      </td>
                      <td className="px-4 py-2.5 text-right font-mono text-slate-200">
                        {formatUsd(c.cost_usd)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      ) : null}
    </div>
  );
}
