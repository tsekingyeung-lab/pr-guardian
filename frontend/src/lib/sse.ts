export interface ReviewFinding {
  file_path: string;
  line: number | null;
  severity: "high" | "medium" | "low";
  title: string;
  explanation: string;
  suggestion: string;
}

export interface ReviewResult {
  summary: string;
  findings: ReviewFinding[];
}

export type SSEEvent =
  | { event: "status"; data: { message: string; truncated?: boolean } }
  | { event: "token"; data: { text: string } }
  | { event: "result"; data: ReviewResult }
  | { event: "error"; data: { message: string } };

const KNOWN_EVENTS = new Set<SSEEvent["event"]>([
  "status",
  "token",
  "result",
  "error",
]);

function parseSSEBlock(block: string): SSEEvent | null {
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

  if (!KNOWN_EVENTS.has(eventName as SSEEvent["event"]) || dataLines.length === 0) {
    return null;
  }

  try {
    return {
      event: eventName as SSEEvent["event"],
      data: JSON.parse(dataLines.join("\n")),
    } as SSEEvent;
  } catch {
    return null;
  }
}

export async function* parseSSEStream(
  body: ReadableStream<Uint8Array>
): AsyncGenerator<SSEEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        buffer += decoder.decode();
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
