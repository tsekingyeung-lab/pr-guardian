"use client";

export type StageId =
  | "triage"
  | "review"
  | "hitl_select"
  | "patcher"
  | "sandbox_verify"
  | "hitl_approve"
  | "complete";

interface StageDef {
  id: StageId;
  label: string;
}

const STAGES: StageDef[] = [
  { id: "triage", label: "Triage" },
  { id: "review", label: "Parallel Review" },
  { id: "hitl_select", label: "HITL #1: Select" },
  { id: "patcher", label: "Patcher" },
  { id: "sandbox_verify", label: "Sandbox Verify" },
  { id: "hitl_approve", label: "HITL #2: Approve" },
  { id: "complete", label: "Complete" },
];

type VisualState = "completed" | "active" | "paused" | "failed" | "pending";

interface WorkflowStepperProps {
  completedStages: ReadonlyArray<StageId>;
  activeStage: StageId | null;
  pausedStage: StageId | null;
  failedStage: StageId | null;
}

const STATE_STYLES: Record<
  VisualState,
  { container: string; dot: string; connector: string }
> = {
  completed: {
    container: "border-emerald-500/50 bg-emerald-500/10 text-emerald-300",
    dot: "bg-emerald-400 text-slate-950",
    connector: "bg-emerald-500/60",
  },
  active: {
    container: "border-indigo-500/60 bg-indigo-500/15 text-indigo-200",
    dot: "bg-indigo-400 animate-pulse text-slate-950",
    connector: "bg-slate-700",
  },
  paused: {
    container: "border-amber-500/60 bg-amber-500/15 text-amber-200",
    dot: "bg-amber-400 animate-pulse text-slate-950",
    connector: "bg-slate-700",
  },
  failed: {
    container: "border-red-500/50 bg-red-500/10 text-red-300",
    dot: "bg-red-400 text-slate-950",
    connector: "bg-red-500/40",
  },
  pending: {
    container: "border-slate-800 bg-slate-900/60 text-slate-500",
    dot: "bg-slate-700 text-slate-400",
    connector: "bg-slate-800",
  },
};

const STATE_LABEL: Record<VisualState, string> = {
  completed: "Done",
  active: "Running",
  paused: "Waiting",
  failed: "Stopped",
  pending: "Pending",
};

export default function WorkflowStepper({
  completedStages,
  activeStage,
  pausedStage,
  failedStage,
}: WorkflowStepperProps) {
  const completedSet = new Set(completedStages);

  function getStageState(id: StageId): VisualState {
    if (failedStage === id) return "failed";
    if (pausedStage === id) return "paused";
    if (activeStage === id) return "active";
    if (completedSet.has(id)) return "completed";
    return "pending";
  }

  return (
    <nav
      aria-label="Workflow progress"
      className="rounded-lg border border-slate-800 bg-slate-900/70 p-4"
    >
      <ol className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">
        {STAGES.map((stage, idx) => {
          const state = getStageState(stage.id);
          const styles = STATE_STYLES[state];
          return (
            <li key={stage.id} className="flex items-center gap-2">
              <div
                className={`flex w-full items-center gap-2 rounded-md border px-2 py-2 transition-colors ${styles.container}`}
              >
                <span
                  className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-[11px] font-bold ${styles.dot}`}
                >
                  {state === "completed" ? (
                    "✓"
                  ) : state === "failed" ? (
                    "✕"
                  ) : state === "paused" ? (
                    "!"
                  ) : (
                    idx + 1
                  )}
                </span>
                <div className="min-w-0">
                  <div className="truncate text-xs font-medium">
                    {stage.label}
                  </div>
                  <div className="text-[10px] opacity-75">
                    {STATE_LABEL[state]}
                  </div>
                </div>
              </div>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
