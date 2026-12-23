export const API_BASE =
  process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export interface WorkflowFinding {
  id: string;
  agent: "correctness" | "security";
  file_path: string;
  line: number | null;
  severity: "high" | "medium" | "low";
  title: string;
  evidence: string;
  explanation: string;
  suggestion: string;
}

export interface TriagePlan {
  summary: string;
  focus_files: string[];
  risk_areas: string[];
}

export interface PatchProposal {
  unified_diff: string;
  explanation: string;
  addressed_finding_ids: string[];
  revision: number;
}

export const AST_CONTEXT_CHAR_BUDGET = 24_000;

export interface ASTSymbolContext {
  file_path: string;
  symbol_name: string;
  kind: "function" | "class" | "method";
  start_line: number;
  end_line: number;
  source: string;
}

export interface CallerReference {
  symbol_name: string;
  file_path: string;
  line: number;
  snippet: string;
}

export interface RelatedTestFile {
  file_path: string;
  reason: string;
  excerpt: string;
}

export interface ASTContext {
  modified_symbols: ASTSymbolContext[];
  callers: CallerReference[];
  related_tests: RelatedTestFile[];
  total_chars: number;
  truncated: boolean;
  error: string | null;
}

export interface SandboxCheckStep {
  name: "git_apply" | "ruff" | "pytest";
  status: "passed" | "failed" | "skipped" | "passed_no_tests";
  exit_code: number | null;
  output: string;
}

export interface SandboxResult {
  status:
    | "passed"
    | "passed_no_tests"
    | "failed"
    | "missing_dependency"
    | "sandbox_unavailable";
  attempts: number;
  steps: SandboxCheckStep[];
  logs: string;
  missing_module: string | null;
  message: string;
}

export interface SelectFindingsPayload {
  triage?: TriagePlan;
  findings: WorkflowFinding[];
  ast_context?: ASTContext | null;
  message?: string;
}

export interface ApprovePatchPayload {
  patch: PatchProposal;
  revision: number;
  max_revisions: number;
  previous_feedback?: string | null;
  sandbox_result?: SandboxResult | null;
  message?: string;
}

export type ResumePayload =
  | {
      breakpoint: "select_findings";
      selected_finding_ids: string[];
      action: "continue" | "abort";
    }
  | {
      breakpoint: "approve_patch";
      decision: "approve" | "reject" | "abort";
      feedback?: string;
    };

export interface WorkflowNodeData {
  node: string;
  status: string;
  summary?: string;
}

export interface WorkflowInterruptData {
  thread_id: string;
  breakpoint: "select_findings" | "approve_patch";
  payload: SelectFindingsPayload | ApprovePatchPayload | Record<string, unknown>;
}

export interface WorkflowCompleteData {
  thread_id: string;
  status: string;
  state: Record<string, unknown>;
}

export interface TraceSpan {
  span_id: string;
  thread_id: string;
  node: string;
  status: string;
  model: string | null;
  tier: "fast" | "strong" | null;
  prompt_version: string | null;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  baseline_strong_cost_usd: number;
  latency_ms: number;
  sandbox_exit_code: number | null;
  input_summary: string;
  output_summary: string;
  started_at: string;
}

export interface WorkflowTraceSummary {
  thread_id: string;
  pr_url: string;
  mode: "live" | "replay";
  status: string;
  total_input_tokens: number;
  total_output_tokens: number;
  total_cost_usd: number;
  baseline_strong_cost_usd: number;
  cost_savings_pct: number;
  total_latency_ms: number;
  span_count: number;
  created_at: string;
  spans: TraceSpan[];
}

export interface ReplayCase {
  id: string;
  title: string;
  pr_url: string;
  repo: string;
  category: string;
  description: string;
  expected_outcome: string;
}

export interface EvalMetrics {
  finding_recall: number;
  false_positive_rate: number;
  evidence_grounding_rate: number;
  patch_pass_rate: number;
  avg_latency_ms: number;
  avg_cost_usd: number;
  baseline_strong_avg_cost_usd: number;
  cost_savings_pct: number;
}

export interface EvalVariantSummary {
  avg_cost_usd: number;
  avg_latency_ms: number;
  finding_recall: number;
}

export interface EvalCaseResult {
  id: string;
  title: string;
  category: string;
  is_clean: boolean;
  found_expected: boolean;
  false_positives: number;
  grounded_ratio: number;
  patch_passed: boolean | null;
  latency_ms: number;
  cost_usd: number;
  baseline_cost_usd: number;
  routed_tier: string;
}

export interface EvalReport {
  mode: string;
  generated_at: string;
  dataset_size: number;
  bug_cases: number;
  clean_cases: number;
  metrics: EvalMetrics;
  comparison: {
    baseline_single_strong: EvalVariantSummary;
    routed_multi_agent: EvalVariantSummary;
  };
  cases: EvalCaseResult[];
}

export type WorkflowSSEEvent =
  | { event: "thread"; data: { thread_id: string } }
  | { event: "status"; data: { message: string; truncated?: boolean } }
  | { event: "node"; data: WorkflowNodeData }
  | { event: "trace_span"; data: TraceSpan }
  | { event: "interrupt"; data: WorkflowInterruptData }
  | { event: "complete"; data: WorkflowCompleteData }
  | { event: "error"; data: { message: string } };

const KNOWN_EVENTS = new Set<WorkflowSSEEvent["event"]>([
  "thread",
  "status",
  "node",
  "trace_span",
  "interrupt",
  "complete",
  "error",
]);

