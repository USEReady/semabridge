import React, { useState } from "react";
import { RefreshCw, Upload, Edit3, List } from "lucide-react";
import { api } from "../lib/api";
import { isCancelled } from "../lib/requestOptions";
import { useAbortableLoad } from "../hooks/useAbortableLoad";

const CUSTOM_SENTINEL = "__semabridge_custom__";

export function SmartResourceField({
  inputId,
  pluginId,
  accountId = "",
  field,
  allFields = [],
  values = {},
  currentVal = "",
  onSelectValue,
  sampleFiles = [],
}) {
  const [options, setOptions] = useState([]);
  const [loading, setLoading] = useState(false);
  const [statusMsg, setStatusMsg] = useState("");
  const [customMode, setCustomMode] = useState(false);
  const [uploading, setUploading] = useState(false);

  const depValuesKey = (field.depends_on || []).map((k) => values[k] || "").join("|");
  const missingParent = (field.depends_on || []).some((k) => !values[k]);
  const parentLabels = (field.depends_on || [])
    .map((k) => allFields.find((f) => f.name === k)?.label || k)
    .join(", ");

  const discoveryKey = JSON.stringify([
    pluginId,
    accountId,
    field.resource_kind,
    field.default,
    depValuesKey,
    missingParent,
  ]);
  const loadOptions = useAbortableLoad(async (signal) => {
    if (!pluginId || !field.resource_kind || missingParent) {
      setOptions([]);
      return;
    }
    setLoading(true);
    setStatusMsg("");
    try {
      const parentCfg = {};
      (field.depends_on || []).forEach((k) => {
        parentCfg[k] = values[k];
      });
      const res = await api.discoverResources(pluginId, {
        resource_kind: field.resource_kind,
        account_id: accountId,
        config: parentCfg,
      }, { signal });
      const discovered = res.options || [];
      setOptions(discovered);
      setStatusMsg(res.message || "");

      if (!currentVal && discovered.length > 0) {
        const preferred =
          discovered.find((o) => o.value === field.default) || discovered[0];
        if (preferred?.value) {
          onSelectValue(preferred.value);
        }
      }
    } catch (err) {
      if (!isCancelled(err)) setStatusMsg(err.message);
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  }, discoveryKey);

  const handleUpload = async (file) => {
    if (!file) return;
    setUploading(true);
    try {
      const res = await api.uploadFile(file);
      onSelectValue(res.path);
      await loadOptions();
    } finally {
      setUploading(false);
    }
  };

  const mergedOptions = [...options];
  if (field.field_type === "file" && sampleFiles.length > 0) {
    const seen = new Set(mergedOptions.map((o) => o.value));
    sampleFiles.forEach((sf) => {
      if (!seen.has(sf)) {
        mergedOptions.push({ value: sf, label: sf.split("/").pop() || sf });
      }
    });
  }
  if (currentVal && !mergedOptions.some((o) => o.value === currentVal)) {
    mergedOptions.unshift({ value: currentVal, label: currentVal });
  }

  return (
    <div className="space-y-1.5 min-w-0 w-full">
      {!customMode ? (
        <div className="flex items-center gap-2 min-w-0 w-full">
          <select
            id={inputId}
            value={currentVal}
            disabled={missingParent}
            onChange={(e) => {
              if (e.target.value === CUSTOM_SENTINEL) {
                setCustomMode(true);
              } else {
                onSelectValue(e.target.value);
              }
            }}
            className="flex-1 min-w-0 w-full truncate rounded-md bg-slate-900 border border-slate-700 px-3 py-2 text-xs text-slate-100 focus:border-cyan-400 focus:outline-none disabled:opacity-50"
          >
            <option value="">
              {missingParent
                ? `Select ${parentLabels} first...`
                : loading
                ? `Loading ${field.label}...`
                : mergedOptions.length > 0
                ? `— Select ${field.label} (${mergedOptions.length}) —`
                : `— Select ${field.label} —`}
            </option>
            {mergedOptions.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
            {field.allow_custom !== false && (
              <option value={CUSTOM_SENTINEL}>+ Enter custom name / ID manually...</option>
            )}
          </select>

          <button
            type="button"
            onClick={() => loadOptions()}
            disabled={loading || missingParent}
            title="Refresh options from endpoint"
            aria-label={`Refresh ${field.label} options`}
            className="px-2.5 py-2 rounded-md bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-300 disabled:opacity-40 shrink-0"
          >
            <RefreshCw aria-hidden="true" className={`w-3.5 h-3.5 ${loading ? "animate-spin text-cyan-400" : ""}`} />
          </button>

          {field.field_type === "file" && (
            <label className="inline-flex items-center gap-1.5 px-3 py-2 rounded-md bg-slate-800 hover:bg-slate-700 border border-slate-700 text-xs font-medium text-slate-200 cursor-pointer shrink-0 focus-within:ring-2 focus-within:ring-cyan-400">
              <Upload className="w-3.5 h-3.5 text-cyan-400" />
              {uploading ? "Uploading..." : "Upload"}
              <input
                type="file"
                aria-label={`Upload file for ${field.label}`}
                className="sr-only"
                accept=".pbix,.bim,.json,.twb,.twbx,.tds"
                onChange={(e) => handleUpload(e.target.files?.[0])}
              />
            </label>
          )}
        </div>
      ) : (
        <div className="flex items-center gap-2 min-w-0 w-full">
          <input
            id={inputId}
            type="text"
            value={currentVal}
            onChange={(e) => onSelectValue(e.target.value)}
            placeholder={field.placeholder || `Enter ${field.label}...`}
            className="flex-1 min-w-0 w-full rounded-md bg-slate-900 border border-cyan-500/60 px-3 py-2 text-xs font-mono text-slate-100 focus:outline-none"
          />
          <button
            type="button"
            onClick={() => setCustomMode(false)}
            title="Switch back to dropdown list"
            className="inline-flex items-center gap-1 px-2.5 py-2 rounded-md bg-slate-800 hover:bg-slate-700 border border-slate-700 text-xs text-cyan-300 shrink-0"
          >
            <List className="w-3.5 h-3.5" />
            Dropdown
          </button>
        </div>
      )}

      {!customMode && statusMsg && !missingParent && !loading && (
        <div role="status" className="p-2 rounded-md bg-amber-950/40 border border-amber-500/30 text-[11px] text-amber-200 break-words flex flex-wrap items-center justify-between gap-2">
          <span className="min-w-0 flex-1">{statusMsg}</span>
          <button
            type="button"
            onClick={() => setCustomMode(true)}
            className="inline-flex items-center gap-1 text-cyan-300 hover:underline shrink-0"
          >
            <Edit3 className="w-3 h-3" />
            Type manually
          </button>
        </div>
      )}
    </div>
  );
}
