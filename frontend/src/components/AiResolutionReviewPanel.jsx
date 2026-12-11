import React, { useEffect, useState } from "react";
import { CheckCircle2, Pencil, RotateCcw, Save, X, Sparkles, AlertTriangle, ShieldCheck } from "lucide-react";
import { api } from "../lib/api";

export function AiResolutionReviewPanel({
  projectId,
  outcomes = [],
  provider = "",
  onOutcomesChange,
  onDryRunUpdated,
  onProceed,
}) {
  const [editingId, setEditingId] = useState(null);
  const [draftJson, setDraftJson] = useState("");
  const [busyId, setBusyId] = useState(null);
  const [rowErr, setRowErr] = useState({});

  useEffect(() => {
    const auto = outcomes.find((o) => o.autoEdit);
    if (auto && editingId !== auto.metric_id) {
      setEditingId(auto.metric_id);
      setDraftJson(JSON.stringify(auto.lifted_expr || {}, null, 2));
    }
  }, [outcomes, editingId]);

  if (!outcomes || outcomes.length === 0) return null;

  const startEdit = (item) => {
    setEditingId(item.metric_id);
    setDraftJson(JSON.stringify(item.lifted_expr || {}, null, 2));
    setRowErr((prev) => ({ ...prev, [item.metric_id]: "" }));
  };

  const handleSaveEdit = async (metricId) => {
    setBusyId(metricId);
    setRowErr((prev) => ({ ...prev, [metricId]: "" }));
    try {
      const parsed = JSON.parse(draftJson);
      const res = await api.updateAiResolvedMetric(projectId, metricId, parsed);
      const nextOutcomes = outcomes.map((o) =>
        o.metric_id === metricId
          ? { ...o, lifted: true, rendered_sql: res.rendered_sql, lifted_expr: res.lifted_expr, error: null, edited: true, approved: false }
          : o
      );
      if (onOutcomesChange) onOutcomesChange(nextOutcomes);
      if (res.dry_run && onDryRunUpdated) onDryRunUpdated(res.dry_run);
      setEditingId(null);
    } catch (err) {
      setRowErr((prev) => ({ ...prev, [metricId]: err.message || "Invalid JSON or DuckDB verification failed." }));
    } finally {
      setBusyId(null);
    }
  };

  const handleRevert = async (metricId) => {
    setBusyId(metricId);
    setRowErr((prev) => ({ ...prev, [metricId]: "" }));
    try {
      const res = await api.revertAiResolvedMetric(projectId, metricId);
      const nextOutcomes = outcomes.filter((o) => o.metric_id !== metricId);
      if (onOutcomesChange) onOutcomesChange(nextOutcomes);
      if (res.dry_run && onDryRunUpdated) onDryRunUpdated(res.dry_run);
    } catch (err) {
      setRowErr((prev) => ({ ...prev, [metricId]: err.message || "Failed to revert metric." }));
    } finally {
      setBusyId(null);
    }
  };

  const handleApprove = async (metricId) => {
    setBusyId(metricId);
    setRowErr((prev) => ({ ...prev, [metricId]: "" }));
    try {
      await api.approveAiResolvedMetric(projectId, metricId);
      const nextOutcomes = outcomes.map((o) => (o.metric_id === metricId ? { ...o, approved: true } : o));
      if (onOutcomesChange) onOutcomesChange(nextOutcomes);
    } catch (err) {
      setRowErr((prev) => ({ ...prev, [metricId]: err.message || "Failed to approve metric." }));
    } finally {
      setBusyId(null);
    }
  };

  const liftedCount = outcomes.filter((o) => o.lifted).length;

  return (
    <div
      className="rounded-lg border p-4 space-y-3 text-xs"
      style={{
        borderColor: "var(--border-focus)",
        backgroundColor: "var(--bg-surface)",
      }}
    >
      <div
        className="flex flex-wrap items-center justify-between gap-2 border-b pb-2.5"
        style={{ borderColor: "var(--border-main)" }}
      >
        <div className="flex items-center gap-2">
          <Sparkles className="w-4 h-4" style={{ color: "var(--accent-primary)" }} />
          <span className="font-semibold" style={{ color: "var(--text-primary)" }}>
            AI Resolution Changes — Review, Edit, or Proceed ({liftedCount}/{outcomes.length} verified)
          </span>
          {provider && (
            <span
              className="px-2 py-0.5 rounded font-mono text-[10px] font-medium border"
              style={{
                backgroundColor: "var(--accent-faint)",
                color: "var(--accent-primary)",
                borderColor: "var(--border-focus)",
              }}
            >
              {provider}
            </span>
          )}
        </div>
        <div className="flex items-center gap-2">
          {onProceed && (
            <button
              type="button"
              onClick={onProceed}
              className="px-3 py-1 rounded bg-emerald-600 hover:bg-emerald-500 text-white font-semibold text-[11px]"
            >
              Accept &amp; Proceed →
            </button>
          )}
          <button
            type="button"
            onClick={() => onOutcomesChange && onOutcomesChange([])}
            className="p-1 rounded hover:opacity-80"
            style={{ color: "var(--text-secondary)" }}
            title="Dismiss review panel"
            aria-label="Dismiss review panel"
          >
            <X className="w-3.5 h-3.5" aria-hidden="true" />
          </button>
        </div>
      </div>

      <div className="space-y-2.5">
        {outcomes.some((o) => o.transport_error) && (
          <div role="alert" className="p-2.5 rounded bg-amber-950/40 border border-amber-600/40 text-xs text-amber-200">
            AI provider unreachable: {outcomes.find((o) => o.transport_error)?.error}
          </div>
        )}
        {outcomes.map((o) => {
          const isEditing = editingId === o.metric_id;
          const isBusy = busyId === o.metric_id;
          const pendingApproval = o.lifted && o.approved !== true;
          return (
            <div key={o.metric_id} className="rounded-md border border-slate-800 bg-slate-950/80 p-3 space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  {o.lifted ? (
                    <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400 shrink-0" />
                  ) : (
                    <AlertTriangle className="w-3.5 h-3.5 text-rose-400 shrink-0" />
                  )}
                  <span className="font-semibold text-slate-100">{o.source_name || o.metric_id}</span>
                  <span
                    className={`px-1.5 py-0.5 rounded font-mono text-[10px] ${
                      o.lifted
                        ? "bg-emerald-500/15 text-emerald-300"
                        : o.transport_error
                        ? "bg-amber-500/15 text-amber-300"
                        : "bg-rose-500/15 text-rose-300"
                    }`}
                  >
                    {o.lifted ? (o.edited ? "Edited · DuckDB Verified" : "AI Resolved · DuckDB Verified") : o.transport_error ? "Not attempted" : "Could not lift"}
                  </span>
                  {o.lifted && (
                    <span
                      className={`px-1.5 py-0.5 rounded font-mono text-[10px] ${
                        pendingApproval ? "bg-amber-500/15 text-amber-300" : "bg-emerald-500/15 text-emerald-300"
                      }`}
                    >
                      {pendingApproval ? "Pending approval" : "Approved"}
                    </span>
                  )}
                </div>
                {o.lifted && projectId && (
                  <div className="flex items-center gap-1.5">
                    {pendingApproval && (
                      <button
                        type="button"
                        disabled={isBusy || isEditing}
                        onClick={() => handleApprove(o.metric_id)}
                        className="inline-flex items-center gap-1 px-2 py-1 rounded bg-emerald-600 hover:bg-emerald-500 text-white text-[10px] disabled:opacity-50"
                      >
                        <ShieldCheck className="w-3 h-3" aria-hidden="true" />
                        Approve
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => (isEditing ? setEditingId(null) : startEdit(o))}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-cyan-300 text-[10px]"
                    >
                      <Pencil className="w-3 h-3" />
                      {isEditing ? "Cancel Edit" : "Edit SIR"}
                    </button>
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => handleRevert(o.metric_id)}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded bg-slate-800 hover:bg-rose-950 text-rose-300 text-[10px]"
                    >
                      <RotateCcw className="w-3 h-3" />
                      Revert / Drop
                    </button>
                  </div>
                )}
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5 font-mono text-[11px]">
                <div className="p-2 rounded bg-slate-900/90 border border-slate-800 space-y-1">
                  <div className="text-[10px] font-sans uppercase tracking-wider text-rose-300">
                    Before (Original Formula)
                  </div>
                  <div className="text-slate-300 break-words">{o.source_formula || "—"}</div>
                  {o.compiler_error && <div className="text-[10px] text-slate-500">Error: {o.compiler_error}</div>}
                </div>

                <div className="p-2 rounded bg-slate-900/90 border border-slate-800 space-y-1">
                  <div className="text-[10px] font-sans uppercase tracking-wider text-emerald-300">
                    After (Verified Target SQL)
                  </div>
                  {o.lifted ? (
                    <div className="text-emerald-300 break-words">{o.rendered_sql || "Verified SIR MetricExpr"}</div>
                  ) : o.transport_error ? (
                    <div className="text-amber-300 break-words">Not attempted (AI provider unreachable).</div>
                  ) : (
                    <div className="text-rose-300 break-words">{o.error || "Rejected by DuckDB verifier."}</div>
                  )}
                </div>
              </div>

              {isEditing && (
                <div className="space-y-2 pt-1">
                  <div className="text-[10px] text-slate-400">
                    Edit SIR <span className="font-mono">MetricExpr</span> JSON (validated by Pydantic + 50ms DuckDB check on save):
                  </div>
                  <textarea
                    aria-label={`SIR MetricExpr JSON for ${o.source_name || o.metric_id}`}
                    rows={6}
                    value={draftJson}
                    onChange={(e) => setDraftJson(e.target.value)}
                    className="w-full rounded bg-slate-900 border border-cyan-500/40 p-2 font-mono text-[11px] text-slate-100 focus:outline-none"
                  />
                  <div className="flex justify-end gap-2">
                    <button
                      type="button"
                      onClick={() => setEditingId(null)}
                      className="px-2.5 py-1 rounded bg-slate-800 text-slate-300 text-[11px]"
                    >
                      Cancel
                    </button>
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => handleSaveEdit(o.metric_id)}
                      className="inline-flex items-center gap-1 px-3 py-1 rounded bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-semibold text-[11px]"
                    >
                      <Save className="w-3 h-3" />
                      {isBusy ? "Verifying..." : "Validate & Save"}
                    </button>
                  </div>
                </div>
              )}

              {rowErr[o.metric_id] && (
                <div role="alert" className="p-2 rounded bg-rose-950/50 border border-rose-700/50 text-rose-200 font-mono text-[11px]">
                  {rowErr[o.metric_id]}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

