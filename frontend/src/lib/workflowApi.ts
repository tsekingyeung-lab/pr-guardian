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

export interface SelectFindingsPayload {
  triage?: TriagePlan;
  findings: WorkflowFinding[];
  message?: string;
}

export interface ApprovePatchPayload {
  patch: PatchProposal;
  revision: number;
  max_revisions: number;
  previous_feedback?: string | null;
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

export type WorkflowSSEEvent =
  | { event: "thread"; data: { thread_id: string } }
  | { event: "status"; data: { message: string; truncated?: boolean } }
  | { event: "node"; data: WorkflowNodeData }
  | { event: "interrupt"; data: WorkflowInterruptData }
  | { event: "complete"; data: WorkflowCompleteData }
  | { event: "error"; data: { message: string } };

const KNOWN_EVENTS = new Set<WorkflowSSEEvent["event"]>([
  "thread",
  "status",
  "node",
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
