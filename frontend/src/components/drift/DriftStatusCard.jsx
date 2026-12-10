import React from "react";
import { formatDriftSummaryLabel } from "./driftCountFormatters";

function formatSourceLocation(p) {
  if (!p) return "—";
  const sc = p.source_config || {};
  const parts = [
    p.source_plugin,
    sc.workspace_name || sc.workspace_id,
    sc.dataset_name || sc.model_name || sc.dataset_id || sc.pbix_path,
  ].filter(Boolean);
  return parts.join(" · ") || p.source_plugin || "—";
}

function formatTargetLocation(p) {
  if (!p) return "—";
  if (p.deployed_view_fqn) return `${p.target_plugin} · ${p.deployed_view_fqn}`;
  const tc = p.target_config || {};
  const db = tc.database || tc.catalog || "";
  const sch = tc.schema || "";
  const loc = [db, sch].filter(Boolean).join(".");
  return `${p.target_plugin} · ${loc ? `${loc} (no deployed view)` : "no deployed view"}`;
}

export default function DriftStatusCard({ latestEvent, activeProject, direction }) {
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
        {activeProject && (
          <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[11px] font-mono text-slate-400">
            <span className={direction === "bi_side" ? "text-cyan-300" : ""}>
              Source: {formatSourceLocation(activeProject)}
            </span>
            <span className={direction === "data_side" ? "text-cyan-300" : ""}>
              Target: {formatTargetLocation(activeProject)}
            </span>
          </div>
        )}
      </div>
      <span className={`px-2.5 py-1 rounded font-mono text-[11px] font-semibold ${badge}`}>
        {noBaseline ? "NO_DEPLOY_BASELINE" : `${sev.toUpperCase()} · ${label}`}
      </span>
    </div>
  );
}
