import React, { useCallback, useEffect, useState } from "react";
import { Database, Layers, Loader2, RotateCcw, ShieldCheck, Sparkles, X } from "lucide-react";
import { api } from "../lib/api";

export function PowerQueryDrawerModal({ projectId, initialTableId = "", onClose, onChanged }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [drafts, setDrafts] = useState({});
  const [modes, setModes] = useState({});
  const [busyKey, setBusyKey] = useState("");

  const load = useCallback(async () => {
    if (!projectId) return;
    setLoading(true);
    setError("");
    try {
      const res = await api.listPowerQueryTables(projectId);
      setData(res);
      const nextDrafts = {}, nextModes = {};
      (res.tables || []).forEach((t) => {
        nextDrafts[t.table_id] = t.generated_sql || "";
        nextModes[t.table_id] = t.materialization_mode || "view";
      });
      setDrafts(nextDrafts);
      setModes(nextModes);
    } catch (err) {
      setError(err?.message || "Failed to load Power Query tables.");
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    let cancelled = false;
    Promise.resolve().then(() => {
      if (!cancelled) void load();
    });
    return () => { cancelled = true; };
  }, [load]);

  const handleTranspile = async (tableId) => {
    setBusyKey(`transpile:${tableId}`);
    setError("");
    setNotice("");
    try {
      const mode = modes[tableId] || "view";
      const res = await api.transpilePowerQuery(projectId, tableId, mode);
      setDrafts((prev) => ({ ...prev, [tableId]: res.sql || "" }));
      setNotice(`Generated ${res.target_dialect} ${mode.toUpperCase()} DDL for '${tableId}'.`);
    } catch (err) {
      setError(err?.message || "Failed to generate SQL.");
    } finally {
      setBusyKey("");
    }
  };

  const handleMaterialize = async (tableId) => {
    const sql = (drafts[tableId] || "").trim();
    if (!sql) { setError("Generate or enter CREATE OR REPLACE VIEW/TABLE SQL first."); return; }
    setBusyKey(`materialize:${tableId}`);
    setError("");
    setNotice("");
    try {
      const res = await api.materializePowerQuery(projectId, tableId, sql, modes[tableId] || "view");
      setNotice(`Materialized ${res.target_fqn} and unblocked metrics over '${tableId}'.`);
      await load();
      if (onChanged) onChanged();
    } catch (err) {
      setError(err?.message || "Materialization failed.");
    } finally {
      setBusyKey("");
    }
  };

  const handleMark = async (tableId, materialized) => {
    setBusyKey(`mark:${tableId}`);
    setError("");
    setNotice("");
    try {
      await api.markPowerQueryMaterialized(projectId, tableId, materialized);
      setNotice(materialized ? `Marked '${tableId}' as already materialized.` : `Reverted '${tableId}' to blocked.`);
      await load();
      if (onChanged) onChanged();
    } catch (err) {
      setError(err?.message || "Could not update status.");
    } finally {
      setBusyKey("");
    }
  };

  const tables = (data?.tables || []).slice().sort((a, b) =>
    a.table_id === initialTableId ? -1 : b.table_id === initialTableId ? 1 : 0
  );
  const targetLabel = (data?.target_plugin || "").toUpperCase();

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-end bg-black/50 backdrop-blur-[1px]">
      <div
        role="dialog"
        aria-label="Power Query Materializer"
        className="w-full max-w-3xl h-full overflow-y-auto p-5 space-y-4 border-l shadow-2xl"
        style={{ backgroundColor: "var(--bg-app)", borderColor: "var(--border-main)", color: "var(--text-primary)" }}
      >
        <div className="flex items-center justify-between gap-2 border-b pb-3" style={{ borderColor: "var(--border-main)" }}>
          <div className="flex items-center gap-2">
            <Layers className="w-4 h-4" style={{ color: "var(--accent-primary)" }} />
            <h2 className="text-sm font-bold">Power Query Materializer ({targetLabel || "Target"})</h2>
          </div>
          <button type="button" onClick={onClose} aria-label="Close Power Query Materializer" className="p-1 rounded hover:opacity-80">
            <X className="w-4 h-4" />
          </button>
        </div>

        {error && (
          <div role="alert" className="rounded-lg border px-3 py-2 text-xs font-medium"
            style={{ backgroundColor: "var(--color-error-bg)", borderColor: "var(--color-error)", color: "var(--color-error)" }}>
            {error}
          </div>
        )}
        {notice && (
          <div className="rounded-lg border px-3 py-2 text-xs font-medium"
            style={{ backgroundColor: "var(--color-success-bg)", borderColor: "var(--color-success)", color: "var(--color-success)" }}>
            {notice}
          </div>
        )}

        {loading ? (
          <div className="flex items-center gap-2 text-xs py-8 justify-center" style={{ color: "var(--text-secondary)" }}>
            <Loader2 className="w-4 h-4 animate-spin" /> Inspecting Power Query M scripts...
          </div>
        ) : tables.length === 0 ? (
          <div className="text-xs py-6 text-center" style={{ color: "var(--text-secondary)" }}>
            No Power Query M transforms detected for this project.
          </div>
        ) : (
          <div className="space-y-4">
            {tables.map((t) => {
              const mode = modes[t.table_id] || "view";
              const isBusy = busyKey.endsWith(`:${t.table_id}`);
              return (
                <div key={t.table_id} className="rounded-xl border p-4 space-y-3"
                  style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-main)" }}>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <div className="font-semibold text-xs">{t.source_name} <span className="font-mono font-normal" style={{ color: "var(--text-secondary)" }}>→ {t.target_fqn}</span></div>
                      <div className="text-[11px]" style={{ color: "var(--text-secondary)" }}>{t.affected_metrics_count} metric(s) · {t.expected_columns.length} cols</div>
                    </div>
                    <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold"
                      style={{
                        backgroundColor: t.is_materialized ? "var(--color-success-bg)" : "var(--color-warning-bg)",
                        color: t.is_materialized ? "var(--color-success)" : "var(--color-warning)",
                      }}>
                      {t.is_materialized ? "Unblocked / Materialized" : "Blocked"}
                    </span>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <select value={mode} onChange={(e) => setModes((p) => ({ ...p, [t.table_id]: e.target.value }))}
                      aria-label={`Mode for ${t.source_name}`}
                      className="rounded border px-2 py-1 text-xs"
                      style={{ backgroundColor: "var(--bg-input)", borderColor: "var(--border-main)", color: "var(--text-primary)" }}>
                      <option value="view">VIEW</option>
                      <option value="table">TABLE</option>
                    </select>
                    <button type="button" disabled={isBusy} onClick={() => handleTranspile(t.table_id)}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs font-semibold text-white disabled:opacity-50"
                      style={{ backgroundColor: "var(--accent-primary)" }}>
                      <Sparkles className="w-3 h-3" />
                      {busyKey === `transpile:${t.table_id}` ? "Generating..." : "Generate SQL (AI)"}
                    </button>
                    {data?.can_execute_sql && (
                      <button type="button" disabled={isBusy || !(drafts[t.table_id] || "").trim()} onClick={() => handleMaterialize(t.table_id)}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white disabled:opacity-50">
                        <Database className="w-3 h-3" />
                        {busyKey === `materialize:${t.table_id}` ? "Deploying..." : `Materialize to ${targetLabel}`}
                      </button>
                    )}
                    <button type="button" disabled={isBusy} onClick={() => handleMark(t.table_id, !t.is_materialized)}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs font-medium border disabled:opacity-50"
                      style={{ backgroundColor: "var(--bg-button)", borderColor: "var(--border-main)", color: "var(--text-primary)" }}>
                      {t.is_materialized ? <RotateCcw className="w-3 h-3" /> : <ShieldCheck className="w-3 h-3" style={{ color: "var(--color-success)" }} />}
                      {t.is_materialized ? "Revert to Blocked" : "Already Materialized"}
                    </button>
                  </div>

                  <textarea aria-label={`SQL for ${t.source_name}`} rows={7} value={drafts[t.table_id] || ""}
                    onChange={(e) => setDrafts((p) => ({ ...p, [t.table_id]: e.target.value }))}
                    placeholder={`Click "Generate SQL (AI)" or write CREATE OR REPLACE ${mode.toUpperCase()} ${t.target_fqn} AS SELECT ...`}
                    className="w-full rounded-lg border p-2.5 font-mono text-[11px] focus:outline-none"
                    style={{ backgroundColor: "var(--bg-input)", borderColor: "var(--border-main)", color: "var(--text-primary)" }} />
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

