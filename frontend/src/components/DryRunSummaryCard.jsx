import React, { useState } from "react";
import { Link } from "react-router-dom";
import { Sparkles, Loader2, Pencil } from "lucide-react";
import { api } from "../lib/api";
import { AiResolutionReviewPanel } from "./AiResolutionReviewPanel";
import { GeniePrecheckCard } from "./GeniePrecheckCard";
import { TargetTablePrecheckCard } from "./TargetTablePrecheckCard";
import { CompiledPlanPrecheckCard } from "./CompiledPlanPrecheckCard";
import { LedgerAdvisories } from "./LedgerAdvisories";
import { summarizeDryRunCounts } from "../lib/dryRunCounts";

export function DryRunSummaryCard({ projectId, dryRunResult, onDryRunUpdated, onBack, onProceed }) {
  const [resolvingId, setResolvingId] = useState(null); // metric_id | "__all__" | null
  const [loadingDefId, setLoadingDefId] = useState(null);
  const [aiBanner, setAiBanner] = useState(null); // { ok: boolean, text: string }
  const [aiOutcomes, setAiOutcomes] = useState([]);
  const [aiProvider, setAiProvider] = useState("");

  if (!dryRunResult) return null;

  const effProjectId = projectId || dryRunResult.project_id;
  const mappings = dryRunResult.mappings || [];
  const counts = summarizeDryRunCounts(dryRunResult);
  const readyCount = counts.sqlVerified;
  const excludedCount = counts.excludedHelpers;
  const droppedCount = counts.unresolvedMetrics;
  const entries = dryRunResult.drop_ledger?.entries || [];
  const unresolvedEntries = entries.filter((e) => e.disposition === "unresolved");

  const handleAiResolve = async (metricId = null) => {
    if (!effProjectId) return;
    setResolvingId(metricId || "__all__");
    setAiBanner(null);
    try {
      const res = await api.aiResolveMetrics(effProjectId, metricId ? [metricId] : null);
      if (res.dry_run && onDryRunUpdated) {
        onDryRunUpdated(res.dry_run);
      }
      if (res.outcomes?.length) {
        setAiProvider(res.provider || "");
        setAiOutcomes((prev) => {
          const merged = new Map(prev.map((p) => [p.metric_id, p]));
          for (const o of res.outcomes) merged.set(o.metric_id, o);
          return Array.from(merged.values());
        });
      }
      const hasTransportErr = (res.outcomes || []).some((o) => o.transport_error);
      const errDetail = (res.outcomes || [])
        .filter((o) => !o.lifted && o.error)
        .map((o) => (hasTransportErr ? o.error : `${o.metric_id}: ${o.error}`))
        .slice(0, hasTransportErr ? 1 : 2)
        .join(" · ");
      setAiBanner({
        ok: res.resolved_count > 0,
        text:
          res.resolved_count > 0
            ? `${res.provider} resolved & DuckDB-verified ${res.resolved_count} metric(s)` +
              (res.failed_count > 0 ? ` (${res.failed_count} could not be lifted: ${errDetail})` : ".")
            : hasTransportErr
            ? `${res.provider} unreachable: ${errDetail || "Request failed."}`
            : `${res.provider} could not lift the metric(s): ${errDetail || "DuckDB verification rejected candidate."}`,
      });
    } catch (err) {
      setAiBanner({ ok: false, text: err.message || "AI resolution failed." });
    } finally {
      setResolvingId(null);
    }
  };

  const handleOpenEditor = async (metricId) => {
    if (!effProjectId) return;
    setLoadingDefId(metricId);
    setAiBanner(null);
    try {
      const def = await api.getMetricDefinition(effProjectId, metricId);
      const item = {
        metric_id: def.metric_id,
        source_name: def.source_name,
        source_formula: def.source_formula,
        compiler_error: "",
        lifted: true,
        edited: def.is_overridden,
        rendered_sql: def.rendered_sql,
        lifted_expr: def.expr,
        autoEdit: true,
      };
      setAiOutcomes((prev) => {
        const merged = new Map(prev.map((p) => [p.metric_id, p]));
        merged.set(item.metric_id, item);
        return Array.from(merged.values());
      });
    } catch (err) {
      setAiBanner({ ok: false, text: err.message || "Could not load metric definition." });
    } finally {
      setLoadingDefId(null);
    }
  };

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-slate-100">
            SIR Compilation &amp; DuckDB Symbolic Check:{" "}
            <span className="text-emerald-300">{dryRunResult.readiness_status.toUpperCase()}</span>
          </h2>
          <p className="text-[11px] font-mono text-slate-400">
            {readyCount} SQL metrics verified · {excludedCount} UI text helpers excluded ·{" "}
            {droppedCount} unresolved metrics ({counts.dropLedgerTotal} DropLedger items · {counts.nameChangesCount} target renames) · Verified in {dryRunResult.symbolic_verification?.elapsed_ms}ms
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {droppedCount > 0 && effProjectId && (
            <button
              type="button"
              disabled={resolvingId !== null}
              onClick={() => handleAiResolve(null)}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-md bg-violet-600 hover:bg-violet-500 disabled:opacity-60 text-white text-xs font-semibold"
            >
              {resolvingId === "__all__" ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Sparkles className="w-3.5 h-3.5" />
              )}
              {resolvingId === "__all__"
                ? "Resolving All with Claude..."
                : `Resolve All with AI (${droppedCount})`}
            </button>
          )}
          {onBack && (
            <button
              type="button"
              onClick={onBack}
              className="px-3 py-2 rounded-md bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs"
            >
              Back to Field Mappings
            </button>
          )}
          <button
            type="button"
            onClick={onProceed}
            className="px-4 py-2 rounded-md bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-xs font-semibold"
          >
            Proceed to Staged Deploy →
          </button>
        </div>
      </div>

      <CompiledPlanPrecheckCard planValidation={dryRunResult.post_deploy_precheck?.plan_validation} />
      <TargetTablePrecheckCard targetTables={dryRunResult.post_deploy_precheck?.target_tables} />
      <GeniePrecheckCard precheck={dryRunResult.post_deploy_precheck} />

      {dryRunResult.symbolic_verification?.failed_metrics?.length > 0 && (
        <div className="p-3 rounded-md bg-rose-950/50 border border-rose-700/50 text-xs space-y-1.5">
          <div className="font-semibold text-rose-200">
            DuckDB Symbolic Verification Failed ({dryRunResult.symbolic_verification.failed_metrics.length} metric(s))
          </div>
          {dryRunResult.symbolic_verification.failed_metrics.map((fm) => (
            <div key={fm.metric_id} className="font-mono text-[11px] text-rose-300 break-words">
              <span className="font-semibold text-rose-100">{fm.metric_id}</span>: {fm.error}
            </div>
          ))}
        </div>
      )}

      {aiBanner && (
        <div
          className={`p-3 rounded-md border text-xs flex flex-wrap items-center justify-between gap-2 ${
            aiBanner.ok
              ? "bg-emerald-950/40 border-emerald-600/40 text-emerald-200"
              : "bg-amber-950/40 border-amber-600/40 text-amber-200"
          }`}
        >
          <span>{aiBanner.text}</span>
          {!aiBanner.ok && aiBanner.text.toLowerCase().includes("api key") && (
            <Link to="/settings" className="underline font-semibold text-cyan-300 shrink-0">
              Open Settings → AI Providers
            </Link>
          )}
        </div>
      )}

      <AiResolutionReviewPanel
        projectId={effProjectId}
        outcomes={aiOutcomes}
        provider={aiProvider}
        onOutcomesChange={setAiOutcomes}
        onDryRunUpdated={onDryRunUpdated}
        onProceed={onProceed}
      />

      <div className="overflow-x-auto max-h-64 border border-slate-800 rounded">
        <table className="w-full text-xs text-left">
          <thead className="bg-slate-900 text-slate-400 text-[11px]">
            <tr>
              <th className="p-2.5">Source Field</th>
              <th className="p-2.5">Target Field (Deployed Name)</th>
              <th className="p-2.5">Synonyms</th>
              <th className="p-2.5">Sync Change</th>
              <th className="p-2.5">Status</th>
              {effProjectId && <th className="p-2.5 text-right">Actions</th>}
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/70 font-mono text-[11px]">
            {mappings.map((m) => {
              const change = m.change_state || (m.dirty ? "modified" : "unchanged");
              const isRowResolving = resolvingId === m.metric_id || resolvingId === "__all__";
              const isRowLoading = loadingDefId === m.metric_id;
              return (
                <tr key={m.metric_id}>
                  <td className="p-2.5 text-slate-200">
                    <div className="flex items-center gap-1.5">
                      <span>{m.source_name}</span>
                      {m.ai_resolved && (
                        <span className="px-1.5 py-0.5 rounded bg-violet-500/20 text-violet-300 text-[9px] font-sans">
                          AI / Edited
                        </span>
                      )}
                      {m.ai_resolved && m.ai_approved === false && (
                        <span className="px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-300 text-[9px] font-sans">
                          Pending approval
                        </span>
                      )}
                    </div>
                  </td>
                  <td className="p-2.5 text-cyan-300">
                    {m.status === "ready" ? m.target_field : "— (not deployed to SQL)"}
                  </td>
                  <td className="p-2.5 text-slate-400">{(m.synonyms || []).join(", ") || "—"}</td>
                  <td className="p-2.5">
                    <span
                      className={`px-2 py-0.5 rounded text-[10px] ${
                        change === "new"
                          ? "bg-cyan-500/15 text-cyan-300"
                          : change === "modified"
                          ? "bg-amber-500/15 text-amber-300"
                          : "bg-slate-800 text-emerald-300"
                      }`}
                    >
                      {change}
                    </span>
                  </td>
                  <td className="p-2.5">
                    <span
                      className={`px-2 py-0.5 rounded text-[10px] ${
                        m.status === "ready"
                          ? "bg-emerald-500/15 text-emerald-300"
                          : m.status === "excluded"
                          ? "bg-sky-500/15 text-sky-300"
                          : "bg-rose-500/15 text-rose-300"
                      }`}
                    >
                      {m.status === "excluded" ? "excluded (UI helper)" : m.status}
                    </span>
                  </td>
                  {effProjectId && (
                    <td className="p-2.5 text-right">
                      <div className="inline-flex items-center gap-1.5">
                        {m.status !== "excluded" && (
                          <button
                            type="button"
                            disabled={resolvingId !== null || isRowLoading}
                            onClick={() => handleOpenEditor(m.metric_id)}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 text-cyan-300 text-[10px] font-sans font-medium disabled:opacity-50"
                          >
                            {isRowLoading ? <Loader2 className="w-3 h-3 animate-spin" /> : <Pencil className="w-3 h-3" />}
                            Edit
                          </button>
                        )}
                        {m.status === "dropped" && (
                          <button
                            type="button"
                            disabled={resolvingId !== null}
                            onClick={() => handleAiResolve(m.metric_id)}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded bg-violet-600/25 hover:bg-violet-600/40 border border-violet-500/40 text-violet-200 text-[10px] font-sans font-medium disabled:opacity-50"
                          >
                            {isRowResolving ? <Loader2 className="w-3 h-3 animate-spin" /> : <Sparkles className="w-3 h-3" />}
                            {isRowResolving ? "Resolving..." : "Resolve with AI"}
                          </button>
                        )}
                      </div>
                    </td>
                  )}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {dryRunResult.name_changes?.length > 0 && (
        <div className="rounded-lg border border-amber-500/40 bg-amber-950/20 p-3.5 text-xs space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="font-semibold text-amber-300">
              Target Name Changes &amp; Collision Disambiguations ({dryRunResult.name_changes.length})
            </div>
            {onBack && (
              <button
                type="button"
                onClick={onBack}
                className="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200 text-[11px] font-medium"
              >
                Edit Names in Step 4
              </button>
            )}
          </div>
          <div className="space-y-1 max-h-36 overflow-y-auto">
            {dryRunResult.name_changes.map((r, idx) => (
              <div
                key={`${r.logical_id || r.source_name}-${idx}`}
                className="flex flex-wrap items-center justify-between gap-2 rounded bg-slate-950/60 border border-slate-800/70 px-2.5 py-1 font-mono text-[11px]"
              >
                <span className="text-slate-200">
                  {r.source_name} <span className="text-slate-500">→</span>{" "}
                  <span className="text-amber-300 font-semibold">{r.deployed_name}</span>
                </span>
                <span className="text-[10px] text-slate-400">{r.reason}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      <LedgerAdvisories advisories={dryRunResult.drop_ledger?.advisories} />

      {entries.length > 0 && (
        <div className="text-xs space-y-2 pt-2 border-t border-slate-800">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="font-semibold text-slate-300">
              DropLedger Transparency ({entries.length} non-SQL item(s))
            </div>
            {unresolvedEntries.length > 0 && effProjectId && (
              <button
                type="button"
                disabled={resolvingId !== null}
                onClick={() => handleAiResolve(null)}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-violet-600 hover:bg-violet-500 disabled:opacity-60 text-white text-[11px] font-medium"
              >
                <Sparkles className="w-3 h-3" />
                Resolve All with AI ({unresolvedEntries.length})
              </button>
            )}
          </div>
          <div className="space-y-1.5">
            {entries.map((e) => {
              const isUnresolved = e.disposition === "unresolved";
              const isRowResolving = resolvingId === e.object_id || resolvingId === "__all__";
              return (
                <div
                  key={e.object_id}
                  className="flex items-center justify-between gap-3 rounded bg-slate-950/60 border border-slate-800/70 px-2.5 py-1.5 text-[11px] font-mono text-slate-400"
                >
                  <div className="min-w-0">
                    <span className={isUnresolved ? "text-rose-300" : "text-sky-300"}>
                      [{e.disposition}]
                    </span>{" "}
                    <span className="text-slate-200">{e.source_name}</span>: {e.reason_detail}
                  </div>
                  {isUnresolved && effProjectId && (
                    <button
                      type="button"
                      disabled={resolvingId !== null}
                      onClick={() => handleAiResolve(e.object_id)}
                      className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-violet-600/25 hover:bg-violet-600/40 border border-violet-500/40 text-violet-200 text-[10px] font-sans font-medium shrink-0 disabled:opacity-50"
                    >
                      {isRowResolving ? (
                        <Loader2 className="w-3 h-3 animate-spin" />
                      ) : (
                        <Sparkles className="w-3 h-3" />
                      )}
                      {isRowResolving ? "Resolving..." : "Resolve with AI"}
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
