"use client";

import { useEffect, useState } from "react";
import AstContextCard from "@/components/AstContextCard";
import type {
  ASTContext,
  TriagePlan,
  WorkflowFinding,
} from "@/lib/workflowApi";

interface FindingsSelectorProps {
  triage?: TriagePlan;
  astContext?: ASTContext | null;
  findings: WorkflowFinding[];
  busy?: boolean;
  onContinue: (selectedIds: string[]) => void;
  onAbort: () => void;
}

const SEVERITY_BADGE: Record<WorkflowFinding["severity"], string> = {
  high: "bg-red-500/20 text-red-300 border-red-500/40",
  medium: "bg-amber-500/20 text-amber-300 border-amber-500/40",
  low: "bg-sky-500/20 text-sky-300 border-sky-500/40",
};

const AGENT_BADGE: Record<WorkflowFinding["agent"], string> = {
  correctness: "bg-cyan-500/15 text-cyan-300 border-cyan-500/30",
  security: "bg-purple-500/15 text-purple-300 border-purple-500/30",
};

function defaultSelectedIds(findings: WorkflowFinding[]): Set<string> {
  const highOrMedium = findings
    .filter((f) => f.severity === "high" || f.severity === "medium")
    .map((f) => f.id);
  if (highOrMedium.length > 0) {
    return new Set(highOrMedium);
  }
  return new Set(findings.map((f) => f.id));
}

export default function FindingsSelector({
  triage,
  astContext,
  findings,
  busy = false,
  onContinue,
  onAbort,
}: FindingsSelectorProps) {
  const [selected, setSelected] = useState<Set<string>>(() =>
    defaultSelectedIds(findings)
  );

  useEffect(() => {
    setSelected(defaultSelectedIds(findings));
  }, [findings]);

  function toggleFinding(id: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  }

  function selectAll() {
    setSelected(new Set(findings.map((f) => f.id)));
  }

  function clearAll() {
    setSelected(new Set());
  }

  const selectedCount = selected.size;

  return (
    <section className="space-y-5 rounded-lg border border-amber-500/40 bg-slate-900/90 p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-500/40 bg-amber-500/15 px-2.5 py-0.5 text-[11px] font-semibold uppercase tracking-wide text-amber-300">
            HITL #1 · Human Input Required
          </span>
          <h2 className="mt-2 text-lg font-semibold text-white">
            Select Findings to Fix
          </h2>
          <p className="mt-1 text-xs text-slate-400">
            Choose which findings the Patcher agent should address. High and
            medium severity items are selected by default.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={selectAll}
            disabled={busy || findings.length === 0}
            className="rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs text-slate-200 hover:bg-slate-700 disabled:opacity-50"
          >
            Select All
          </button>
          <button
            type="button"
            onClick={clearAll}
            disabled={busy || selectedCount === 0}
            className="rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs text-slate-200 hover:bg-slate-700 disabled:opacity-50"
          >
            Clear
          </button>
        </div>
      </div>

      {triage && (
        <div className="rounded-md border border-slate-800 bg-slate-950/60 p-4 space-y-3">
          <div>
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Triage Summary
            </h3>
            <p className="mt-1 text-sm text-slate-200">{triage.summary}</p>
          </div>

          {triage.focus_files && triage.focus_files.length > 0 && (
            <div>
              <h4 className="text-[11px] font-medium uppercase tracking-wider text-slate-500">
                Focus Files
              </h4>
              <div className="mt-1.5 flex flex-wrap gap-1.5">
                {triage.focus_files.map((file) => (
                  <span
                    key={file}
                    className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-[11px] text-slate-300"
                  >
                    {file}
                  </span>
                ))}
              </div>
            </div>
          )}

          {triage.risk_areas && triage.risk_areas.length > 0 && (
            <div>
              <h4 className="text-[11px] font-medium uppercase tracking-wider text-slate-500">
                Risk Areas
              </h4>
              <div className="mt-1.5 flex flex-wrap gap-1.5">
                {triage.risk_areas.map((risk) => (
                  <span
                    key={risk}
                    className="rounded-full border border-indigo-500/30 bg-indigo-500/10 px-2.5 py-0.5 text-[11px] text-indigo-300"
                  >
                    {risk}
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {astContext && <AstContextCard astContext={astContext} />}

      <div className="space-y-3">
        {findings.length === 0 ? (
          <p className="text-sm text-slate-400">No findings available.</p>
        ) : (
          findings.map((f) => {
            const isChecked = selected.has(f.id);
            return (
              <label
                key={f.id}
                className={`block cursor-pointer rounded-lg border p-4 transition-colors ${
                  isChecked
                    ? "border-indigo-500/60 bg-indigo-950/25"
                    : "border-slate-800 bg-slate-950/50 hover:border-slate-700"
                }`}
              >
                <div className="flex items-start gap-3">
                  <input
                    type="checkbox"
                    checked={isChecked}
                    disabled={busy}
                    onChange={() => toggleFinding(f.id)}
                    className="mt-1 h-4 w-4 shrink-0 rounded border-slate-600 bg-slate-900 accent-indigo-500"
                  />
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h3 className="text-sm font-medium text-white">
                        {f.title}
                      </h3>
                      <div className="flex items-center gap-1.5">
                        <span
                          className={`rounded-full border px-2 py-0.5 text-[10px] font-medium uppercase ${
                            AGENT_BADGE[f.agent] ?? AGENT_BADGE.correctness
                          }`}
                        >
                          {f.agent}
                        </span>
                        <span
                          className={`rounded border px-2 py-0.5 text-[10px] font-medium uppercase ${
                            SEVERITY_BADGE[f.severity] ?? SEVERITY_BADGE.low
                          }`}
                        >
                          {f.severity}
                        </span>
                      </div>
                    </div>

                    <p className="mt-1 font-mono text-xs text-slate-400">
                      {f.file_path}
                      {f.line !== null ? `:${f.line}` : ""}
                      <span className="ml-2 text-slate-600">({f.id})</span>
                    </p>

                    {f.evidence && (
                      <pre className="mt-2.5 overflow-x-auto rounded border border-slate-800 bg-slate-950 p-2.5 font-mono text-xs text-slate-300">
                        {f.evidence}
                      </pre>
                    )}

                    <p className="mt-2.5 text-sm text-slate-300">
                      {f.explanation}
                    </p>
                    <p className="mt-1.5 text-sm text-emerald-300">
                      Suggestion: {f.suggestion}
                    </p>
                  </div>
                </div>
              </label>
            );
          })
        )}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-800 pt-4">
        <button
          type="button"
          onClick={onAbort}
          disabled={busy}
          className="rounded-lg border border-red-500/40 bg-red-500/10 px-4 py-2 text-sm font-medium text-red-300 hover:bg-red-500/20 disabled:opacity-50"
        >
          Abort
        </button>
        <button
          type="button"
          onClick={() => onContinue(Array.from(selected))}
          disabled={selectedCount === 0 || busy}
          className="rounded-lg bg-indigo-600 px-5 py-2 text-sm font-medium text-white hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {busy
            ? "Submitting..."
            : `Generate Patch for Selected (${selectedCount})`}
        </button>
      </div>
    </section>
  );
}
