import React, { useState } from "react";
import { ChevronDown, ChevronRight, Layers, Loader2, Sparkles } from "lucide-react";

const NON_AI_REASONS = new Set(["power_query_transform_not_migrated", "empty_formula"]);

export function DropLedgerSection({
  entries = [],
  projectId,
  resolvingId,
  onResolveAll,
  onResolveOne,
  onOpenPowerQuery,
}) {
  const [showPqRows, setShowPqRows] = useState(false);
  if (!entries || entries.length === 0) return null;

  const pqEntries = entries.filter((e) => e.reason_code === "power_query_transform_not_migrated");
  const pqTableNames = Array.from(
    new Set(
      pqEntries
        .filter((e) => e.object_type === "table")
        .map((e) => e.source_name || e.object_id)
    )
  );
  const pqMetricCount = pqEntries.filter((e) => e.object_type !== "table").length;
  const otherEntries = entries.filter((e) => e.reason_code !== "power_query_transform_not_migrated");
  const aiResolvableCount = otherEntries.filter(
    (e) => e.disposition === "unresolved" && !NON_AI_REASONS.has(e.reason_code)
  ).length;

  return (
    <div className="text-xs space-y-2.5 pt-2 border-t border-slate-800">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="font-semibold text-slate-300">
          DropLedger Transparency ({entries.length} non-SQL item(s))
        </div>
        {aiResolvableCount > 0 && projectId && (
          <button
            type="button"
            disabled={resolvingId !== null}
            onClick={onResolveAll}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-violet-600 hover:bg-violet-500 disabled:opacity-60 text-white text-[11px] font-medium"
          >
            <Sparkles className="w-3 h-3" />
            Resolve All with AI ({aiResolvableCount})
          </button>
        )}
      </div>

      {pqEntries.length > 0 && (
        <div className="rounded-lg border border-amber-500/40 bg-amber-950/25 p-3 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-start gap-2 text-amber-200 min-w-0">
              <Layers className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
              <div className="space-y-0.5">
                <div className="font-semibold">
                  {pqMetricCount > 0
                    ? `${pqMetricCount} metric(s) blocked by Power Query M transforms`
                    : `${pqEntries.length} table(s) have unmigrated Power Query M transforms`}
                  {pqTableNames.length > 0 ? ` on ${pqTableNames.join(", ")}` : ""}
                </div>
                <div className="text-[11px] text-amber-200/80">
                  Skipped by Resolve All with AI (no tokens wasted). Materialize the table(s) into a warehouse view/table
                  or mark them already materialized to unblock these metrics.
                </div>
              </div>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={() => setShowPqRows((v) => !v)}
                className="inline-flex items-center gap-1 px-2 py-1 rounded border border-amber-500/30 text-amber-200 text-[11px] hover:bg-amber-500/10"
              >
                {showPqRows ? <ChevronDown className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />}
                {showPqRows ? "Hide" : `Show (${pqEntries.length})`}
              </button>
              {projectId && onOpenPowerQuery && (
                <button
                  type="button"
                  onClick={() => onOpenPowerQuery(pqEntries.find((e) => e.object_type === "table")?.object_id || "")}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-amber-500 hover:bg-amber-400 text-slate-950 font-semibold text-[11px]"
                >
                  <Layers className="w-3 h-3" />
                  Materialize Power Query →
                </button>
              )}
            </div>
          </div>

          {showPqRows && (
            <div className="space-y-1 max-h-44 overflow-y-auto pt-1 border-t border-amber-500/20">
              {pqEntries.map((e) => (
                <div
                  key={`${e.object_type}-${e.object_id}`}
                  className="rounded bg-slate-950/60 border border-slate-800/70 px-2.5 py-1 text-[11px] font-mono text-slate-400"
                >
                  <span className="text-amber-300">[power_query]</span>{" "}
                  <span className="text-slate-200">{e.source_name}</span>: {e.reason_detail}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {otherEntries.length > 0 && (
        <div className="space-y-1.5">
          {otherEntries.map((e) => {
            const isUnresolved = e.disposition === "unresolved";
            const canAiResolve = isUnresolved && !NON_AI_REASONS.has(e.reason_code);
            const isRowResolving = resolvingId === e.object_id || resolvingId === "__all__";
            return (
              <div
                key={`${e.object_type}-${e.object_id}`}
                className="flex items-center justify-between gap-3 rounded bg-slate-950/60 border border-slate-800/70 px-2.5 py-1.5 text-[11px] font-mono text-slate-400"
              >
                <div className="min-w-0">
                  <span className={isUnresolved ? "text-rose-300" : "text-sky-300"}>
                    [{e.disposition}]
                  </span>{" "}
                  <span className="text-slate-200">{e.source_name}</span>: {e.reason_detail}
                </div>
                {canAiResolve && projectId && (
                  <button
                    type="button"
                    disabled={resolvingId !== null}
                    onClick={() => onResolveOne(e.object_id)}
                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-violet-600/25 hover:bg-violet-600/40 border border-violet-500/40 text-violet-200 text-[10px] font-sans font-medium shrink-0 disabled:opacity-50"
                  >
                    {isRowResolving ? <Loader2 className="w-3 h-3 animate-spin" /> : <Sparkles className="w-3 h-3" />}
                    {isRowResolving ? "Resolving..." : "Resolve with AI"}
                  </button>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

