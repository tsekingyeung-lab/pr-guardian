"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import AstContextCard from "@/components/AstContextCard";
import EvalDashboardTab from "@/components/EvalDashboardTab";
import FindingsSelector from "@/components/FindingsSelector";
import PatchReviewPanel, {
  SandboxStatusBadge,
  SandboxVerificationReport,
  UnifiedDiffView,
} from "@/components/PatchReviewPanel";
import TraceHistoryTab from "@/components/TraceHistoryTab";
import TraceTimeline from "@/components/TraceTimeline";
import WorkflowStepper, { type StageId } from "@/components/WorkflowStepper";
import {
  fetchReplayCases,
  resumeReplayStream,
  resumeWorkflowStream,
  startReplayStream,
  startWorkflowStream,
  type ApprovePatchPayload,
  type ASTContext,
  type PatchProposal,
  type ReplayCase,
  type ResumePayload,
  type SandboxResult,
  type SelectFindingsPayload,
  type TraceSpan,
  type TriagePlan,
  type WorkflowCompleteData,
  type WorkflowFinding,
  type WorkflowSSEEvent,
} from "@/lib/workflowApi";

type AppTab = "workflow" | "traces" | "evals";
type WorkflowMode = "replay" | "live";

const SAMPLE_PR_URL = "https://github.com/psf/requests/pull/6667";

interface ActivityEntry {
  id: number;
  node: string;
  status: string;
  summary?: string;
}

interface InterruptState {
  threadId: string;
  breakpoint: "select_findings" | "approve_patch";
  selectPayload?: SelectFindingsPayload;
  approvePayload?: ApprovePatchPayload;
}

function mapNodeToStage(node: string): StageId | null {
  const n = node.toLowerCase();
  if (
    n.includes("triage") ||
    n.includes("fetch") ||
    n.includes("extract_context") ||
    n.includes("context")
  ) {
    return "triage";
  }
  if (
    n.includes("correctness") ||
    n.includes("security") ||
    n.includes("review") ||
    n.includes("dedup") ||
    n.includes("merge")
  ) {
    return "review";
  }
  if (n.includes("select")) return "hitl_select";
  if (n.includes("approve")) return "hitl_approve";
  if (n.includes("sandbox") || n.includes("verify")) return "sandbox_verify";
  if (n.includes("patch")) return "patcher";
  if (n.includes("complete") || n.includes("final")) return "complete";
  return null;
}

const COMPLETED_NODE_STATUSES = new Set([
  "completed",
  "complete",
  "done",
  "finished",
  "context_extracted",
  "triaged",
  "reviewed",
  "findings_selected",
  "patch_generated",
  "sandbox_verified",
  "approved",
  "completed_no_findings",
  "completed_no_fixes",
]);

const FAILED_NODE_STATUSES = new Set([
  "failed",
  "error",
  "aborted",
  "max_revisions_reached",
]);

const COMPLETE_STATUS_META: Record<
  string,
  { label: string; badge: string; description: string }
> = {
  approved: {
    label: "Patch Approved",
    badge: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
    description: "The proposed patch was reviewed and approved.",
  },
  aborted: {
    label: "Workflow Aborted",
    badge: "border-red-500/40 bg-red-500/15 text-red-300",
    description: "The workflow was aborted before completion.",
  },
  completed_no_findings: {
    label: "No Findings",
    badge: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
    description:
      "Multi-agent review completed with no issues detected in this pull request.",
  },
  completed_no_fixes: {
    label: "No Fixes Selected",
    badge: "border-slate-600 bg-slate-800 text-slate-300",
    description: "Workflow finished without generating a patch.",
  },
  max_revisions_reached: {
    label: "Max Revisions Reached",
    badge: "border-amber-500/40 bg-amber-500/15 text-amber-300",
    description:
      "The patch reached the maximum number of revisions without approval.",
  },
};

