"use client";

import { useState } from "react";
import {
  AST_CONTEXT_CHAR_BUDGET,
  type ASTContext,
  type ASTSymbolContext,
} from "@/lib/workflowApi";

interface AstContextCardProps {
  astContext: ASTContext;
  defaultExpanded?: boolean;
}

const KIND_BADGE: Record<ASTSymbolContext["kind"], string> = {
  function: "border-cyan-500/30 bg-cyan-500/15 text-cyan-300",
  class: "border-purple-500/30 bg-purple-500/15 text-purple-300",
  method: "border-sky-500/30 bg-sky-500/15 text-sky-300",
};

export default function AstContextCard({
  astContext,
  defaultExpanded = false,
}: AstContextCardProps) {
  const [expanded, setExpanded] = useState(defaultExpanded);

  const modifiedSymbols = Array.isArray(astContext.modified_symbols)
    ? astContext.modified_symbols
    : [];
  const callers = Array.isArray(astContext.callers) ? astContext.callers : [];
  const relatedTests = Array.isArray(astContext.related_tests)
    ? astContext.related_tests
    : [];

  const totalChars =
    typeof astContext.total_chars === "number" ? astContext.total_chars : 0;
  const pct = Math.min(
    100,
    Math.max(0, Math.round((totalChars / AST_CONTEXT_CHAR_BUDGET) * 100))
  );
  const hasAnyItems =
    modifiedSymbols.length > 0 || callers.length > 0 || relatedTests.length > 0;

  return (
    <div className="rounded-md border border-slate-800 bg-slate-950/60">
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        aria-expanded={expanded}
        className="flex w-full flex-wrap items-center justify-between gap-3 px-4 py-3 text-left transition-colors hover:bg-slate-900/60"
      >
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-block w-3 text-xs text-slate-400">
            {expanded ? "▾" : "▸"}
          </span>
          <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            AST Context
          </h3>
          <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-300">
            {modifiedSymbols.length} symbol
            {modifiedSymbols.length === 1 ? "" : "s"}
          </span>
          <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-300">
            {callers.length} caller{callers.length === 1 ? "" : "s"}
          </span>
          <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-300">
            {relatedTests.length} test{relatedTests.length === 1 ? "" : "s"}
          </span>
          {astContext.truncated && (
            <span className="rounded-full border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-amber-300">
              Truncated
            </span>
          )}
          {astContext.error && (
            <span className="rounded-full border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-amber-300">
              Partial / Unavailable
            </span>
          )}
        </div>

        <div className="flex items-center gap-2.5">
          <div className="w-24 overflow-hidden rounded-full bg-slate-800 sm:w-32">
            <div
              className={`h-1.5 rounded-full transition-all ${
                astContext.truncated || pct >= 90
                  ? "bg-amber-400"
                  : "bg-indigo-400"
              }`}
              style={{ width: `${pct}%` }}
            />
          </div>
          <span className="whitespace-nowrap font-mono text-[11px] text-slate-400">
            {totalChars.toLocaleString()} /{" "}
            {AST_CONTEXT_CHAR_BUDGET.toLocaleString()} chars
          </span>
        </div>
      </button>

      {astContext.error && (
        <div className="mx-4 mb-3 rounded border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
          AST context note: {astContext.error}
        </div>
      )}

      {expanded && (
        <div className="space-y-4 border-t border-slate-800 px-4 py-4">
          {!hasAnyItems && !astContext.error && (
            <p className="text-xs text-slate-400">
              No Python AST symbols, cross-file callers, or related tests were
              extracted for this PR.
            </p>
          )}

          {modifiedSymbols.length > 0 && (
            <div className="space-y-2">
              <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                Modified AST Symbols ({modifiedSymbols.length})
              </h4>
              <ul className="space-y-2">
                {modifiedSymbols.map((sym, idx) => (
                  <li
                    key={`${sym.file_path}-${sym.symbol_name}-${sym.start_line}-${idx}`}
                    className="rounded border border-slate-800 bg-slate-900/70 px-3 py-2"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span
                          className={`rounded-full border px-2 py-0.5 text-[10px] font-medium uppercase ${
                            KIND_BADGE[sym.kind] ?? KIND_BADGE.function
                          }`}
                        >
                          {sym.kind}
                        </span>
                        <span className="font-mono text-xs font-semibold text-white">
                          {sym.symbol_name}
                        </span>
                      </div>
                      <span className="font-mono text-[11px] text-slate-400">
                        {sym.file_path}:{sym.start_line}-{sym.end_line}
                      </span>
                    </div>
                    {sym.source && (
                      <details className="mt-2">
                        <summary className="cursor-pointer text-[11px] text-slate-400 hover:text-slate-200">
                          View source excerpt
                        </summary>
                        <pre className="mt-1.5 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded border border-slate-800 bg-slate-950 p-2 font-mono text-[11px] text-slate-300">
                          {sym.source}
                        </pre>
                      </details>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {callers.length > 0 && (
            <div className="space-y-2">
              <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                Cross-File Callers ({callers.length})
              </h4>
              <ul className="space-y-2">
                {callers.map((caller, idx) => (
                  <li
                    key={`${caller.file_path}-${caller.symbol_name}-${caller.line}-${idx}`}
                    className="rounded border border-slate-800 bg-slate-900/70 px-3 py-2"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-mono text-xs font-semibold text-cyan-300">
                        {caller.symbol_name}
                      </span>
                      <span className="font-mono text-[11px] text-slate-400">
                        {caller.file_path}:{caller.line}
                      </span>
                    </div>
                    {caller.snippet && (
                      <pre className="mt-1.5 overflow-x-auto whitespace-pre-wrap break-words rounded border border-slate-800 bg-slate-950 p-2 font-mono text-[11px] text-slate-300">
                        {caller.snippet}
                      </pre>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {relatedTests.length > 0 && (
            <div className="space-y-2">
              <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                Related Test Files ({relatedTests.length})
              </h4>
              <ul className="space-y-2">
                {relatedTests.map((testFile, idx) => (
                  <li
                    key={`${testFile.file_path}-${idx}`}
                    className="rounded border border-slate-800 bg-slate-900/70 px-3 py-2"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-mono text-xs text-emerald-300">
                        {testFile.file_path}
                      </span>
                      <span className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 text-[10px] text-slate-300">
                        {testFile.reason}
                      </span>
                    </div>
                    {testFile.excerpt && (
                      <details className="mt-2">
                        <summary className="cursor-pointer text-[11px] text-slate-400 hover:text-slate-200">
                          View excerpt
                        </summary>
                        <pre className="mt-1.5 max-h-40 overflow-auto whitespace-pre-wrap break-words rounded border border-slate-800 bg-slate-950 p-2 font-mono text-[11px] text-slate-300">
                          {testFile.excerpt}
                        </pre>
                      </details>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
