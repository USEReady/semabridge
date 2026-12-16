import React from "react";
import { Link } from "react-router-dom";
import { AlertTriangle, Info, KeyRound, Sparkles, Layers } from "lucide-react";
import { SchemaForm } from "./SchemaForm";
import { FabricDeviceLoginButton } from "./FabricDeviceLoginButton";
import { WizardMultiModelPicker } from "./WizardMultiModelPicker";

export function WizardStep2Config({
  dupResult,
  activeSourceSchema,
  activeTargetSchema,
  sourceAccounts = [],
  targetAccounts = [],
  sourceAccountId,
  onSelectSourceAccount,
  targetAccountId,
  onSelectTargetAccount,
  onAccountsChanged,
  sourceCfg,
  onChangeSourceCfg,
  targetCfg,
  onChangeTargetCfg,
  sampleFiles = [],
  isEditing = false,
  multiMode = false,
  onToggleMultiMode,
  selectedModels = [],
  onChangeSelectedModels,
  batchModels = [],
  busy,
  onBack,
  onSubmitDryRun,
}) {
  const srcPid = activeSourceSchema?.plugin_id || "";
  const canMulti = !isEditing && ["fabric", "powerbi_fabric", "powerbi"].includes(srcPid);
  // An existing batch is shown read-only: its models can't change after the projects exist.
  const lockedBatch = batchModels.length > 0;
  const effectiveMulti = (canMulti && multiMode) || lockedBatch;
  const modelCount = lockedBatch ? batchModels.length : selectedModels.length;
  const visibleSourceFields = effectiveMulti
    ? (activeSourceSchema?.source_fields || []).filter((f) => !["dataset_id", "pbix_path"].includes(f.name))
    : (activeSourceSchema?.source_fields || []);

  return (
    <div className="space-y-4">
      {(dupResult?.matches?.length > 0 || dupResult?.hidden_conflict) && (
        <div
          className={`p-3.5 rounded-lg border text-xs space-y-1.5 ${
            dupResult.has_same_target_conflict
              ? "bg-amber-950/50 border-amber-500/50 text-amber-200"
              : "bg-sky-950/40 border-sky-500/40 text-sky-200"
          }`}
        >
          <div className="font-semibold flex items-center gap-1.5">
            {dupResult.has_same_target_conflict ? (
              <AlertTriangle className="w-4 h-4 text-amber-400" />
            ) : (
              <Info className="w-4 h-4 text-sky-400" />
            )}
            {dupResult.has_same_target_conflict
              ? "Same-Target Duplicate Warning"
              : "Cross-Platform Model Notice (Safe)"}
          </div>
          {dupResult.matches.map((m) => (
            <div
              key={m.project_id}
              className="flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono break-words"
            >
              <span>• {m.message}</span>
              <Link
                to={`/projects/${m.project_id}/wizard`}
                className="px-2.5 py-0.5 rounded bg-slate-900 hover:bg-slate-800 border border-cyan-500/40 text-cyan-300 font-sans font-medium shrink-0"
              >
                Resume &ldquo;{m.project_name}&rdquo; in Wizard →
              </Link>
            </div>
          ))}
          {dupResult.hidden_conflict && (
            <div className="text-[11px]">
              • A project you are not a member of already syncs this model to the same target platform.
            </div>
          )}
        </div>
      )}

      <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4 overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-3">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-cyan-300">
              Source: {activeSourceSchema?.display_name}
            </h2>
            {canMulti && (
              <button
                type="button"
                onClick={() => onToggleMultiMode && onToggleMultiMode(!multiMode)}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-medium border transition-colors ${
                  effectiveMulti
                    ? "bg-cyan-500/15 border-cyan-500/40 text-cyan-300"
                    : "bg-slate-950 border-slate-700 text-slate-400 hover:text-slate-200"
                }`}
              >
                <Layers className="w-3 h-3" />
                Multi-Model: {effectiveMulti ? "ON" : "OFF"}
              </button>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs min-w-0">
            <KeyRound className="w-3.5 h-3.5 text-slate-400 shrink-0" />
            <select aria-label="Source account"
              value={sourceAccountId}
              onChange={(e) => onSelectSourceAccount(e.target.value)}
              className="max-w-xs truncate rounded bg-slate-950 border border-slate-700 px-2.5 py-1 text-slate-200"
            >
              <option value="">Inline / Host-Bound Credentials</option>
              {sourceAccounts.map((a) => (
                <option key={a.account_id} value={a.account_id}>
                  Saved Vault: {a.name} ({a.auth_mode})
                </option>
              ))}
            </select>
            {activeSourceSchema?.plugin_id === "fabric" && (
              <FabricDeviceLoginButton
                onAuthenticated={async (acc) => {
                  if (onAccountsChanged) await onAccountsChanged();
                  onSelectSourceAccount(acc.account_id);
                }}
              />
            )}
          </div>
        </div>
        {visibleSourceFields.length > 0 && (
          <SchemaForm
            pluginId={srcPid}
            accountId={sourceAccountId}
            fields={visibleSourceFields}
            values={sourceCfg}
            onChange={onChangeSourceCfg}
            sampleFiles={sampleFiles}
          />
        )}
      </div>

      {lockedBatch && (
        <div className="rounded-lg border border-cyan-500/30 bg-cyan-950/20 p-4 text-xs text-slate-300 space-y-1.5">
          <div className="font-semibold text-cyan-300">Multi-Model: ON ({batchModels.length} model{batchModels.length === 1 ? "" : "s"} in this batch)</div>
          {batchModels.map((m) => <div key={m}>• {m}</div>)}
          <div className="text-slate-500">Models can&apos;t be changed after the batch is created. Settings below apply to every model.</div>
        </div>
      )}

      {effectiveMulti && !lockedBatch && (
        <WizardMultiModelPicker
          sourcePluginId={srcPid}
          sourceAccountId={sourceAccountId}
          sourceCfg={sourceCfg}
          targetPluginId={activeTargetSchema?.plugin_id || ""}
          sampleFiles={sampleFiles}
          selectedModels={selectedModels}
          onChangeSelectedModels={onChangeSelectedModels}
        />
      )}

      <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4 overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-amber-300">
            Target: {activeTargetSchema?.display_name}
          </h2>
          <div className="flex flex-wrap items-center gap-2 text-xs min-w-0">
            <KeyRound className="w-3.5 h-3.5 text-slate-400 shrink-0" />
            <select aria-label="Target account"
              value={targetAccountId}
              onChange={(e) => onSelectTargetAccount(e.target.value)}
              className="max-w-xs truncate rounded bg-slate-950 border border-slate-700 px-2.5 py-1 text-slate-200"
            >
              <option value="">Inline / Host-Bound Credentials</option>
              {targetAccounts.map((a) => (
                <option key={a.account_id} value={a.account_id}>
                  Saved Vault: {a.name} ({a.auth_mode})
                </option>
              ))}
            </select>
            {activeTargetSchema?.plugin_id === "fabric" && (
              <FabricDeviceLoginButton
                onAuthenticated={async (acc) => {
                  if (onAccountsChanged) await onAccountsChanged();
                  onSelectTargetAccount(acc.account_id);
                }}
              />
            )}
            <Link to="/settings" className="text-[11px] text-cyan-400 hover:underline shrink-0">
              + Manage Accounts
            </Link>
          </div>
        </div>
        <SchemaForm
          pluginId={activeTargetSchema?.plugin_id || ""}
          accountId={targetAccountId}
          fields={activeTargetSchema?.target_fields || []}
          values={targetCfg}
          onChange={onChangeTargetCfg}
        />
      </div>

      <div className="flex justify-between">
        <button
          type="button"
          onClick={onBack}
          className="px-3.5 py-2 rounded-md bg-slate-800 text-slate-200 text-xs"
        >
          Back
        </button>
        <button
          type="button"
          disabled={busy || (effectiveMulti && modelCount === 0)}
          onClick={onSubmitDryRun}
          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-md bg-cyan-500 hover:bg-cyan-400 text-slate-950 text-xs font-semibold disabled:opacity-50"
        >
          <Sparkles className="w-3.5 h-3.5" />
          {busy
            ? "Inspecting Ontology & Target..."
            : effectiveMulti
              ? `Review Ontology & Target Pre-Check (${modelCount} Model${modelCount === 1 ? "" : "s"}) →`
              : "Review Ontology & Target Pre-Check →"}
        </button>
      </div>
    </div>
  );
}
