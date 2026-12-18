import React, { useState } from "react";
import { Save, Database, Shield } from "lucide-react";
import { api } from "../../lib/api";

export function PreferencesAndStorageTab({
  mode,
  runtime,
  preferences = {},
  storage = null,
  endpoints = [],
  onRefresh,
}) {
  const [form, setForm] = useState(preferences);
  const [savedMsg, setSavedMsg] = useState("");
  const [saveError, setSaveError] = useState("");
  const isAdmin = Boolean(runtime?.actor?.is_tenant_admin);

  const handleSavePrefs = async (e) => {
    e.preventDefault();
    setSaveError("");
    try {
      await api.updatePreferences(form);
      setSavedMsg("Workspace compiler & governance preferences updated.");
      await onRefresh();
    } catch (err) {
      setSavedMsg("");
      setSaveError(err.message);
    }
  };

  if (mode === "storage") {
    const counts = storage?.counts || {};
    return (
      <div className="space-y-5">
        <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Database className="w-4 h-4 text-cyan-400" />
              <h2 className="text-sm font-semibold text-slate-100">
                Control-Plane Store &amp; Snapshot Telemetry
              </h2>
            </div>
            <span className="px-2.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300 font-mono text-[11px]">
              Engine: {storage?.database_engine || "SQLite"} · Encryption:{" "}
              {storage?.encryption || "Fernet-AES128-HMAC"}
            </span>
          </div>

          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            {Object.entries(counts).map(([key, val]) => (
              <div
                key={key}
                className="p-3.5 rounded-lg border border-slate-800 bg-slate-950/70 space-y-1"
              >
                <div className="text-[11px] uppercase tracking-wider text-slate-400">
                  {key.replace(/_/g, " ")}
                </div>
                <div className="text-xl font-semibold font-mono text-cyan-300">{val}</div>
              </div>
            ))}
          </div>
        </div>
      </div>
    );
  }

  if (mode === "advanced") {
    return (
      <div className="space-y-5 text-xs">
        <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-3">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
            <Shield className="w-4 h-4 text-emerald-400" />
            Architectural Invariants &amp; Runtime Isolation
          </div>
          <ul className="space-y-1.5 text-slate-300 font-mono text-[11px]">
            <li>• Active Deployment Profile: {runtime?.profile || "local"}</li>
            <li>• Multi-Tenant Isolation: PostgreSQL Row-Level Security (RLS) + Project RBAC</li>
            <li>• Credential Isolation: Immutable RunCredentials (0 runtime os.environ mutations)</li>
            <li>• Pre-Deploy Verifier: Symbolic SQL check on PostgreSQL temporary tables (nothing kept)</li>
            <li>• Sync Topology: Strictly Bidirectional BI Layer ↔ Data Semantic Layer</li>
          </ul>
        </div>

        <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-3">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-cyan-300">
            Registered Symmetric Endpoint SPI Plugins ({endpoints.length})
          </h3>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
            {endpoints.map((ep) => (
              <div
                key={ep.plugin_id}
                className="p-3 rounded border border-slate-800 bg-slate-950/70 flex items-center justify-between"
              >
                <div>
                  <div className="font-semibold text-slate-100">{ep.display_name}</div>
                  <div className="text-[11px] font-mono text-slate-400">
                    plugin_id={ep.plugin_id} · role={ep.role.toUpperCase()}
                  </div>
                </div>
                <span className="px-2 py-0.5 rounded bg-slate-800 font-mono text-[10px] text-cyan-300">
                  extract + deploy
                </span>
              </div>
            ))}
          </div>
        </div>
      </div>
    );
  }

  return (
    <form
      onSubmit={handleSavePrefs}
      className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4 text-xs"
    >
      <h2 className="text-sm font-semibold text-slate-100">
        Compiler, Naming &amp; Governance Preferences
      </h2>

      {!isAdmin && (
        <div className="p-2.5 rounded border border-slate-800 text-amber-300">
          Only tenant administrators can change workspace preferences.
        </div>
      )}
      {saveError && (
        <div role="alert" className="p-2.5 rounded bg-rose-950/50 border border-rose-700/60 text-rose-200">
          {saveError}
        </div>
      )}
      {savedMsg && (
        <div className="p-2.5 rounded bg-emerald-950/50 border border-emerald-600/40 text-emerald-200">
          {savedMsg}
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <label className="flex items-center gap-2.5 p-3 rounded border border-slate-800 bg-slate-950/60">
          <input
            type="checkbox"
            checked={Boolean(form.auto_ontology_bootstrap)}
            onChange={(e) => setForm({ ...form, auto_ontology_bootstrap: e.target.checked })}
          />
          <div>
            <div className="font-medium text-slate-200">Auto-Ontology &amp; Synonym Bootstrap</div>
            <div className="text-[11px] text-slate-400">
              Preserve visual report aliases as NLP synonyms on SIRPresentation
            </div>
          </div>
        </label>

        <div>
          <label htmlFor="prefs-snowflake-identifier-case" className="block text-slate-300 mb-1">Snowflake Identifier Case</label>
          <select id="prefs-snowflake-identifier-case"
            value={form.snowflake_identifier_case || "UPPER"}
            onChange={(e) => setForm({ ...form, snowflake_identifier_case: e.target.value })}
            className="w-full rounded bg-slate-950 border border-slate-700 px-3 py-1.5 text-slate-100"
          >
            <option value="UPPER">UPPER_SNAKE_CASE (Recommended)</option>
            <option value="PRESERVE">Quoted Preserve Case</option>
          </select>
        </div>

        <div>
          <label htmlFor="prefs-databricks-identifier-case" className="block text-slate-300 mb-1">Databricks Identifier Case</label>
          <select id="prefs-databricks-identifier-case"
            value={form.databricks_identifier_case || "snake_case"}
            onChange={(e) => setForm({ ...form, databricks_identifier_case: e.target.value })}
            className="w-full rounded bg-slate-950 border border-slate-700 px-3 py-1.5 text-slate-100"
          >
            <option value="snake_case">lower_snake_case (Recommended)</option>
            <option value="preserve">Backtick Preserve Case</option>
          </select>
        </div>

        <div>
          <label htmlFor="prefs-default-numeric-parity-tolerance" className="block text-slate-300 mb-1">Default Numeric Parity Tolerance</label>
          <input id="prefs-default-numeric-parity-tolerance"
            type="number"
            step="0.0001"
            value={form.default_parity_tolerance ?? 0.0001}
            onChange={(e) =>
              setForm({ ...form, default_parity_tolerance: parseFloat(e.target.value) || 0.0001 })
            }
            className="w-full rounded bg-slate-950 border border-slate-700 px-3 py-1.5 font-mono text-slate-100"
          />
        </div>

        <div>
          <label htmlFor="prefs-sir-snapshot-retention-limit" className="block text-slate-300 mb-1">SIR Snapshot Retention Limit</label>
          <input id="prefs-sir-snapshot-retention-limit"
            type="number"
            value={form.snapshot_retention_limit ?? 50}
            onChange={(e) =>
              setForm({ ...form, snapshot_retention_limit: parseInt(e.target.value, 10) || 50 })
            }
            className="w-full rounded bg-slate-950 border border-slate-700 px-3 py-1.5 font-mono text-slate-100"
          />
        </div>
      </div>

      <div className="flex justify-end pt-2">
        <button
          type="submit"
          disabled={!isAdmin}
          className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-semibold disabled:opacity-50"
        >
          <Save className="w-3.5 h-3.5" />
          Save Preferences
        </button>
      </div>
    </form>
  );
}

