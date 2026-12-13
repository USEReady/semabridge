import React from "react";

export default function DeploymentContextCard({ projectName, deployedView, snapshotHash, targetPlatform }) {
  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/60 px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs">
      <div>
        <span className="font-semibold text-slate-200">{projectName || "Active Project"}</span>
        {targetPlatform && <span className="ml-2 text-slate-400">({targetPlatform})</span>}
      </div>
      <div className="font-mono text-[11px] text-slate-400">
        {deployedView ? `Deployed: ${deployedView}` : "Not deployed"}
        {snapshotHash ? ` · hash ${String(snapshotHash).slice(0, 10)}` : ""}
      </div>
    </div>
  );
}
