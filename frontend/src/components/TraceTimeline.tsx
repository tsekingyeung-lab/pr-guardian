"use client";

import { useState } from "react";
import type { TraceSpan, WorkflowTraceSummary } from "@/lib/workflowApi";

interface TraceTimelineProps {
  spans: TraceSpan[];
  summary?: Partial<WorkflowTraceSummary>;
  title?: string;
}

const TIER_BADGE: Record<"fast" | "strong", string> = {
  fast: "border-sky-500/40 bg-sky-500/15 text-sky-300",
  strong: "border-purple-500/40 bg-purple-500/15 text-purple-300",
};

function formatUsd(amount: number): string {
  const value = Number.isFinite(amount) ? amount : 0;
  return `$${value.toFixed(4)}`;
}

function formatLatency(ms: number): string {
  const value = Number.isFinite(ms) ? Math.max(0, Math.round(ms)) : 0;
  if (value >= 1000) {
    return `${(value / 1000).toFixed(2)}s`;
  }
  return `${value}ms`;
}

function getBarColor(span: TraceSpan): string {
  const status = (span.status || "").toLowerCase();
  if (status === "failed" || status === "error" || status === "aborted") {
    return "bg-red-400/90";
  }
  if (span.tier === "fast") return "bg-sky-400/90";
  if (span.tier === "strong") return "bg-purple-400/90";
  if (span.sandbox_exit_code !== null && span.sandbox_exit_code !== undefined) {
    return span.sandbox_exit_code === 0
      ? "bg-emerald-400/90"
      : "bg-amber-400/90";
  }
  return "bg-indigo-400/90";
}

function getExitCodeBadge(code: number): string {
  if (code === 0) {
    return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
  }
  if (code === 5) {
    return "border-sky-500/40 bg-sky-500/15 text-sky-300";
  }
  return "border-red-500/40 bg-red-500/15 text-red-300";
}

interface TimelineGeometry {
  leftPct: number;
  widthPct: number;
}

function computeGeometry(spans: TraceSpan[]): TimelineGeometry[] {
  if (spans.length === 0) return [];

  const parsed = spans.map((span) => {
    const start = Date.parse(span.started_at);
    const dur = Math.max(0, span.latency_ms || 0);
    return { start, dur };
  });

  const allValid = parsed.every((p) => Number.isFinite(p.start));
  const minStart = allValid ? Math.min(...parsed.map((p) => p.start)) : 0;
  const maxEnd = allValid
    ? Math.max(...parsed.map((p) => p.start + Math.max(p.dur, 1)))
    : 0;
  const totalWindow = maxEnd - minStart;

  if (allValid && totalWindow > 0) {
    return parsed.map((p) => {
      const leftPct = Math.min(
        98,
        Math.max(0, ((p.start - minStart) / totalWindow) * 100)
      );
      const rawWidth = (Math.max(p.dur, 1) / totalWindow) * 100;
      const widthPct = Math.min(100 - leftPct, Math.max(2, rawWidth));
      return { leftPct, widthPct };
    });
  }

  const totalDur = Math.max(
    1,
    parsed.reduce((acc, p) => acc + Math.max(p.dur, 1), 0)
  );
  let cursor = 0;
  return parsed.map((p) => {
    const step = Math.max(p.dur, 1);
    const leftPct = (cursor / totalDur) * 100;
    const widthPct = Math.min(100 - leftPct, Math.max(2, (step / totalDur) * 100));
    cursor += step;
    return { leftPct, widthPct };
  });
}

