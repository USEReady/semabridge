import React from "react";
import { formatDriftSummaryLabel } from "./driftCountFormatters";

export default function DriftStatusCard({ latestEvent, activeProject }) {
  const { label } = formatDriftSummaryLabel(latestEvent);
  const noBaseline = latestEvent?.has_baseline === false || latestEvent?.severity === "no_deploy_baseline";
  const sev = latestEvent?.severity || "clean";
  const badge =
    sev === "critical"
      ? "bg-rose-500/20 text-rose-300"
      : sev === "warning"
      ? "bg-amber-500/20 text-amber-300"
      : noBaseline
      ? "bg-slate-700/60 text-slate-300"
      : "bg-emerald-500/20 text-emerald-300";

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/50 px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-xs">
      <div>
        <div className="font-semibold text-slate-200">
          {activeProject ? `${activeProject.name} (${activeProject.project_id})` : "Select a project"}
        </div>
        <div className="text-slate-400 mt-0.5">
          {noBaseline ? "No deploy baseline - run Sync first" : (latestEvent?.summary || "No drift check recorded yet.")}
        </div>
      </div>
      <span className={`px-2.5 py-1 rounded font-mono text-[11px] font-semibold ${badge}`}>
        {noBaseline ? "NO_DEPLOY_BASELINE" : `${sev.toUpperCase()} · ${label}`}
      </span>
    </div>
  );
}
