import React from "react";
import { Zap, History, Calendar, Trash2 } from "lucide-react";

export default function BiTruthToolbar({
  filter,
  onFilterChange,
  onRun,
  onClear,
  hasCases = false,
  onOpenInject,
  onOpenHistory,
  onOpenWindow,
  busy = false,
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
      <div className="inline-flex rounded border border-slate-700 bg-slate-900 p-0.5">
        {[
          ["all", "All"],
          ["passed", "Passed"],
          ["failed", "Failed"],
          ["errored", "Errored"],
        ].map(([k, lbl]) => (
          <button
            key={k}
            type="button"
            onClick={() => onFilterChange && onFilterChange(k)}
            className={`px-2.5 py-1 rounded ${filter === k ? "bg-cyan-500/20 text-cyan-300" : "text-slate-400"}`}
          >
            {lbl}
          </button>
        ))}
      </div>
      <div className="flex flex-wrap gap-2">
        {onClear && (
          <button
            type="button"
            disabled={busy || !hasCases}
            onClick={onClear}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded bg-slate-800 hover:bg-slate-700 disabled:opacity-40 text-slate-200"
          >
            <Trash2 className="w-3.5 h-3.5 text-rose-400" />
            Clear cases
          </button>
        )}
        {onOpenHistory && (
          <button type="button" onClick={onOpenHistory} className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-200">
            <History className="w-3.5 h-3.5 text-slate-400" />
            History
          </button>
        )}
        {onOpenWindow && (
          <button type="button" onClick={onOpenWindow} className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-200">
            <Calendar className="w-3.5 h-3.5 text-amber-400" />
            Add Window Case
          </button>
        )}
        {onOpenInject && (
          <button type="button" onClick={onOpenInject} className="px-3 py-1.5 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200 font-semibold">
            Inject Passing to Verified Queries
          </button>
        )}
        <button
          type="button"
          disabled={busy}
          onClick={onRun}
          className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded bg-cyan-500 text-slate-950 font-semibold disabled:opacity-50"
        >
          <Zap className="w-3.5 h-3.5" />
          {busy ? "Evaluating..." : "Generate & Evaluate Suite"}
        </button>
      </div>
    </div>
  );
}
