import React from "react";
import { Layers, CheckCircle2, AlertTriangle } from "lucide-react";

export function WizardBatchSwitcher({ items = [], activeIdx = 0, onSelect }) {
  if (items.length <= 1) return null;

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/40 px-4 py-3 flex flex-wrap items-center justify-between gap-2 text-xs">
      <div className="flex items-center gap-2 font-semibold text-slate-200 shrink-0">
        <Layers className="w-4 h-4 text-cyan-400" />
        Multi-Model Batch ({items.length} models):
      </div>
      <div className="flex flex-wrap items-center gap-1.5">
        {items.map((it, idx) => {
          const active = idx === activeIdx;
          const dryOk = it.dryRunResult?.status === "succeeded";
          const dryFail = it.dryRunResult?.status === "failed";
          return (
            <button
              key={it.project?.project_id || idx}
              type="button"
              onClick={() => onSelect(idx)}
              className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-lg border font-medium transition-colors ${
                active
                  ? "bg-cyan-500/15 border-cyan-500/40 text-cyan-300"
                  : "bg-slate-950 border-slate-800 text-slate-300 hover:border-slate-700"
              }`}
            >
              {dryOk && <CheckCircle2 className="w-3 h-3 text-emerald-400" />}
              {dryFail && <AlertTriangle className="w-3 h-3 text-rose-400" />}
              <span className="truncate max-w-[200px]">{it.project?.name || `Model ${idx + 1}`}</span>
            </button>
          );
        })}
      </div>
    </div>
  );
}

