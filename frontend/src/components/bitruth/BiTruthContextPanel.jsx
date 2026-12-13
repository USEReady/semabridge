import React from "react";

export default function BiTruthContextPanel({ project, parity }) {
  return (
    <div className="rounded border border-slate-800 bg-slate-950/50 px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono text-slate-400">
      <span>
        Model: <strong className="text-slate-200">{project?.name || "—"}</strong> ({project?.source_plugin || "?"} → {project?.target_plugin || "?"})
      </span>
      <span>Target View: {parity?.deployed_view || project?.deployed_view_fqn || "Not deployed"}</span>
      <span>Snapshot: {parity?.snapshot_hash ? String(parity.snapshot_hash).slice(0, 12) : "—"}</span>
    </div>
  );
}