function parseSSEBlock(block: string): WorkflowSSEEvent | null {
  const trimmed = block.trim();
  if (!trimmed) return null;

  let eventName = "";
  const dataLines: string[] = [];

  for (const line of trimmed.split("\n")) {
    if (line.startsWith(":")) continue;
    if (line.startsWith("event:")) {
      eventName = line.slice("event:".length).trim();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice("data:".length).trimStart());
    }
  }

  if (
    !KNOWN_EVENTS.has(eventName as WorkflowSSEEvent["event"]) ||
    dataLines.length === 0
  ) {
    return null;
  }

  try {
    return {
      event: eventName as WorkflowSSEEvent["event"],
      data: JSON.parse(dataLines.join("\n")),
    } as WorkflowSSEEvent;
  } catch {
    return null;
  }
}

export async function* parseWorkflowSSEStream(
  body: ReadableStream<Uint8Array>
): AsyncGenerator<WorkflowSSEEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        buffer += decoder.decode().replace(/\r\n/g, "\n");
        break;
      }
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");

      const blocks = buffer.split("\n\n");
      buffer = blocks.pop() ?? "";

      for (const block of blocks) {
        const parsed = parseSSEBlock(block);
        if (parsed) yield parsed;
      }
    }

    if (buffer.trim()) {
      const parsed = parseSSEBlock(buffer);
      if (parsed) yield parsed;
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

async function readErrorMessage(resp: Response): Promise<string> {
  if (resp.status === 429) {
    const retryAfter = resp.headers.get("Retry-After");
    let detail = "";
    try {
      const text = await resp.text();
      if (text) {
        const json = JSON.parse(text) as { detail?: string; message?: string };
        detail = json.detail ?? json.message ?? "";
      }
    } catch {
      // ignore body parse failure on 429
    }
    const base = detail || "Rate limit exceeded (HTTP 429).";
    return retryAfter
      ? `${base} Please retry in ${retryAfter}s.`
      : `${base} Please wait a moment before starting another live PR run.`;
  }
  const fallback = `HTTP ${resp.status}`;
  try {
    const text = await resp.text();
    if (!text) return fallback;
    const json = JSON.parse(text) as { detail?: string; message?: string };
    return json.detail ?? json.message ?? text.slice(0, 200);
  } catch {
    return fallback;
  }
}

export async function* startWorkflowStream(
  prUrl: string,
  signal?: AbortSignal
): AsyncGenerator<WorkflowSSEEvent> {
  const resp = await fetch(`${API_BASE}/api/workflows/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ pr_url: prUrl }),
    signal,
  });

  if (!resp.ok || !resp.body) {
    throw new Error(await readErrorMessage(resp));
  }

  yield* parseWorkflowSSEStream(resp.body);
}

export async function* resumeWorkflowStream(
  threadId: string,
  payload: ResumePayload,
  signal?: AbortSignal
): AsyncGenerator<WorkflowSSEEvent> {
  const resp = await fetch(
    `${API_BASE}/api/workflows/${encodeURIComponent(threadId)}/resume`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal,
    }
  );

  if (!resp.ok || !resp.body) {
    throw new Error(await readErrorMessage(resp));
  }

  yield* parseWorkflowSSEStream(resp.body);
}

export async function fetchReplayCases(
  signal?: AbortSignal
): Promise<ReplayCase[]> {
  const resp = await fetch(`${API_BASE}/api/replay/cases`, { signal });
  if (!resp.ok) {
    throw new Error(await readErrorMessage(resp));
  }
  const json = (await resp.json()) as { cases?: ReplayCase[] };
  return Array.isArray(json.cases) ? json.cases : [];
}

export async function* startReplayStream(
  caseId: string,
  signal?: AbortSignal
): AsyncGenerator<WorkflowSSEEvent> {
  const resp = await fetch(`${API_BASE}/api/replay/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ case_id: caseId }),
    signal,
  });

  if (!resp.ok || !resp.body) {
    throw new Error(await readErrorMessage(resp));
  }

  yield* parseWorkflowSSEStream(resp.body);
}

export async function* resumeReplayStream(
  threadId: string,
  payload: ResumePayload,
  signal?: AbortSignal
): AsyncGenerator<WorkflowSSEEvent> {
  const resp = await fetch(
    `${API_BASE}/api/replay/${encodeURIComponent(threadId)}/resume`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal,
    }
  );

  if (!resp.ok || !resp.body) {
    throw new Error(await readErrorMessage(resp));
  }

  yield* parseWorkflowSSEStream(resp.body);
}

export async function fetchTraces(
  signal?: AbortSignal
): Promise<WorkflowTraceSummary[]> {
  const resp = await fetch(`${API_BASE}/api/traces`, { signal });
  if (!resp.ok) {
    throw new Error(await readErrorMessage(resp));
  }
  const json = (await resp.json()) as { traces?: WorkflowTraceSummary[] };
  return Array.isArray(json.traces) ? json.traces : [];
}

export async function fetchTraceDetail(
  threadId: string,
  signal?: AbortSignal
): Promise<WorkflowTraceSummary> {
  const resp = await fetch(
    `${API_BASE}/api/traces/${encodeURIComponent(threadId)}`,
    { signal }
  );
  if (!resp.ok) {
    throw new Error(await readErrorMessage(resp));
  }
  return (await resp.json()) as WorkflowTraceSummary;
}

export async function fetchLatestEvalReport(
  signal?: AbortSignal
): Promise<EvalReport> {
  const resp = await fetch(`${API_BASE}/api/evals/latest`, { signal });
  if (!resp.ok) {
    throw new Error(await readErrorMessage(resp));
  }
  return (await resp.json()) as EvalReport;
}
