import React from "react";
import { AlertTriangle, CheckCircle2, Database, Layers } from "lucide-react";

/**
 * Displays Step 5 (Dry-Run) live base-table existence check & opt-in Dev/Sandbox Stub Tables notice
 * before the user commits to Step 6 deployment.
 */
export function TargetTablePrecheckCard({ targetTables }) {
  if (!targetTables || !targetTables.inspected) return null;

  const missing = targetTables.missing_tables || [];
  const total = targetTables.total_tables || 0;
  const stubMode = Boolean(targetTables.stub_mode);

  if (missing.length === 0) {
    return (
      <div className="flex items-center gap-2 rounded-lg border border-emerald-500/35 bg-emerald-950/20 px-4 py-2.5 text-xs text-emerald-300">
        <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0" />
        <span>
          All <strong>{total}</strong> physical base table{total === 1 ? "" : "s"} verified in target warehouse schema.
        </span>
      </div>
    );
  }

  if (stubMode) {
    return (
      <div className="rounded-lg border border-amber-500/40 bg-amber-950/20 p-4 space-y-2.5 text-xs">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 font-semibold text-amber-300">
            <Layers className="w-4 h-4 text-amber-400 shrink-0" />
            Stub Tables Mode Active (Dev / Sandbox) — {missing.length} Missing Base Table(s)
          </div>
          <span className="px-2 py-0.5 rounded-full text-[10px] font-mono uppercase bg-amber-500/20 text-amber-200 border border-amber-500/40">
            semabridge_stub = true
          </span>
        </div>
        <p className="text-[11px] text-slate-300">
          Deploy will scaffold empty typed Delta tables for the missing tables below (existing real tables are never overwritten). Metrics will return <code className="font-mono">NULL</code>/<code className="font-mono">0</code> until real data is loaded.
        </p>
        <div className="flex flex-wrap gap-1.5">
          {missing.map((t) => (
            <span
              key={t}
              className="px-2 py-0.5 rounded bg-slate-950/70 border border-amber-500/30 font-mono text-[11px] text-amber-200"
            >
              {t}
            </span>
          ))}
        </div>
      </div>
    );
  }

  return (
    <div className="rounded-lg border border-rose-500/45 bg-rose-950/20 p-4 space-y-2.5 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 font-semibold text-rose-300">
          <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0" />
          Missing Base Tables in Target Warehouse ({missing.length} of {total})
        </div>
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-mono uppercase bg-rose-500/20 text-rose-200 border border-rose-500/40">
          <Database className="w-3 h-3" />
          Will Fail on Deploy
        </span>
      </div>
      <p className="text-[11px] text-slate-300">
        These physical base tables were not found in the selected target catalog/schema. Go back to <strong>Step 2</strong> to select the schema where they live, load the physical tables first, or opt in to <strong>Create empty schema-only stub tables (Dev / Sandbox)</strong> for schema-first prototyping.
      </p>
      <div className="flex flex-wrap gap-1.5">
        {missing.map((t) => (
          <span
            key={t}
            className="px-2 py-0.5 rounded bg-slate-950/70 border border-rose-500/35 font-mono text-[11px] text-rose-200"
          >
            {t}
          </span>
        ))}
      </div>
    </div>
  );
}

