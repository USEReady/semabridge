import React, { useState } from "react";
import { CheckCircle2, Info, RefreshCw } from "lucide-react";

export function WizardStep6Deploy({
  dryRunResult,
  targetCfg = {},
  batchCount = 1,
  busy = false,
  onBack,
  onDeploy,
}) {
  const [forceFullOverride, setForceFullOverride] = useState(false);

  const alreadyInTarget = Boolean(dryRunResult?.already_in_target);
  const syncMode = dryRunResult?.sync_mode || (alreadyInTarget ? "upsert_incremental" : "initial_full");
  const deployedFqn = dryRunResult?.deployed_view_fqn || "";
  const mappings = dryRunResult?.mappings || [];
  const newCount = mappings.filter((m) => m.change_state === "new").length;
  const modCount = mappings.filter((m) => m.change_state === "modified").length;
  const removedCount = (dryRunResult?.merkle_diff?.removed_metrics || []).length;

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-6 space-y-4">
      <h2 className="text-sm font-semibold text-slate-100">Ready for Staged Warehouse Deployment</h2>

      {syncMode === "upsert_noop" ? (
        <div className="p-3.5 rounded-lg border border-emerald-500/40 bg-emerald-950/20 text-xs space-y-1">
          <div className="flex items-center gap-2 font-semibold text-emerald-300">
            <CheckCircle2 className="w-4 h-4 shrink-0" />
            Model Already in Target — Up to Date (0 changes)
          </div>
          <p className="text-slate-300">
            <span className="font-mono">{deployedFqn || "Target view"}</span> already matches the latest SIR snapshot.
            In <strong>Upsert mode</strong>, deploying will skip warehouse DDL unless you check{" "}
            <strong>Force Full Override</strong> below.
          </p>
        </div>
      ) : alreadyInTarget ? (
        <div className="p-3.5 rounded-lg border border-amber-500/40 bg-amber-950/20 text-xs space-y-1">
          <div className="flex items-center gap-2 font-semibold text-amber-300">
            <RefreshCw className="w-4 h-4 shrink-0" />
            Model Already in Target — Upsert Incremental Update
          </div>
          <p className="text-slate-300">
            Updating <span className="font-mono">{deployedFqn || "existing view"}</span> ({newCount} new, {modCount} modified, {removedCount} removed metric(s)) while preserving deployed names, overrides, and Genie Space ID.
          </p>
        </div>
      ) : (
        <div className="p-3.5 rounded-lg border border-cyan-500/35 bg-cyan-950/20 text-xs space-y-1">
          <div className="flex items-center gap-2 font-semibold text-cyan-300">
            <Info className="w-4 h-4 shrink-0" />
            Initial Full Sync — Creating New Target Model
          </div>
          <p className="text-slate-300">
            This model has not been synced to the target yet. SemaBridge will perform a full initial staged deployment and record the v1 baseline snapshot.
          </p>
        </div>
      )}

      <p className="text-xs text-slate-400">
        SemaBridge will acquire an exclusive project lease, stage objects in the restricted staging schema, verify definitions, promote to production, apply ownership tags, and record a versioned SIR snapshot.
        {targetCfg.create_genie_space
          ? " Post-promotion, SemaBridge will also create/sync the AI/BI Genie Space and auto-link its Space ID for Ask AI."
          : ""}
      </p>

      {alreadyInTarget && (
        <label className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer select-none pt-1">
          <input
            type="checkbox"
            checked={forceFullOverride}
            onChange={(e) => setForceFullOverride(e.target.checked)}
            className="rounded border-slate-600"
          />
          <span>
            <strong>Force Full Override</strong> — re-run full target DDL even if no changes were detected
          </span>
        </label>
      )}

      <div className="flex justify-between pt-2">
        <button
          type="button"
          onClick={onBack}
          className="px-3.5 py-2 rounded-md bg-slate-800 text-slate-200 text-xs"
        >
          Back to Dry-Run
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => onDeploy(forceFullOverride)}
          className="px-5 py-2 rounded-md bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-xs font-semibold disabled:opacity-60"
        >
          {busy
            ? "Deploying..."
            : batchCount > 1
            ? `Execute Staged Sync (${batchCount} Models) Now`
            : forceFullOverride
            ? "Execute Force Full Override Now"
            : syncMode === "upsert_noop"
            ? "Verify Upsert (Skip Unchanged)"
            : alreadyInTarget
            ? "Execute Upsert Sync Now"
            : "Execute Initial Full Sync Now"}
        </button>
      </div>
    </div>
  );
}

