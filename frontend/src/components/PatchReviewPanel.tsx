"use client";

import { useRef, useState } from "react";
import type { PatchProposal } from "@/lib/workflowApi";

interface PatchReviewPanelProps {
  patch: PatchProposal;
  revision: number;
  maxRevisions: number;
  previousFeedback?: string | null;
  busy?: boolean;
  onApprove: (feedback?: string) => void;
  onRequestRevision: (feedback: string) => void;
  onAbort: () => void;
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
