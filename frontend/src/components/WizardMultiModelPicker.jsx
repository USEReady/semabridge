import React, { useState } from "react";
import { Layers, RefreshCw } from "lucide-react";
import { api } from "../lib/api";
import { isCancelled } from "../lib/requestOptions";
import { multiModelScope } from "../lib/wizardBatch";
import { useAbortableLoad } from "../hooks/useAbortableLoad";

const EMPTY_DISCOVERY = { key: "", models: [], message: "", syncedKeys: new Set() };

function collectSyncedKeys(projects, targetPluginId) {
  const keys = new Set();
  (projects || []).forEach((p) => {
    if (targetPluginId && p.target_plugin !== targetPluginId) return;
    const sc = p.source_config || {};
    [p.source_model_key, sc.dataset_id, sc.pbix_path, p.name].forEach((k) => {
      if (k) keys.add(String(k).trim().toLowerCase());
    });
  });
  return keys;
}

export function WizardMultiModelPicker({
  sourcePluginId,
  sourceAccountId,
  sourceCfg,
  targetPluginId,
  sampleFiles = [],
  selectedModels = [],
  onChangeSelectedModels,
}) {
  const [discovery, setDiscovery] = useState(EMPTY_DISCOVERY);
  const [hideSynced, setHideSynced] = useState(true);
  const [query, setQuery] = useState("");

  const isFabric = sourcePluginId === "fabric" || sourcePluginId === "powerbi_fabric";
  const isPowerBi = sourcePluginId === "powerbi";
  const scope = multiModelScope(sourcePluginId, sourceCfg);
  const supported = Boolean(scope);
  const discoveryKey = supported
    ? JSON.stringify([scope, sourceAccountId, targetPluginId, isPowerBi ? sampleFiles : []])
    : "";

  useAbortableLoad(async (signal) => {
    if (!discoveryKey) return;
    const kind = isFabric ? "semantic_models" : "local_models";
    const cfg = isFabric ? { workspace_id: sourceCfg.workspace_id } : {};
    try {
      const [res, existingProjs] = await Promise.all([
        api.discoverResources(
          sourcePluginId,
          { resource_kind: kind, account_id: sourceAccountId, config: cfg },
          { signal }
        ),
        api.listProjects({ signal }).catch((err) => {
          if (isCancelled(err)) throw err;
          return [];
        }),
      ]);
      const opts = [...(res?.options || [])];
      if (isPowerBi && sampleFiles.length > 0) {
        const seen = new Set(opts.map((o) => o.value));
        sampleFiles.forEach((sf) => {
          if (!seen.has(sf)) opts.push({ value: sf, label: sf.split("/").pop() || sf });
        });
      }
      setDiscovery({
        key: discoveryKey,
        models: opts,
        message: res?.message || "",
        syncedKeys: collectSyncedKeys(existingProjs, targetPluginId),
      });
    } catch (err) {
      if (!isCancelled(err)) setDiscovery({ ...EMPTY_DISCOVERY, key: discoveryKey });
    }
  }, discoveryKey);

  const loading = discovery.key !== discoveryKey;
  const { models, message: discoverMsg, syncedKeys } = loading ? EMPTY_DISCOVERY : discovery;

  if (!supported) return null;

  const isAlreadySynced = (m) =>
    syncedKeys.has(String(m.value || "").trim().toLowerCase()) ||
    syncedKeys.has(String(m.label || "").trim().toLowerCase());

  const syncedCount = models.filter(isAlreadySynced).length;
  const unsyncedCount = models.length - syncedCount;
  const q = query.trim().toLowerCase();
  const visible = models.filter((m) => {
    if (hideSynced && isAlreadySynced(m)) return false;
    if (q && !(m.label || m.value).toLowerCase().includes(q)) return false;
    return true;
  });

  const selectedSet = new Set(selectedModels.map((m) => m.value));

  const toggle = (m) => {
    if (selectedSet.has(m.value)) {
      onChangeSelectedModels(selectedModels.filter((x) => x.value !== m.value));
    } else {
      onChangeSelectedModels([...selectedModels, { value: m.value, label: m.label || m.value }]);
    }
  };

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/40 p-4 space-y-3 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 font-semibold text-slate-200">
          <Layers className="w-4 h-4 text-cyan-400" />
          Select Models ({unsyncedCount} unsynced{syncedCount > 0 ? ` · ${syncedCount} already synced` : ""} · {selectedModels.length} selected)
          {loading && <RefreshCw className="w-3.5 h-3.5 animate-spin text-slate-400" />}
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          {syncedCount > 0 && (
            <label className="inline-flex items-center gap-1.5 text-slate-300 cursor-pointer select-none">
              <input type="checkbox" checked={hideSynced} onChange={(e) => setHideSynced(e.target.checked)} />
              <span>Hide already synced ({syncedCount})</span>
            </label>
          )}
          <input aria-label="Filter models"
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Filter models…"
            className="rounded px-2.5 py-1 text-xs bg-slate-950 border border-slate-700 text-slate-200 w-40"
          />
          <button
            type="button"
            onClick={() => onChangeSelectedModels(visible.filter((m) => !isAlreadySynced(m)).map((m) => ({ value: m.value, label: m.label || m.value })))}
            className="text-cyan-300 hover:underline"
          >
            Select All
          </button>
          <button type="button" onClick={() => onChangeSelectedModels([])} className="text-slate-400 hover:underline">
            Clear
          </button>
        </div>
      </div>

      {discoverMsg && (
        <div className="p-2.5 rounded-lg bg-amber-500/10 border border-amber-500/30 text-amber-300 text-[11px]">
          {discoverMsg}
        </div>
      )}

      {visible.length === 0 ? (
        <div className="p-3 rounded-lg bg-slate-950/60 border border-slate-800 text-slate-400 text-center">
          {discoverMsg
            ? "Sign in with Microsoft above to load all unsynced models from this Fabric workspace."
            : `All discovered models in this source are already synced to ${targetPluginId.toUpperCase()}.`}
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2 max-h-56 overflow-y-auto pr-1">
          {visible.map((m) => {
            const already = isAlreadySynced(m);
            const checked = selectedSet.has(m.value);
            return (
              <label
                key={m.value}
                className={`flex items-center justify-between gap-2 px-2.5 py-2 rounded-lg border transition-colors ${
                  already
                    ? "border-slate-800 bg-slate-950/40 opacity-60 cursor-not-allowed"
                    : checked
                      ? "border-cyan-500/40 bg-cyan-500/10 cursor-pointer"
                      : "border-slate-800 bg-slate-950/60 cursor-pointer"
                }`}
              >
                <span className="flex items-center gap-2 min-w-0">
                  <input type="checkbox" disabled={already} checked={checked} onChange={() => toggle(m)} />
                  <span className="truncate text-slate-200">{m.label || m.value}</span>
                </span>
                {already && (
                  <span className="px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300 text-[10px] font-medium shrink-0">
                    Synced
                  </span>
                )}
              </label>
            );
          })}
        </div>
      )}
    </div>
  );
}