function parseSelectPayload(
  raw: Record<string, unknown>
): SelectFindingsPayload {
  const findings = (
    Array.isArray(raw.findings)
      ? raw.findings
      : Array.isArray(raw.deduped_findings)
      ? raw.deduped_findings
      : []
  ) as WorkflowFinding[];
  const triage = raw.triage as TriagePlan | undefined;
  const astContext =
    (raw.ast_context as ASTContext | null | undefined) ?? null;
  const message =
    typeof raw.message === "string" ? raw.message : undefined;
  return { triage, findings, ast_context: astContext, message };
}

function parseApprovePayload(
  raw: Record<string, unknown>
): ApprovePatchPayload {
  const patch = (raw.patch ?? {
    unified_diff: "",
    explanation: "",
    addressed_finding_ids: [],
    revision: 1,
  }) as PatchProposal;
  const revision =
    typeof raw.revision === "number" ? raw.revision : patch.revision ?? 1;
  const maxRevisions =
    typeof raw.max_revisions === "number" ? raw.max_revisions : 3;
  const previousFeedback =
    typeof raw.previous_feedback === "string" ? raw.previous_feedback : null;
  const sandboxResult =
    (raw.sandbox_result as SandboxResult | null | undefined) ?? null;
  const message =
    typeof raw.message === "string" ? raw.message : undefined;
  return {
    patch,
    revision,
    max_revisions: maxRevisions,
    previous_feedback: previousFeedback,
    sandbox_result: sandboxResult,
    message,
  };
}

