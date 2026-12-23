"use client";

import { useCallback, useEffect, useState } from "react";
import TraceTimeline from "@/components/TraceTimeline";
import {
  fetchTraceDetail,
  fetchTraces,
  type WorkflowTraceSummary,
} from "@/lib/workflowApi";

function formatShortPr(url: string): string {
  const m = url.match(/github\.com\/([^/]+\/[^/]+)\/pull\/(\d+)/i);
  if (m) return `${m[1]}#${m[2]}`;
  return url || "—";
}

function formatLatency(ms: number): string {
  const value = Number.isFinite(ms) ? Math.max(0, Math.round(ms)) : 0;
  return value >= 1000 ? `${(value / 1000).toFixed(2)}s` : `${value}ms`;
}

function statusBadgeClass(status: string): string {
  const s = (status || "").toLowerCase();
  if (s === "approved" || s === "completed_no_findings") {
    return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
  }
  if (s === "aborted" || s === "failed" || s === "error") {
    return "border-red-500/40 bg-red-500/15 text-red-300";
  }
  if (s === "max_revisions_reached") {
    return "border-amber-500/40 bg-amber-500/15 text-amber-300";
  }
  return "border-slate-700 bg-slate-800 text-slate-300";
}

export default function TraceHistoryTab() {
  const [traces, setTraces] = useState<WorkflowTraceSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<WorkflowTraceSummary | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState("");

  const loadTraces = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError("");
    try {
      const list = await fetchTraces(signal);
      setTraces(list);
    } catch (err) {
      if (signal?.aborted) return;
      setError(err instanceof Error ? err.message : "Failed to load traces");
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    loadTraces(controller.signal);
    return () => controller.abort();
  }, [loadTraces]);

  async function handleSelectTrace(threadId: string) {
    setSelectedId(threadId);
    setDetail(null);
    setDetailError("");
    setDetailLoading(true);
    try {
      const data = await fetchTraceDetail(threadId);
      setDetail(data);
    } catch (err) {
      setDetailError(
        err instanceof Error ? err.message : "Failed to load trace detail"
      );
    } finally {
      setDetailLoading(false);
    }
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-white">Trace History</h2>
          <p className="text-xs text-slate-400">
            Inspect recorded live and replay runs with span-level latency,
            routing tiers, tokens, and cost savings.
          </p>
        </div>
        <button
          type="button"
          onClick={() => loadTraces()}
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

      {loading && traces.length === 0 ? (
        <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-8 text-center text-sm text-slate-400">
          Loading trace history...
        </div>
      ) : !loading && traces.length === 0 && !error ? (
        <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-8 text-center text-sm text-slate-400">
          No traces recorded yet. Run an Interactive Replay or Live GitHub PR in
          the Workflow tab to populate trace history.
        </div>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-900/70">
          <table className="min-w-full divide-y divide-slate-800 text-left text-xs">
            <thead className="bg-slate-950/70 text-[11px] uppercase tracking-wider text-slate-400">
              <tr>
                <th className="px-4 py-3 font-medium">Mode</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 font-medium">PR</th>
                <th className="px-4 py-3 font-medium text-right">Spans</th>
                <th className="px-4 py-3 font-medium text-right">Latency</th>
                <th className="px-4 py-3 font-medium text-right">Cost</th>
                <th className="px-4 py-3 font-medium text-right">Savings</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/80">
              {traces.map((t, idx) => {
                const isSelected = selectedId === t.thread_id;
                return (
                  <tr
                    key={`${t.thread_id}-${idx}`}
                    onClick={() => handleSelectTrace(t.thread_id)}
                    className={`cursor-pointer transition-colors ${
                      isSelected
                        ? "bg-indigo-950/35"
                        : "hover:bg-slate-800/50"
                    }`}
                  >
                    <td className="px-4 py-3">
                      <span
                        className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase ${
                          t.mode === "replay"
                            ? "border-sky-500/40 bg-sky-500/15 text-sky-300"
                            : "border-indigo-500/40 bg-indigo-500/15 text-indigo-300"
                        }`}
                      >
                        {t.mode}
                      </span>
                    </td>
                    <td className="px-4 py-3">
                      <span
                        className={`rounded border px-2 py-0.5 text-[10px] font-medium ${statusBadgeClass(
                          t.status
                        )}`}
                      >
                        {t.status}
                      </span>
                    </td>
                    <td
                      className="max-w-xs truncate px-4 py-3 font-mono text-slate-200"
                      title={t.pr_url}
                    >
                      {formatShortPr(t.pr_url)}
                    </td>
                    <td className="px-4 py-3 text-right font-mono text-slate-300">
                      {t.span_count}
                    </td>
                    <td className="px-4 py-3 text-right font-mono text-slate-300">
                      {formatLatency(t.total_latency_ms)}
                    </td>
                    <td className="px-4 py-3 text-right font-mono text-slate-200">
                      ${(t.total_cost_usd || 0).toFixed(4)}
                    </td>
                    <td className="px-4 py-3 text-right">
                      <span
                        className={`rounded-full border px-2 py-0.5 font-mono text-[10px] font-semibold ${
                          t.cost_savings_pct > 0
                            ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                            : "border-slate-700 bg-slate-800 text-slate-400"
                        }`}
                      >
                        {(t.cost_savings_pct || 0).toFixed(1)}%
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {detailLoading && (
        <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-6 text-center text-xs text-slate-400">
          Loading trace spans...
        </div>
      )}

      {detailError && (
        <div className="rounded-lg border border-red-500/40 bg-red-500/10 p-4 text-xs text-red-300">
          {detailError}
        </div>
      )}

      {detail && (
        <TraceTimeline
          spans={Array.isArray(detail.spans) ? detail.spans : []}
          summary={detail}
          title={`Trace Detail · ${formatShortPr(detail.pr_url)}`}
        />
      )}
    </div>
  );
}
