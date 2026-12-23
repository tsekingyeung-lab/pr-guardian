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

export async function* parseSSEStream(
  body: ReadableStream<Uint8Array>
): AsyncGenerator<SSEEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    const blocks = buffer.split("\n\n");
    buffer = blocks.pop() ?? "";

    for (const block of blocks) {
      if (!block.trim()) continue;
      let eventName = "message";
      let dataStr = "{}";
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) {
          eventName = line.slice("event:".length).trim();
        } else if (line.startsWith("data:")) {
          dataStr = line.slice("data:".length).trim();
        }
      }
      yield {
        event: eventName as SSEEvent["event"],
        data: JSON.parse(dataStr),
      } as SSEEvent;
    }
  }
}