export default function HomePage() {
  const [activeTab, setActiveTab] = useState<AppTab>("workflow");
  const [workflowMode, setWorkflowMode] = useState<WorkflowMode>("replay");

  const [replayCases, setReplayCases] = useState<ReplayCase[]>([]);
  const [replayLoading, setReplayLoading] = useState(false);
  const [replayError, setReplayError] = useState("");
  const [activeReplayId, setActiveReplayId] = useState<string | null>(null);

  const [prUrl, setPrUrl] = useState("");
  const [threadId, setThreadId] = useState<string | null>(null);
  const [status, setStatus] = useState<string>("");
  const [truncated, setTruncated] = useState(false);
  const [error, setError] = useState<string>("");
  const [loading, setLoading] = useState(false);

  const [activityLog, setActivityLog] = useState<ActivityEntry[]>([]);
  const [traceSpans, setTraceSpans] = useState<TraceSpan[]>([]);
  const [interrupt, setInterrupt] = useState<InterruptState | null>(null);
  const [completeData, setCompleteData] =
    useState<WorkflowCompleteData | null>(null);

  const [completedStages, setCompletedStages] = useState<StageId[]>([]);
  const [activeStage, setActiveStage] = useState<StageId | null>(null);
  const [pausedStage, setPausedStage] = useState<StageId | null>(null);
  const [failedStage, setFailedStage] = useState<StageId | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const logCounterRef = useRef(0);
  const lastStageRef = useRef<StageId | null>(null);
  const runModeRef = useRef<WorkflowMode>("replay");

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setReplayLoading(true);
    setReplayError("");
    fetchReplayCases(controller.signal)
      .then((cases) => setReplayCases(cases))
      .catch((err) => {
        if (controller.signal.aborted) return;
        setReplayError(
          err instanceof Error ? err.message : "Failed to load replay cases"
        );
      })
      .finally(() => {
        if (!controller.signal.aborted) setReplayLoading(false);
      });
    return () => controller.abort();
  }, []);

  function reloadReplayCases() {
    setReplayLoading(true);
    setReplayError("");
    fetchReplayCases()
      .then((cases) => setReplayCases(cases))
      .catch((err) => {
        setReplayError(
          err instanceof Error ? err.message : "Failed to load replay cases"
        );
      })
      .finally(() => setReplayLoading(false));
  }

  function markCompleted(stages: StageId[]) {
    setCompletedStages((prev) => {
      const next = new Set(prev);
      for (const s of stages) next.add(s);
      return Array.from(next);
    });
  }

  function resetRunState() {
    setThreadId(null);
    setStatus("Connecting...");
    setTruncated(false);
    setError("");
    setActivityLog([]);
    setTraceSpans([]);
    setInterrupt(null);
    setCompleteData(null);
    setCompletedStages([]);
    setActiveStage("triage");
    setPausedStage(null);
    setFailedStage(null);
    lastStageRef.current = "triage";
  }

  async function consumeStream(
    streamFactory: (signal: AbortSignal) => AsyncGenerator<WorkflowSSEEvent>,
    onFailure?: () => void
  ) {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setLoading(true);
    setError("");
    let terminalReceived = false;

    try {
      for await (const ev of streamFactory(controller.signal)) {
        if (ev.event === "thread") {
          setThreadId(ev.data.thread_id);
        } else if (ev.event === "status") {
          setStatus(ev.data.message);
          if (ev.data.truncated) setTruncated(true);
        } else if (ev.event === "node") {
          logCounterRef.current += 1;
          const entry: ActivityEntry = {
            id: logCounterRef.current,
            node: ev.data.node,
            status: ev.data.status,
            summary: ev.data.summary,
          };
          setActivityLog((prev) => [...prev, entry]);

          const stage = mapNodeToStage(ev.data.node);
          if (stage) {
            lastStageRef.current = stage;
            const st = ev.data.status.toLowerCase();
            if (COMPLETED_NODE_STATUSES.has(st)) {
              markCompleted([stage]);
              setActiveStage((curr) => (curr === stage ? null : curr));
              if (st === "patch_generated") {
                setActiveStage("sandbox_verify");
              }
            } else if (st === "revision_requested") {
              setCompletedStages((prev) =>
                prev.filter(
                  (s) => s !== "hitl_approve" && s !== "sandbox_verify"
                )
              );
              setActiveStage("patcher");
              setPausedStage(null);
            } else if (FAILED_NODE_STATUSES.has(st)) {
              setFailedStage(stage);
              setActiveStage(null);
            } else {
              setActiveStage(stage);
              setPausedStage(null);
            }
          }
        } else if (ev.event === "trace_span") {
          setTraceSpans((prev) => {
            const idx = prev.findIndex(
              (s) => s.span_id === ev.data.span_id
            );
            if (idx >= 0) {
              const next = prev.slice();
              next[idx] = ev.data;
              return next;
            }
            return [...prev, ev.data];
          });
        } else if (ev.event === "interrupt") {
          terminalReceived = true;
          setThreadId(ev.data.thread_id);
          const rawPayload = (ev.data.payload ?? {}) as Record<string, unknown>;

          if (ev.data.breakpoint === "select_findings") {
            markCompleted(["triage", "review"]);
            lastStageRef.current = "hitl_select";
            setActiveStage(null);
            setPausedStage("hitl_select");
            setStatus("Waiting for finding selection (HITL #1)");
            setInterrupt({
              threadId: ev.data.thread_id,
              breakpoint: "select_findings",
              selectPayload: parseSelectPayload(rawPayload),
            });
          } else if (ev.data.breakpoint === "approve_patch") {
            markCompleted([
              "triage",
              "review",
              "hitl_select",
              "patcher",
              "sandbox_verify",
            ]);
            lastStageRef.current = "hitl_approve";
            setActiveStage(null);
            setPausedStage("hitl_approve");
            setStatus("Waiting for patch approval (HITL #2)");
            setInterrupt({
              threadId: ev.data.thread_id,
              breakpoint: "approve_patch",
              approvePayload: parseApprovePayload(rawPayload),
            });
          }
        } else if (ev.event === "complete") {
          terminalReceived = true;
          setThreadId(ev.data.thread_id);
          setInterrupt(null);
          setActiveStage(null);
          setPausedStage(null);
          setCompleteData(ev.data);

          const st = ev.data.status;
          if (st === "approved") {
            markCompleted([
              "triage",
              "review",
              "hitl_select",
              "patcher",
              "sandbox_verify",
              "hitl_approve",
              "complete",
            ]);
            setStatus("Completed — patch approved");
          } else if (st === "completed_no_findings") {
            markCompleted(["triage", "review", "complete"]);
            setStatus("Completed — no findings");
          } else if (st === "completed_no_fixes") {
            markCompleted(["triage", "review", "hitl_select", "complete"]);
            setStatus("Completed — no fixes selected");
          } else if (st === "aborted") {
            setFailedStage((prev) => prev ?? lastStageRef.current ?? "complete");
            setStatus("Aborted");
          } else if (st === "max_revisions_reached") {
            markCompleted([
              "triage",
              "review",
              "hitl_select",
              "patcher",
              "sandbox_verify",
              "hitl_approve",
            ]);
            setFailedStage("complete");
            setStatus("Stopped — max revisions reached");
          } else {
            markCompleted(["complete"]);
            setStatus(`Completed (${st})`);
          }
        } else if (ev.event === "error") {
          terminalReceived = true;
          setError(ev.data.message);
          setStatus("Failed");
          if (onFailure) {
            onFailure();
          } else {
            setFailedStage((prev) => prev ?? lastStageRef.current ?? "triage");
            setActiveStage(null);
            setPausedStage(null);
          }
        }
      }

      if (!terminalReceived && !controller.signal.aborted) {
        setError("Stream ended unexpectedly before reaching a checkpoint.");
        setStatus("Failed");
        if (onFailure) {
          onFailure();
        } else {
          setFailedStage((prev) => prev ?? lastStageRef.current ?? "triage");
          setActiveStage(null);
        }
      }
    } catch (err) {
      if (controller.signal.aborted) return;
      setError(err instanceof Error ? err.message : "Request failed");
      setStatus("Failed");
      if (onFailure) {
        onFailure();
      } else {
        setFailedStage((prev) => prev ?? lastStageRef.current ?? "triage");
        setActiveStage(null);
        setPausedStage(null);
      }
    } finally {
      setLoading(false);
    }
  }

  async function handleStart(e: FormEvent) {
    e.preventDefault();
    if (loading) return;
    runModeRef.current = "live";
    setActiveReplayId(null);
    resetRunState();
    await consumeStream((signal) => startWorkflowStream(prUrl, signal));
  }

  async function handleStartReplay(caseId: string) {
    if (loading) return;
    runModeRef.current = "replay";
    setActiveReplayId(caseId);
    resetRunState();
    await consumeStream((signal) => startReplayStream(caseId, signal));
  }

  async function handleResume(payload: ResumePayload) {
    if (loading || !threadId) return;
    const prevInterrupt = interrupt;
    const prevPausedStage = pausedStage;
    const prevCompletedStages = completedStages;
    const prevLastStage = lastStageRef.current;

    const restoreOnFailure = () => {
      setInterrupt(prevInterrupt);
      setPausedStage(prevPausedStage);
      setCompletedStages(prevCompletedStages);
      setActiveStage(null);
      lastStageRef.current = prevLastStage;
    };

    if (payload.breakpoint === "select_findings") {
      lastStageRef.current = "hitl_select";
      if (payload.action === "continue") {
        markCompleted(["hitl_select"]);
        setActiveStage("patcher");
      }
    } else if (payload.breakpoint === "approve_patch") {
      lastStageRef.current = "hitl_approve";
      if (payload.decision === "approve") {
        markCompleted(["hitl_approve"]);
        setActiveStage("complete");
      } else if (payload.decision === "reject") {
        setCompletedStages((prev) =>
          prev.filter((s) => s !== "hitl_approve" && s !== "sandbox_verify")
        );
        setActiveStage("patcher");
      }
    }
    setPausedStage(null);
    setInterrupt(null);
    setStatus("Resuming workflow...");
    const streamFn =
      runModeRef.current === "replay"
        ? resumeReplayStream
        : resumeWorkflowStream;
    await consumeStream(
      (signal) => streamFn(threadId, payload, signal),
      restoreOnFailure
    );
  }

  const finalPatch =
    (completeData?.state?.patch as PatchProposal | null | undefined) ?? null;
  const finalSandboxResult =
    (completeData?.state?.sandbox_result as SandboxResult | null | undefined) ??
    null;
  const finalAstContext =
    (completeData?.state?.ast_context as ASTContext | null | undefined) ?? null;
  const completeMeta = completeData
    ? COMPLETE_STATUS_META[completeData.status] ?? {
        label: completeData.status,
        badge: "border-slate-600 bg-slate-800 text-slate-200",
        description: "Workflow reached a terminal state.",
      }
    : null;

  const isRateLimited =
    error.toLowerCase().includes("429") ||
    error.toLowerCase().includes("rate limit");

  return (
    <main className="mx-auto max-w-6xl space-y-6 px-6 py-10">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold tracking-tight text-white">
            PR Guardian
          </h1>
          <p className="mt-1.5 text-sm text-slate-400">
            Phase 4 — Observability, Smart Model Routing, Interactive Replay
            &amp; Benchmark Evals
          </p>
        </div>
        {threadId && (
          <div className="rounded-md border border-slate-800 bg-slate-900 px-3 py-1.5 font-mono text-xs text-slate-400">
            Thread:{" "}
            <span className="text-slate-200" title={threadId}>
              {threadId}
            </span>
            <span className="ml-2 rounded bg-slate-800 px-1.5 py-0.5 text-[10px] uppercase text-sky-300">
              {runModeRef.current}
            </span>
          </div>
        )}
      </header>

      <nav
        aria-label="Primary sections"
        className="flex flex-wrap items-center gap-1 rounded-lg border border-slate-800 bg-slate-900/70 p-1"
      >
        {(
          [
            { id: "workflow", label: "Workflow" },
            { id: "traces", label: "Trace History" },
            { id: "evals", label: "Eval Benchmark" },
          ] as const
        ).map((tab) => (
          <button
            key={tab.id}
            type="button"
            onClick={() => setActiveTab(tab.id)}
            className={`rounded-md px-4 py-2 text-sm font-medium transition-colors ${
              activeTab === tab.id
                ? "bg-indigo-600 text-white"
                : "text-slate-400 hover:bg-slate-800/70 hover:text-slate-200"
            }`}
          >
            {tab.label}
          </button>
        ))}
      </nav>

      <div className={activeTab === "workflow" ? "space-y-6" : "hidden"}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-1 text-xs">
            <button
              type="button"
              onClick={() => setWorkflowMode("replay")}
              className={`rounded-md px-3.5 py-1.5 font-medium transition-colors ${
                workflowMode === "replay"
                  ? "bg-sky-600 text-white"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              Interactive Replay (Zero-Cost Demo)
            </button>
            <button
              type="button"
              onClick={() => setWorkflowMode("live")}
              className={`rounded-md px-3.5 py-1.5 font-medium transition-colors ${
                workflowMode === "live"
                  ? "bg-indigo-600 text-white"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              Live GitHub PR
            </button>
          </div>
          {workflowMode === "replay" && (
            <button
              type="button"
              onClick={reloadReplayCases}
              disabled={replayLoading}
              className="rounded-md border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-700 disabled:opacity-50"
            >
              {replayLoading ? "Loading..." : "Reload Scenarios"}
            </button>
          )}
        </div>

        {workflowMode === "replay" ? (
          <section className="space-y-3 rounded-lg border border-slate-800 bg-slate-900/70 p-4">
            <div>
              <h2 className="text-xs font-semibold uppercase tracking-wider text-sky-300">
                Zero-Cost Interactive Replay Scenarios
              </h2>
              <p className="mt-0.5 text-xs text-slate-400">
                Click any scenario to step through the real LangGraph workflow,
                HITL breakpoints, sandbox report, and live trace spans — no API
                key required.
              </p>
            </div>

            {replayError && (
              <div className="rounded-md border border-red-500/40 bg-red-500/10 p-3 text-xs text-red-300">
                {replayError}
              </div>
            )}

            {replayLoading && replayCases.length === 0 ? (
              <p className="py-4 text-center text-xs text-slate-400">
                Loading replay scenarios...
              </p>
            ) : replayCases.length === 0 && !replayError ? (
              <p className="py-4 text-center text-xs text-slate-400">
                No replay scenarios available.
              </p>
            ) : (
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2 lg:grid-cols-3">
                {replayCases.map((rc, idx) => {
                  const isActive =
                    activeReplayId === rc.id && runModeRef.current === "replay";
                  return (
                    <button
                      key={`${rc.id}-${idx}`}
                      type="button"
                      disabled={loading}
                      onClick={() => handleStartReplay(rc.id)}
                      className={`flex flex-col items-start gap-2 rounded-lg border p-4 text-left transition-colors disabled:opacity-50 ${
                        isActive
                          ? "border-sky-500/60 bg-sky-950/25"
                          : "border-slate-800 bg-slate-950/70 hover:border-sky-500/50 hover:bg-slate-900"
                      }`}
                    >
                      <div className="flex w-full flex-wrap items-center justify-between gap-2">
                        <span className="rounded border border-sky-500/30 bg-sky-500/10 px-2 py-0.5 text-[10px] font-medium uppercase text-sky-300">
                          {rc.category}
                        </span>
                        <span className="font-mono text-[10px] text-slate-500">
                          {rc.repo}
                        </span>
                      </div>
                      <h3 className="text-sm font-semibold text-white">
                        {rc.title}
                      </h3>
                      <p className="text-xs leading-relaxed text-slate-400">
                        {rc.description}
                      </p>
                      <div className="mt-auto flex w-full items-center justify-between gap-2 pt-2 text-[11px]">
                        <span className="truncate text-emerald-300/90">
                          Expected: {rc.expected_outcome}
                        </span>
                        <span className="shrink-0 font-semibold text-sky-300">
                          {loading && isActive ? "Running..." : "Run →"}
                        </span>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </section>
        ) : (
          <form onSubmit={handleStart} className="flex flex-col gap-3 sm:flex-row">
            <input
              type="url"
              required
              value={prUrl}
              onChange={(e) => setPrUrl(e.target.value)}
              placeholder="https://github.com/owner/repo/pull/123"
              className="flex-1 rounded-lg border border-slate-700 bg-slate-900 px-4 py-2.5 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
            />
            <div className="flex gap-2">
              <button
                type="button"
                disabled={loading}
                onClick={() => setPrUrl(SAMPLE_PR_URL)}
                className="rounded-lg border border-slate-700 bg-slate-800 px-4 py-2.5 text-sm font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-50"
              >
                Try Sample PR
              </button>
              <button
                type="submit"
                disabled={loading}
                className="rounded-lg bg-indigo-600 px-5 py-2.5 text-sm font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
              >
                {loading ? "Running..." : "Start Workflow"}
              </button>
            </div>
          </form>
        )}

        <WorkflowStepper
          completedStages={completedStages}
          activeStage={activeStage}
          pausedStage={pausedStage}
          failedStage={failedStage}
        />

        {status && (
          <div className="flex items-center gap-2 text-xs text-slate-400">
            <span
              className={`h-2 w-2 rounded-full ${
                loading
                  ? "animate-pulse bg-indigo-400"
                  : pausedStage
                  ? "bg-amber-400"
                  : error
                  ? "bg-red-400"
                  : completeData
                  ? "bg-emerald-400"
                  : "bg-slate-600"
              }`}
            />
            <span>
              Status: <span className="text-slate-200">{status}</span>
            </span>
          </div>
        )}

        {truncated && (
          <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-300">
            Warning: PR diff exceeded the size limit and was truncated before
            review.
          </div>
        )}

        {error && (
          <div
            className={`rounded-lg border p-4 text-sm ${
              isRateLimited
                ? "border-amber-500/50 bg-amber-500/15 text-amber-200"
                : "border-red-500/40 bg-red-500/10 text-red-300"
            }`}
          >
            {isRateLimited && (
              <div className="mb-1 text-xs font-semibold uppercase tracking-wide text-amber-300">
                Rate Limit Reached
              </div>
            )}
            {error}
          </div>
        )}

      {interrupt?.breakpoint === "select_findings" &&
        interrupt.selectPayload && (
          <FindingsSelector
            triage={interrupt.selectPayload.triage}
            astContext={interrupt.selectPayload.ast_context}
            findings={interrupt.selectPayload.findings}
            busy={loading}
            onContinue={(selectedIds) =>
              handleResume({
                breakpoint: "select_findings",
                selected_finding_ids: selectedIds,
                action: "continue",
              })
            }
            onAbort={() =>
              handleResume({
                breakpoint: "select_findings",
                selected_finding_ids: [],
                action: "abort",
              })
            }
          />
        )}

      {interrupt?.breakpoint === "approve_patch" &&
        interrupt.approvePayload && (
          <PatchReviewPanel
            patch={interrupt.approvePayload.patch}
            revision={interrupt.approvePayload.revision}
            maxRevisions={interrupt.approvePayload.max_revisions}
            previousFeedback={interrupt.approvePayload.previous_feedback}
            sandboxResult={interrupt.approvePayload.sandbox_result}
            busy={loading}
            onApprove={(feedback) =>
              handleResume({
                breakpoint: "approve_patch",
                decision: "approve",
                feedback,
              })
            }
            onRequestRevision={(feedback) =>
              handleResume({
                breakpoint: "approve_patch",
                decision: "reject",
                feedback,
              })
            }
            onAbort={() =>
              handleResume({
                breakpoint: "approve_patch",
                decision: "abort",
              })
            }
          />
        )}

      {completeData && completeMeta && (
        <section className="space-y-4 rounded-lg border border-slate-800 bg-slate-900 p-6">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className="text-lg font-semibold text-white">
              Workflow Summary
            </h2>
            <div className="flex flex-wrap items-center gap-2">
              {finalSandboxResult && (
                <SandboxStatusBadge result={finalSandboxResult} />
              )}
              <span
                className={`rounded-full border px-3 py-1 text-xs font-semibold ${completeMeta.badge}`}
              >
                {completeMeta.label}
              </span>
            </div>
          </div>
          <p className="text-sm text-slate-300">{completeMeta.description}</p>

          {finalSandboxResult && (
            <SandboxVerificationReport sandboxResult={finalSandboxResult} />
          )}

          {finalAstContext && <AstContextCard astContext={finalAstContext} />}

          {completeData.status === "approved" && finalPatch && (
            <div className="space-y-3 border-t border-slate-800 pt-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                  Final Approved Patch
                </h3>
                <span className="rounded border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[11px] font-medium text-emerald-300">
                  Revision {finalPatch.revision}
                </span>
              </div>
              <p className="text-sm text-slate-200">{finalPatch.explanation}</p>
              {finalPatch.addressed_finding_ids?.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {finalPatch.addressed_finding_ids.map((id) => (
                    <span
                      key={id}
                      className="rounded border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 font-mono text-[11px] text-emerald-300"
                    >
                      {id}
                    </span>
                  ))}
                </div>
              )}
              <UnifiedDiffView diff={finalPatch.unified_diff || ""} />
            </div>
          )}

          {completeData.status === "max_revisions_reached" && finalPatch && (
            <div className="space-y-3 border-t border-slate-800 pt-4">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                Last Proposed Patch (Revision {finalPatch.revision})
              </h3>
              <UnifiedDiffView diff={finalPatch.unified_diff || ""} />
            </div>
          )}
        </section>
      )}

      {traceSpans.length > 0 && (
        <TraceTimeline
          spans={traceSpans}
          title={
            runModeRef.current === "replay"
              ? "Live Replay Trace"
              : "Live Execution Trace"
          }
        />
      )}

      {activityLog.length > 0 && (
        <section className="rounded-lg border border-slate-800 bg-slate-900/70 p-4">
          <h2 className="mb-3 text-xs font-semibold uppercase tracking-wider text-slate-400">
            Activity Log ({activityLog.length})
          </h2>
          <ul className="max-h-60 space-y-1.5 overflow-y-auto pr-1 text-xs">
            {activityLog.map((entry) => (
              <li
                key={entry.id}
                className="flex flex-wrap items-baseline gap-2 rounded border border-slate-800/80 bg-slate-950/60 px-3 py-1.5"
              >
                <span className="font-mono font-medium text-indigo-300">
                  {entry.node}
                </span>
                <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] uppercase text-slate-300">
                  {entry.status}
                </span>
                {entry.summary && (
                  <span className="text-slate-400">{entry.summary}</span>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
      </div>

      {activeTab === "traces" && <TraceHistoryTab />}
      {activeTab === "evals" && <EvalDashboardTab />}
    </main>
  );
}
