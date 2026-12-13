import React, { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Database,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  Table2,
} from "lucide-react";
import { api } from "../lib/api";
import { PowerQuerySqlBody } from "../components/PowerQuerySqlBody";
import { useAbortableLoad } from "../hooks/useAbortableLoad";
import { isCancelled } from "../lib/requestOptions";

export function PowerQueryStudioPage({ activeProjectId, projects = [] }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [drafts, setDrafts] = useState({});
  const [modes, setModes] = useState({});
  const [notes, setNotes] = useState({});
  const [busyKey, setBusyKey] = useState("");
  const [dryRunning, setDryRunning] = useState(false);

  const load = useAbortableLoad(async (signal) => {
    if (!activeProjectId) { setData(null); return; }
    setLoading(true);
    setError("");
    try {
      const res = await api.listPowerQueryTables(activeProjectId, { signal });
      setData(res);
      const nextDrafts = {}, nextModes = {}, nextNotes = {};
      (res.tables || []).forEach((t) => {
        nextDrafts[t.table_id] = t.generated_sql || "";
        nextModes[t.table_id] = t.materialization_mode || "view";
        nextNotes[t.table_id] = t.notes || "";
      });
      setDrafts(nextDrafts);
      setModes(nextModes);
      setNotes(nextNotes);
    } catch (err) {
      if (!isCancelled(err)) setError(err?.message || "Failed to inspect Power Query transforms.");
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  }, activeProjectId);

  const handleTranspile = async (tableId) => {
    setBusyKey(`transpile:${tableId}`);
    setError("");
    setNotice("");
    try {
      const mode = modes[tableId] || "view";
      const res = await api.transpilePowerQuery(activeProjectId, tableId, mode);
      setDrafts((prev) => ({ ...prev, [tableId]: res.sql || "" }));
      setNotes((prev) => ({ ...prev, [tableId]: res.notes || "" }));
      setNotice(`Generated ${res.target_dialect} ${mode.toUpperCase()} SELECT body for '${tableId}' via ${res.provider}.`);
    } catch (err) {
      setError(err?.message || `Failed to transpile '${tableId}'.`);
    } finally {
      setBusyKey("");
    }
  };

  const handleMaterialize = async (tableId) => {
    const sql = (drafts[tableId] || "").trim();
    if (!sql) {
      setError(`Generate or enter the SELECT body for '${tableId}' first.`);
      return;
    }
    setBusyKey(`materialize:${tableId}`);
    setError("");
    setNotice("");
    try {
      const mode = modes[tableId] || "view";
      const res = await api.materializePowerQuery(activeProjectId, tableId, sql, mode);
      setNotice(`Materialized ${res.target_fqn} on target warehouse and unblocked metrics over '${tableId}'.`);
      await load();
    } catch (err) {
      setError(err?.message || `Materialization failed for '${tableId}'.`);
    } finally {
      setBusyKey("");
    }
  };

  const handleToggleMark = async (tableId, materialized) => {
    setBusyKey(`mark:${tableId}`);
    setError("");
    setNotice("");
    try {
      await api.markPowerQueryMaterialized(activeProjectId, tableId, materialized);
      setNotice(
        materialized
          ? `Marked '${tableId}' as already materialized in the target warehouse. Metrics over it are now unblocked.`
          : `Reverted '${tableId}' to blocked until materialized.`
      );
      await load();
    } catch (err) {
      setError(err?.message || `Could not update status for '${tableId}'.`);
    } finally {
      setBusyKey("");
    }
  };

  const handleRerunDryRun = async () => {
    if (!activeProjectId) return;
    setDryRunning(true);
    setError("");
    setNotice("");
    try {
      const res = await api.triggerRun({ project_id: activeProjectId, run_kind: "dry_run" });
      setNotice(
        `Dry-Run completed (${res.status || "ok"}) — ${res.deployable_metrics ?? "?"} deployable metrics.`
      );
    } catch (err) {
      setError(err?.message || "Dry-Run failed.");
    } finally {
      setDryRunning(false);
    }
  };

  const tables = data?.tables || [];
  const blockedCount = tables.filter((t) => !t.is_materialized).length;
  const targetLabel = (data?.target_plugin || "").toUpperCase();

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold" style={{ color: "var(--text-primary)" }}>
            Power Query Materializer Studio
          </h1>
          <p className="text-xs mt-1" style={{ color: "var(--text-secondary)" }}>
            Automatically transpile Power Query M transformations into target Databricks or Snowflake views/tables,
            materialize them live, or mark tables already built in your warehouse to unblock blocked metrics.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={load}
            disabled={loading || !activeProjectId}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border disabled:opacity-50"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-main)",
              color: "var(--text-primary)",
            }}
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </button>
          <button
            type="button"
            onClick={handleRerunDryRun}
            disabled={dryRunning || !activeProjectId}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold text-white disabled:opacity-50"
            style={{ backgroundColor: "var(--accent-primary)" }}
          >
            <Play className="w-3.5 h-3.5" />
            {dryRunning ? "Running Dry-Run..." : "Re-run Dry-Run"}
          </button>
        </div>
      </div>

      {!activeProjectId && (
        <div
          className="rounded-xl border p-6 text-xs"
          style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-main)", color: "var(--text-secondary)" }}
        >
          {projects.length === 0
            ? "Create a sync project first to inspect Power Query transformations."
            : "Select an active project in the top bar to inspect its Power Query M tables."}
        </div>
      )}

      {error && (
        <div role="alert" className="rounded-lg border px-3.5 py-2.5 text-xs font-medium"
          style={{ backgroundColor: "var(--color-error-bg)", borderColor: "var(--color-error)", color: "var(--color-error)" }}>
          {error}
        </div>
      )}
      {notice && (
        <div className="rounded-lg border px-3.5 py-2.5 text-xs font-medium"
          style={{ backgroundColor: "var(--color-success-bg)", borderColor: "var(--color-success)", color: "var(--color-success)" }}>
          {notice}
        </div>
      )}

      {activeProjectId && data && (
        <>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            {[
              { label: "Target Warehouse", value: targetLabel || "Unknown", icon: Database },
              { label: "Power Query Tables", value: `${tables.length} detected · ${tables.length - blockedCount} unblocked` },
              {
                label: "Remaining Blocked",
                value: `${blockedCount} table${blockedCount === 1 ? "" : "s"}`,
                color: blockedCount > 0 ? "var(--color-warning)" : "var(--color-success)",
              },
            ].map((card) => (
              <div
                key={card.label}
                className="rounded-xl border p-3.5"
                style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-main)" }}
              >
                <div className="text-[11px] uppercase tracking-wider" style={{ color: "var(--text-tertiary)" }}>
                  {card.label}
                </div>
                <div
                  className="mt-1 flex items-center gap-2 text-sm font-semibold"
                  style={{ color: card.color || "var(--text-primary)" }}
                >
                  {card.icon && <card.icon className="w-4 h-4" style={{ color: "var(--accent-primary)" }} />}
                  {card.value}
                </div>
              </div>
            ))}
          </div>

          {tables.length === 0 ? (
            <div
              className="rounded-xl border p-6 flex items-center gap-3 text-xs"
              style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-main)", color: "var(--text-secondary)" }}
            >
              <CheckCircle2 className="w-5 h-5 shrink-0" style={{ color: "var(--color-success)" }} />
              <span>
                No unmigrated Power Query M transformations detected in <strong>{data.project_name}</strong>.
                All tables read cleanly from the warehouse.
              </span>
            </div>
          ) : (
            <div className="space-y-4">
              {tables.map((t) => {
                const mode = modes[t.table_id] || "view";
                const isBusy = busyKey.endsWith(`:${t.table_id}`);
                return (
                  <div
                    key={t.table_id}
                    className="rounded-xl border p-4 space-y-3"
                    style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-main)" }}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2 border-b pb-3" style={{ borderColor: "var(--border-main)" }}>
                      <div className="flex flex-wrap items-center gap-2">
                        <Table2 className="w-4 h-4" style={{ color: "var(--accent-primary)" }} />
                        <span className="font-semibold text-sm" style={{ color: "var(--text-primary)" }}>
                          {t.source_name}
                        </span>
                        <span className="font-mono text-[11px]" style={{ color: "var(--text-secondary)" }}>
                          → {t.target_fqn}
                        </span>
                        <span
                          className="px-2 py-0.5 rounded-full text-[10px] font-semibold"
                          style={{
                            backgroundColor: t.is_materialized ? "var(--color-success-bg)" : "var(--color-warning-bg)",
                            color: t.is_materialized ? "var(--color-success)" : "var(--color-warning)",
                          }}
                        >
                          {t.status === "materialized"
                            ? "Materialized in Warehouse"
                            : t.status === "marked_materialized"
                            ? "Marked Materialized"
                            : "Blocked"}
                        </span>
                        <span className="text-[11px]" style={{ color: "var(--text-tertiary)" }}>
                          {t.expected_columns.length} cols ·{" "}
                          {typeof t.recovers_alone === "number"
                            ? `recovers ${t.recovers_alone} alone (${t.blocks ?? 0} blocked)`
                            : `${t.affected_metrics_count} metric(s)`}
                        </span>
                        {!t.is_materialized && (t.recovers_alone ?? 0) > 0 && tables[0]?.table_id === t.table_id && (
                          <span
                            className="px-2 py-0.5 rounded-full text-[10px] font-semibold"
                            style={{ backgroundColor: "var(--accent-faint)", color: "var(--accent-primary)" }}
                          >
                            Start here
                          </span>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center gap-2">
                        <select
                          aria-label={`Materialization mode for ${t.source_name}`}
                          value={mode}
                          onChange={(e) => setModes((prev) => ({ ...prev, [t.table_id]: e.target.value }))}
                          className="rounded-md border px-2 py-1 text-xs"
                          style={{
                            backgroundColor: "var(--bg-input)",
                            borderColor: "var(--border-main)",
                            color: "var(--text-primary)",
                          }}
                        >
                          <option value="view">CREATE OR REPLACE VIEW</option>
                          <option value="table">CREATE OR REPLACE TABLE</option>
                        </select>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => handleTranspile(t.table_id)}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-xs font-semibold text-white disabled:opacity-50"
                          style={{ backgroundColor: "var(--accent-primary)" }}
                        >
                          <Sparkles className="w-3.5 h-3.5" />
                          {busyKey === `transpile:${t.table_id}` ? "Generating..." : "Generate Target SQL (AI)"}
                        </button>
                        {data.can_execute_sql && (
                          <button
                            type="button"
                            disabled={isBusy || !(drafts[t.table_id] || "").trim()}
                            onClick={() => handleMaterialize(t.table_id)}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white disabled:opacity-50"
                          >
                            <Database className="w-3.5 h-3.5" />
                            {busyKey === `materialize:${t.table_id}` ? "Deploying..." : `Materialize to ${targetLabel}`}
                          </button>
                        )}
                        {t.is_materialized ? (
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => handleToggleMark(t.table_id, false)}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-xs font-medium border disabled:opacity-50"
                            style={{
                              backgroundColor: "var(--bg-button)",
                              borderColor: "var(--border-main)",
                              color: "var(--text-secondary)",
                            }}
                          >
                            <RotateCcw className="w-3 h-3" />
                            Revert to Blocked
                          </button>
                        ) : (
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => handleToggleMark(t.table_id, true)}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-xs font-medium border disabled:opacity-50"
                            style={{
                              backgroundColor: "var(--bg-button)",
                              borderColor: "var(--border-main)",
                              color: "var(--text-primary)",
                            }}
                          >
                            <ShieldCheck className="w-3.5 h-3.5" style={{ color: "var(--color-success)" }} />
                            Mark Already Materialized
                          </button>
                        )}
                      </div>
                    </div>

                    <div className="flex items-start gap-2 text-xs" style={{ color: "var(--text-secondary)" }}>
                      <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5" style={{ color: "var(--color-warning)" }} />
                      <span>{t.steps_summary}</span>
                    </div>

                    <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
                      <div className="space-y-1">
                        <div className="text-[11px] font-semibold uppercase tracking-wider" style={{ color: "var(--text-tertiary)" }}>
                          Source Power Query M Script
                        </div>
                        <pre className="rounded-lg border p-3 font-mono text-[11px] overflow-auto max-h-64 whitespace-pre-wrap"
                          style={{ backgroundColor: "var(--bg-app)", borderColor: "var(--border-main)", color: "var(--text-primary)" }}>
                          {t.m_expression || "// No raw M expression recorded"}
                        </pre>
                      </div>
                      <div className="space-y-1">
                        <div className="text-[11px] font-semibold uppercase tracking-wider" style={{ color: "var(--text-tertiary)" }}>
                          Target {targetLabel} SQL ({mode.toUpperCase()}) — SELECT body editable
                        </div>
                        <PowerQuerySqlBody table={t} mode={mode} rows={10} value={drafts[t.table_id] || ""}
                          onChange={(v) => setDrafts((prev) => ({ ...prev, [t.table_id]: v }))} />
                        {notes[t.table_id] && (
                          <div className="text-[11px]" style={{ color: "var(--text-secondary)" }}>AI notes: {notes[t.table_id]}</div>
                        )}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </>
      )}
    </div>
  );
}