export default function TraceTimeline({
  spans,
  summary,
  title = "Trace Timeline",
}: TraceTimelineProps) {
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const computedInput = spans.reduce((s, sp) => s + (sp.input_tokens || 0), 0);
  const computedOutput = spans.reduce((s, sp) => s + (sp.output_tokens || 0), 0);
  const computedCost = spans.reduce((s, sp) => s + (sp.cost_usd || 0), 0);
  const computedBaseline = spans.reduce(
    (s, sp) => s + (sp.baseline_strong_cost_usd || 0),
    0
  );
  const computedLatency = spans.reduce((s, sp) => s + (sp.latency_ms || 0), 0);

  const totalInput = summary?.total_input_tokens ?? computedInput;
  const totalOutput = summary?.total_output_tokens ?? computedOutput;
  const totalTokens = totalInput + totalOutput;
  const totalCost = summary?.total_cost_usd ?? computedCost;
  const baselineCost = summary?.baseline_strong_cost_usd ?? computedBaseline;
  const totalLatency = summary?.total_latency_ms ?? computedLatency;
  const savingsPct =
    summary?.cost_savings_pct ??
    (baselineCost > 0
      ? Math.max(0, ((baselineCost - totalCost) / baselineCost) * 100)
      : 0);

  const geometry = computeGeometry(spans);

  return (
    <section className="space-y-4 rounded-lg border border-slate-800 bg-slate-900/80 p-5">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-3">
        <div>
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            {title} ({spans.length} span{spans.length === 1 ? "" : "s"})
          </h2>
          {summary?.thread_id && (
            <p className="mt-0.5 font-mono text-[11px] text-slate-500">
              {summary.thread_id}
            </p>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-300">
            Latency:{" "}
            <span className="font-mono font-semibold text-white">
              {formatLatency(totalLatency)}
            </span>
          </span>
          <span className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-300">
            Tokens:{" "}
            <span className="font-mono font-semibold text-white">
              {totalTokens.toLocaleString()}
            </span>
          </span>
          <span className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-300">
            Cost:{" "}
            <span className="font-mono font-semibold text-white">
              {formatUsd(totalCost)}
            </span>
          </span>
          <span className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-400">
            Baseline:{" "}
            <span className="font-mono text-slate-300">
              {formatUsd(baselineCost)}
            </span>
          </span>
          <span
            className={`rounded-full border px-2.5 py-1 font-semibold ${
              savingsPct > 0
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                : "border-slate-700 bg-slate-800 text-slate-400"
            }`}
          >
            Savings {savingsPct.toFixed(1)}%
          </span>
        </div>
      </div>

      {spans.length === 0 ? (
        <p className="text-xs text-slate-400">No spans recorded yet.</p>
      ) : (
        <div className="space-y-2">
          {spans.map((span, idx) => {
            const rowKey = `${span.span_id}-${idx}`;
            const isOpen = expandedId === rowKey;
            const geo = geometry[idx] ?? { leftPct: 0, widthPct: 100 };
            const tokens = (span.input_tokens || 0) + (span.output_tokens || 0);

            return (
              <div
                key={rowKey}
                className="overflow-hidden rounded-md border border-slate-800 bg-slate-950/60"
              >
                <button
                  type="button"
                  onClick={() => setExpandedId(isOpen ? null : rowKey)}
                  aria-expanded={isOpen}
                  className="w-full px-3 py-2.5 text-left transition-colors hover:bg-slate-900/70"
                >
                  <div className="grid grid-cols-1 items-center gap-2 lg:grid-cols-12">
                    <div className="flex flex-wrap items-center gap-2 lg:col-span-5">
                      <span className="inline-block w-3 text-[11px] text-slate-500">
                        {isOpen ? "▾" : "▸"}
                      </span>
                      <span className="font-mono text-xs font-semibold text-indigo-300">
                        {span.node}
                      </span>
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] uppercase text-slate-300">
                        {span.status}
                      </span>
                      {span.tier && (
                        <span
                          className={`rounded-full border px-2 py-0.5 text-[10px] font-medium uppercase ${
                            TIER_BADGE[span.tier] ?? TIER_BADGE.strong
                          }`}
                        >
                          {span.tier}
                        </span>
                      )}
                      {span.model && (
                        <span className="truncate font-mono text-[10px] text-slate-400">
                          {span.model}
                        </span>
                      )}
                      {span.prompt_version && (
                        <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
                          {span.prompt_version}
                        </span>
                      )}
                      {span.sandbox_exit_code !== null &&
                        span.sandbox_exit_code !== undefined && (
                          <span
                            className={`rounded border px-1.5 py-0.5 font-mono text-[10px] font-medium ${getExitCodeBadge(
                              span.sandbox_exit_code
                            )}`}
                          >
                            exit {span.sandbox_exit_code}
                          </span>
                        )}
                    </div>

                    <div className="lg:col-span-4">
                      <div className="relative h-2.5 w-full overflow-hidden rounded-full bg-slate-800">
                        <div
                          className={`absolute top-0 bottom-0 rounded-full ${getBarColor(
                            span
                          )}`}
                          style={{
                            left: `${geo.leftPct}%`,
                            width: `${geo.widthPct}%`,
                          }}
                        />
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center justify-end gap-3 font-mono text-[11px] text-slate-400 lg:col-span-3">
                      <span title={`in: ${span.input_tokens} / out: ${span.output_tokens}`}>
                        {tokens.toLocaleString()} tok
                      </span>
                      <span className="text-slate-300">
                        {formatUsd(span.cost_usd)}
                      </span>
                      <span className="w-14 text-right font-semibold text-white">
                        {formatLatency(span.latency_ms)}
                      </span>
                    </div>
                  </div>
                </button>

                {isOpen && (
                  <div className="grid grid-cols-1 gap-3 border-t border-slate-800 bg-slate-950 p-3 md:grid-cols-2">
                    <div>
                      <h4 className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                        Input Summary
                      </h4>
                      <pre className="max-h-44 overflow-auto whitespace-pre-wrap break-words rounded border border-slate-800 bg-slate-900/70 p-2 font-mono text-[11px] text-slate-300">
                        {span.input_summary || "(empty)"}
                      </pre>
                    </div>
                    <div>
                      <h4 className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                        Output Summary
                      </h4>
                      <pre className="max-h-44 overflow-auto whitespace-pre-wrap break-words rounded border border-slate-800 bg-slate-900/70 p-2 font-mono text-[11px] text-slate-300">
                        {span.output_summary || "(empty)"}
                      </pre>
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
