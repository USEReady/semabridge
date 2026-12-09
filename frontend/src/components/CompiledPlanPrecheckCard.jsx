import React from "react";
import { AlertTriangle, CheckCircle2, ShieldCheck } from "lucide-react";

/**
 * Displays Step 5 static compiled DDL & Metric View YAML validation results
 * (duplicate view columns, duplicate YAML names, unresolved table aliases, invalid FQNs).
 */
export function CompiledPlanPrecheckCard({ planValidation }) {
  if (!planValidation) return null;

  const passed = Boolean(planValidation.passed);
  const errors = planValidation.errors || [];
  const checksRun = planValidation.checks_run || 0;

  if (passed) {
    return (
      <div className="flex items-center gap-2 rounded-lg border border-emerald-500/35 bg-emerald-950/20 px-4 py-2.5 text-xs text-emerald-300">
        <ShieldCheck className="w-4 h-4 text-emerald-400 shrink-0" />
        <span>
          Compiled DDL &amp; Metric View YAML Pre-Check passed ({checksRun} static check{checksRun === 1 ? "" : "s"}, zero duplicate columns or unresolved aliases).
        </span>
      </div>
    );
  }

  return (
    <div className="rounded-lg border border-rose-500/45 bg-rose-950/25 p-4 space-y-2.5 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 font-semibold text-rose-300">
          <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0" />
          Compiled DDL &amp; YAML Pre-Check Found {errors.length} Issue(s)
        </div>
        <span className="px-2 py-0.5 rounded-full text-[10px] font-mono uppercase bg-rose-500/20 text-rose-200 border border-rose-500/40">
          Fix Before Sync
        </span>
      </div>
      <div className="space-y-1.5 max-h-40 overflow-y-auto">
        {errors.map((err, idx) => (
          <div
            key={`${err.code}-${idx}`}
            className="flex items-start gap-2 rounded bg-slate-950/70 border border-rose-500/30 px-2.5 py-1.5 text-[11px]"
          >
            <span className="px-1.5 py-0.5 rounded bg-rose-500/20 text-rose-300 font-mono text-[10px] shrink-0">
              {err.code}
            </span>
            <span className="text-slate-200 font-mono break-words">{err.detail}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

