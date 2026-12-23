"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import { parseSSEStream, ReviewFinding, ReviewResult } from "@/lib/sse";

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

const SEVERITY_BADGE: Record<ReviewFinding["severity"], string> = {
  high: "bg-red-500/20 text-red-300 border-red-500/40",
  medium: "bg-amber-500/20 text-amber-300 border-amber-500/40",
  low: "bg-sky-500/20 text-sky-300 border-sky-500/40",
};

export default function HomePage() {
  const [prUrl, setPrUrl] = useState("");
  const [status, setStatus] = useState<string>("");
  const [truncated, setTruncated] = useState(false);
  const [streamText, setStreamText] = useState<string>("");
  const [result, setResult] = useState<ReviewResult | null>(null);
  const [error, setError] = useState<string>("");
  const [loading, setLoading] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (loading) return;

    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setLoading(true);
    setStatus("Connecting...");
    setTruncated(false);
    setStreamText("");
    setResult(null);
    setError("");

    let terminalReceived = false;

    try {
      const resp = await fetch(`${API_BASE}/api/reviews/stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pr_url: prUrl }),
        signal: controller.signal,
      });

      if (!resp.ok || !resp.body) {
        throw new Error(`HTTP ${resp.status}`);
      }

      for await (const ev of parseSSEStream(resp.body)) {
        if (ev.event === "status") {
          setStatus(ev.data.message);
          if (ev.data.truncated) setTruncated(true);
        } else if (ev.event === "token") {
          setStreamText((prev) => prev + ev.data.text);
        } else if (ev.event === "result") {
          terminalReceived = true;
          setResult(ev.data);
          setStatus("Completed");
        } else if (ev.event === "error") {
          terminalReceived = true;
          setError(ev.data.message);
          setStatus("Failed");
        }
      }

      if (!terminalReceived && !controller.signal.aborted) {
        setError("Stream ended unexpectedly before completing review.");
        setStatus("Failed");
      }
    } catch (err) {
      if (controller.signal.aborted) return;
      setError(err instanceof Error ? err.message : "Request failed");
      setStatus("Failed");
    } finally {
      setLoading(false);
    }
  }

  return (
    <main className="mx-auto max-w-4xl px-6 py-12">
      <header className="mb-8">
        <h1 className="text-3xl font-bold tracking-tight text-white">
          PR Guardian
        </h1>
        <p className="mt-2 text-sm text-slate-400">
          Phase 1 Walking Skeleton — Streaming PR Review over SSE
        </p>
      </header>

      <form onSubmit={handleSubmit} className="flex gap-3">
        <input
          type="url"
          required
          value={prUrl}
          onChange={(e) => setPrUrl(e.target.value)}
          placeholder="https://github.com/owner/repo/pull/123"
          className="flex-1 rounded-lg border border-slate-700 bg-slate-900 px-4 py-2.5 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
        />
        <button
          type="submit"
          disabled={loading}
          className="rounded-lg bg-indigo-600 px-5 py-2.5 text-sm font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
        >
          {loading ? "Reviewing..." : "Start Review"}
        </button>
      </form>

      {status && (
        <div className="mt-4 text-xs text-slate-400">
          Status: <span className="text-slate-200">{status}</span>
        </div>
      )}

      {truncated && (
        <div className="mt-4 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-300">
          Warning: PR diff exceeded the size limit and was truncated before review.
        </div>
      )}

      {error && (
        <div className="mt-4 rounded-lg border border-red-500/40 bg-red-500/10 p-4 text-sm text-red-300">
          {error}
        </div>
      )}

      {streamText && !result && (
        <pre className="mt-6 max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-slate-800 bg-slate-900 p-4 text-xs text-slate-300">
          {streamText}
        </pre>
      )}

      {result && (
        <section className="mt-8 space-y-6">
          <div className="rounded-lg border border-slate-800 bg-slate-900 p-5">
            <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-400">
              Summary
            </h2>
            <p className="mt-2 text-sm text-slate-200">{result.summary}</p>
          </div>

          <div className="space-y-4">
            <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-400">
              Findings ({result.findings.length})
            </h2>
            {result.findings.length === 0 ? (
              <p className="text-sm text-slate-400">No issues found.</p>
            ) : (
              result.findings.map((f, idx) => (
                <div
                  key={`${f.file_path}:${f.line ?? "na"}:${idx}`}
                  className="rounded-lg border border-slate-800 bg-slate-900 p-5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="font-medium text-white">{f.title}</h3>
                    <span
                      className={`rounded border px-2 py-0.5 text-xs font-medium uppercase ${
                        SEVERITY_BADGE[f.severity] ?? SEVERITY_BADGE.low
                      }`}
                    >
                      {f.severity}
                    </span>
                  </div>
                  <p className="mt-1 font-mono text-xs text-slate-400">
                    {f.file_path}
                    {f.line !== null ? `:${f.line}` : ""}
                  </p>
                  <p className="mt-3 text-sm text-slate-300">{f.explanation}</p>
                  <p className="mt-2 text-sm text-emerald-300">
                    Suggestion: {f.suggestion}
                  </p>
                </div>
              ))
            )}
          </div>
        </section>
      )}
    </main>
  );
}
