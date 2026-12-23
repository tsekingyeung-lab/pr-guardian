"use client";

import { useRef, useState } from "react";
import type {
  PatchProposal,
  SandboxCheckStep,
  SandboxResult,
} from "@/lib/workflowApi";

interface PatchReviewPanelProps {
  patch: PatchProposal;
  revision: number;
  maxRevisions: number;
  previousFeedback?: string | null;
  sandboxResult?: SandboxResult | null;
  busy?: boolean;
  onApprove: (feedback?: string) => void;
  onRequestRevision: (feedback: string) => void;
  onAbort: () => void;
}

const SANDBOX_STATUS_META: Record<
  SandboxResult["status"],
  { label: string; badge: string }
> = {
  passed: {
    label: "Passed",
    badge: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  },
  passed_no_tests: {
    label: "Passed (No Tests)",
    badge: "border-sky-500/40 bg-sky-500/15 text-sky-300",
  },
  failed: {
    label: "Failed",
    badge: "border-red-500/40 bg-red-500/15 text-red-300",
  },
  missing_dependency: {
    label: "Missing Dependency",
    badge: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  },
  sandbox_unavailable: {
    label: "Sandbox Unavailable",
    badge: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  },
};

const STEP_STATUS_META: Record<
  SandboxCheckStep["status"],
  { label: string; chip: string }
> = {
  passed: {
    label: "passed",
    chip: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  },
  passed_no_tests: {
    label: "no tests",
    chip: "border-sky-500/40 bg-sky-500/10 text-sky-300",
  },
  failed: {
    label: "failed",
    chip: "border-red-500/40 bg-red-500/10 text-red-300",
  },
  skipped: {
    label: "skipped",
    chip: "border-slate-700 bg-slate-900 text-slate-400",
  },
};

function formatAttemptLabel(result: SandboxResult): string {
  const attempts = typeof result.attempts === "number" ? result.attempts : 0;
  if (attempts === 0) return "Not run";
  if (attempts === 1) {
    return result.status === "passed" || result.status === "passed_no_tests"
      ? "Verified in 1 attempt"
      : "1 attempt";
  }
  return `Auto-retried ${attempts - 1}x (${attempts} attempts)`;
}

export function SandboxStatusBadge({ result }: { result: SandboxResult }) {
  const meta =
    SANDBOX_STATUS_META[result.status] ??
    SANDBOX_STATUS_META.sandbox_unavailable;
  const label =
    result.status === "missing_dependency" && result.missing_module
      ? `${meta.label}: ${result.missing_module}`
      : meta.label;
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold ${meta.badge}`}
    >
      Sandbox: {label}
    </span>
  );
}

export function SandboxVerificationReport({
  sandboxResult,
}: {
  sandboxResult: SandboxResult;
}) {
  const meta =
    SANDBOX_STATUS_META[sandboxResult.status] ??
    SANDBOX_STATUS_META.sandbox_unavailable;
  const steps = Array.isArray(sandboxResult.steps) ? sandboxResult.steps : [];

  return (
    <div className="space-y-3 rounded-md border border-slate-800 bg-slate-950/60 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
          Sandbox Verification Report
        </h3>
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded-full border border-slate-700 bg-slate-900 px-2.5 py-0.5 text-[11px] font-medium text-slate-300">
            {formatAttemptLabel(sandboxResult)}
          </span>
          <span
            className={`rounded-full border px-2.5 py-0.5 text-xs font-semibold ${meta.badge}`}
          >
            {sandboxResult.status === "missing_dependency" &&
            sandboxResult.missing_module
              ? `${meta.label} (${sandboxResult.missing_module})`
              : meta.label}
          </span>
        </div>
      </div>

      {sandboxResult.status === "sandbox_unavailable" && (
        <div className="rounded-md border border-amber-500/50 bg-amber-500/15 px-3 py-2 text-xs font-medium text-amber-200">
          ⚠️ Docker 沙盒未啟用，此 Patch 未經測試驗證
        </div>
      )}

      {sandboxResult.status === "missing_dependency" && (
        <div className="rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
          Missing Python module:{" "}
          <span className="font-mono font-semibold text-amber-100">
            {sandboxResult.missing_module || "unknown"}
          </span>
        </div>
      )}

      {sandboxResult.message && (
        <p className="text-xs text-slate-300">{sandboxResult.message}</p>
      )}

      {steps.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {steps.map((step, idx) => {
            const stepMeta =
              STEP_STATUS_META[step.status] ?? STEP_STATUS_META.skipped;
            return (
              <span
                key={`${step.name}-${idx}`}
                className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1 font-mono text-[11px] ${stepMeta.chip}`}
              >
                <span className="font-semibold">{step.name}</span>
                <span className="opacity-80">{stepMeta.label}</span>
                {step.exit_code !== null && step.exit_code !== undefined && (
                  <span className="opacity-70">(exit {step.exit_code})</span>
                )}
              </span>
            );
          })}
        </div>
      )}

      {sandboxResult.logs && (
        <details className="rounded border border-slate-800 bg-slate-950">
          <summary className="cursor-pointer px-3 py-2 text-xs font-medium text-slate-300 hover:text-white">
            View Sandbox Terminal Logs
          </summary>
          <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words border-t border-slate-800 p-3 font-mono text-[11px] leading-5 text-slate-300">
            {sandboxResult.logs}
          </pre>
        </details>
      )}
    </div>
  );
}

