import React from "react";
import { CheckCircle2, AlertTriangle, Sparkles } from "lucide-react";

/**
 * Displays the non-destructive Databricks AI/BI Genie Space readiness pre-check
 * inside Step 5 (Dry-Run) before the user commits to deploying in Step 6.
 */
export function GeniePrecheckCard({ precheck }) {
  if (!precheck || !precheck.enabled) return null;

  const ready = Boolean(precheck.ready);
  const checks = precheck.checks || [];
  const actionLabel =
    precheck.action === "update"
      ? `Will update existing Genie Space${precheck.existing_space_id ? ` (${precheck.existing_space_id})` : ""}`
      : `Will create new Genie Space "${precheck.title || "SemaBridge Genie Space"}"`;

  return (
    <div
      className={`rounded-lg border p-4 space-y-3 ${
        ready
          ? "border-emerald-500/40 bg-emerald-950/20"
          : "border-rose-500/40 bg-rose-950/20"
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Sparkles className={`w-4 h-4 ${ready ? "text-emerald-400" : "text-rose-400"}`} />
          <h3 className="text-xs font-semibold text-slate-100">
            AI/BI Genie Space Pre-Check
          </h3>
          <span
            className={`px-2 py-0.5 rounded-full text-[10px] font-semibold uppercase tracking-wide ${
              ready
                ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"
                : "bg-rose-500/20 text-rose-300 border border-rose-500/40"
            }`}
          >
            {ready ? (precheck.action === "update" ? "Ready to Update" : "Ready to Create") : "Issues Found"}
          </span>
        </div>
        <span className="text-[11px] font-mono text-slate-400">{actionLabel}</span>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
        {checks.map((chk, idx) => (
          <div
            key={`${chk.name}-${idx}`}
            className={`flex items-start gap-2 rounded-md border px-3 py-2 text-[11px] ${
              chk.passed
                ? "border-slate-800 bg-slate-900/50 text-slate-300"
                : "border-rose-500/30 bg-rose-950/30 text-rose-200"
            }`}
          >
            {chk.passed ? (
              <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400 shrink-0 mt-0.5" />
            ) : (
              <AlertTriangle className="w-3.5 h-3.5 text-rose-400 shrink-0 mt-0.5" />
            )}
            <div className="min-w-0">
              <div className="font-semibold">{chk.name}</div>
              <div className="text-[11px] text-slate-400 break-words">{chk.detail}</div>
            </div>
          </div>
        ))}
      </div>

      <p className="text-[11px] text-slate-400">
        {ready
          ? `No Genie Space has been created yet. Clicking Deploy in Step 6 will promote the Metric View (${precheck.view_fqn || "target view"}), create/sync the Genie Space, and auto-link its Space ID for Ask AI.`
          : "Resolve the Genie issues above in Step 2 (e.g. select a SQL Warehouse or check workspace permissions) before deploying, or uncheck Genie Space creation to deploy only the Metric View."}
      </p>
    </div>
  );
}