function getDiffLineClass(line: string): string {
  if (line.startsWith("@@")) {
    return "bg-indigo-500/15 text-indigo-300";
  }
  if (
    line.startsWith("+++") ||
    line.startsWith("---") ||
    line.startsWith("diff ") ||
    line.startsWith("index ")
  ) {
    return "bg-slate-800/60 font-semibold text-slate-300";
  }
  if (line.startsWith("+")) {
    return "bg-emerald-500/15 text-emerald-300";
  }
  if (line.startsWith("-")) {
    return "bg-red-500/15 text-red-300";
  }
  return "text-slate-300";
}

export function UnifiedDiffView({ diff }: { diff: string }) {
  const lines = diff.replace(/\r\n/g, "\n").split("\n");

  return (
    <div className="overflow-x-auto rounded-md border border-slate-800 bg-slate-950">
      <pre className="py-2 font-mono text-xs leading-5">
        {lines.map((line, idx) => (
          <div
            key={idx}
            className={`min-w-fit whitespace-pre px-3 ${getDiffLineClass(line)}`}
          >
            {line || " "}
          </div>
        ))}
      </pre>
    </div>
  );
}

export default function PatchReviewPanel({
  patch,
  revision,
  maxRevisions,
  previousFeedback,
  sandboxResult,
  busy = false,
  onApprove,
  onRequestRevision,
  onAbort,
}: PatchReviewPanelProps) {
  const [feedback, setFeedback] = useState("");
  const [validationError, setValidationError] = useState("");
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  const isFinalRevision = revision >= maxRevisions;

  function handleApprove() {
    setValidationError("");
    const trimmed = feedback.trim();
    onApprove(trimmed ? trimmed : undefined);
  }

  function handleRevision() {
    const trimmed = feedback.trim();
    if (!trimmed) {
      setValidationError(
        "Please provide feedback explaining what should be changed in the revision."
      );
      textareaRef.current?.focus();
      return;
    }
    setValidationError("");
    onRequestRevision(trimmed);
  }

  return (
    <section className="space-y-5 rounded-lg border border-amber-500/40 bg-slate-900/90 p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-500/40 bg-amber-500/15 px-2.5 py-0.5 text-[11px] font-semibold uppercase tracking-wide text-amber-300">
            HITL #2 · Patch Approval Required
          </span>
          <h2 className="mt-2 text-lg font-semibold text-white">
            Review Proposed Patch
          </h2>
        </div>
        <span className="rounded-full border border-indigo-500/40 bg-indigo-500/15 px-3 py-1 text-xs font-semibold text-indigo-200">
          Revision {revision} / {maxRevisions}
        </span>
      </div>

      {previousFeedback && (
        <div className="rounded-md border border-slate-700 bg-slate-950/60 p-3 text-xs text-slate-300">
          <span className="font-semibold text-slate-200">
            Previous feedback applied:{" "}
          </span>
          {previousFeedback}
        </div>
      )}

      <div className="space-y-2 rounded-md border border-slate-800 bg-slate-950/60 p-4">
        <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
          Patch Explanation
        </h3>
        <p className="text-sm text-slate-200">{patch.explanation}</p>

        {patch.addressed_finding_ids &&
          patch.addressed_finding_ids.length > 0 && (
            <div className="pt-2">
              <h4 className="text-[11px] font-medium uppercase tracking-wider text-slate-500">
                Addressed Findings
              </h4>
              <div className="mt-1.5 flex flex-wrap gap-1.5">
                {patch.addressed_finding_ids.map((id) => (
                  <span
                    key={id}
                    className="rounded border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 font-mono text-[11px] text-emerald-300"
                  >
                    {id}
                  </span>
                ))}
              </div>
            </div>
          )}
      </div>

      {sandboxResult && (
        <SandboxVerificationReport sandboxResult={sandboxResult} />
      )}

      <div>
        <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
          Unified Diff
        </h3>
        <UnifiedDiffView diff={patch.unified_diff || ""} />
      </div>

      <div className="space-y-2">
        <label
          htmlFor="patch-feedback"
          className="block text-xs font-medium text-slate-300"
        >
          Feedback{" "}
          <span className="text-slate-500">
            (optional to approve, required to request a revision)
          </span>
        </label>
        <textarea
          ref={textareaRef}
          id="patch-feedback"
          rows={3}
          value={feedback}
          disabled={busy}
          onChange={(e) => {
            setFeedback(e.target.value);
            if (validationError) setValidationError("");
          }}
          placeholder="Describe edge cases, style preferences, or adjustments for the next revision..."
          className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none disabled:opacity-50"
        />
        {validationError && (
          <p className="text-xs text-red-300">{validationError}</p>
        )}
        {isFinalRevision && (
          <p className="text-xs text-amber-300/90">
            This is the final allowed revision ({revision}/{maxRevisions}).
            Requesting another revision will stop the workflow with max
            revisions reached.
          </p>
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
        <div className="flex flex-wrap items-center gap-2.5">
          <button
            type="button"
            onClick={handleRevision}
            disabled={busy}
            className="rounded-lg border border-amber-500/50 bg-amber-500/15 px-4 py-2 text-sm font-medium text-amber-200 hover:bg-amber-500/25 disabled:opacity-50"
          >
            Request Revision
          </button>
          <button
            type="button"
            onClick={handleApprove}
            disabled={busy}
            className="rounded-lg bg-emerald-600 px-5 py-2 text-sm font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
          >
            {busy ? "Submitting..." : "Approve Patch"}
          </button>
        </div>
      </div>
    </section>
  );
}
