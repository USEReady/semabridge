import React, { useState } from "react";
import { Link } from "react-router-dom";
import { CheckCircle2, AlertTriangle, Clock, Sparkles, Loader2 } from "lucide-react";
import { api } from "../lib/api";
import { AiResolutionReviewPanel } from "./AiResolutionReviewPanel";
import { LedgerAdvisories } from "./LedgerAdvisories";
import { formatRunTime, shortRunTag } from "../lib/runFormat";

export function RunDetailInspector({ selected, projectName, routeLabel, onRunRefreshed }) {
  const [resolvingId, setResolvingId] = useState(null);
  const [aiBanner, setAiBanner] = useState(null);
  const [aiOutcomes, setAiOutcomes] = useState([]);
  const [aiProvider, setAiProvider] = useState("");
  const activeSummary = selected?.summary && Object.keys(selected.summary).length > 0 ? selected.summary : selected;

  if (!selected || !activeSummary) {
    return (
      <div className="lg:col-span-2 rounded-lg border border-slate-800 bg-slate-900/40 p-8 text-center text-slate-400 text-xs">
        Select a run on the left to inspect its verification status, SQL execution summary, field mappings, DropLedger, and compiled artifacts.
      </div>
    );
  }

  const isSync = selected.run_kind === "sync";
  const errText = selected.error_message || activeSummary.error || "";
  const sqlSteps = typeof activeSummary.executed_sql_steps === "number" ? activeSummary.executed_sql_steps : null;
  const unresolvedEntries = (activeSummary.drop_ledger?.entries || []).filter((d) => d.disposition === "unresolved");

  const handleAiResolve = async (metricId = null) => {
    if (!selected.project_id) return;
    setResolvingId(metricId || "__all__");
    setAiBanner(null);
    try {
      const res = await api.aiResolveMetrics(selected.project_id, metricId ? [metricId] : null);
      if (res.outcomes?.length) {
        setAiProvider(res.provider || "");
        setAiOutcomes((prev) => {
          const merged = new Map(prev.map((p) => [p.metric_id, p]));
          for (const o of res.outcomes) merged.set(o.metric_id, o);
          return Array.from(merged.values());
        });
      }
      if (onRunRefreshed) {
        await onRunRefreshed(res.dry_run);
      }
      setAiBanner({
        ok: res.resolved_count > 0,
        text:
          res.resolved_count > 0
            ? `${res.provider} resolved & verified ${res.resolved_count} metric(s).`
            : `${res.provider} could not lift the metric(s).`,
      });
    } catch (err) {
      setAiBanner({ ok: false, text: err.message || "AI resolution failed." });
    } finally {
      setResolvingId(null);
    }
  };

  return (
    <div className="lg:col-span-2 rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4 text-xs">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-800 pb-3.5">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-base font-semibold text-slate-100">{projectName}</span>
            <span
              className={`px-2 py-0.5 rounded text-[10px] font-semibold uppercase tracking-wide ${
                isSync ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30" : "bg-cyan-500/15 text-cyan-300 border border-cyan-500/30"
              }`}
            >
              {isSync ? "Sync Deployment" : "Dry-Run Pre-Check"}
            </span>
            {routeLabel && (
              <span className="px-2 py-0.5 rounded bg-slate-800 text-slate-300 font-mono text-[10px]">
                {routeLabel}
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-3 text-[11px] text-slate-400">
            {selected.created_at && (
              <span className="inline-flex items-center gap-1">
                <Clock className="w-3 h-3" />
                {formatRunTime(selected.created_at)}
              </span>
            )}
            <span className="font-mono text-slate-500" title={selected.run_id}>
              Run {shortRunTag(selected.run_id)}
            </span>
            {selected.triggered_by && <span>by {selected.triggered_by}</span>}
          </div>
          {activeSummary.deployed_view && (
            <div className="text-[11px] font-mono text-emerald-300 pt-0.5">
              Deployed View: {activeSummary.deployed_view}
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {isSync && sqlSteps !== null && (
            <span
              className={`inline-flex items-center gap-1 px-2.5 py-1 rounded font-mono text-[11px] ${
                sqlSteps > 0
                  ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                  : "bg-amber-500/15 text-amber-300 border border-amber-500/30"
              }`}
            >
              {sqlSteps > 0 ? <CheckCircle2 className="w-3.5 h-3.5" /> : <AlertTriangle className="w-3.5 h-3.5" />}
              {sqlSteps > 0 ? `${sqlSteps} SQL steps executed` : "Offline plan only (0 SQL steps)"}
            </span>
          )}
          {activeSummary.symbolic_verification && (
            <span className="px-2.5 py-1 rounded bg-cyan-500/15 text-cyan-300 font-mono text-[11px]">
              DuckDB Verifier: {activeSummary.symbolic_verification.elapsed_ms}ms
            </span>
          )}
        </div>
      </div>

      {errText && (
        <div className="p-3 rounded bg-rose-950/50 border border-rose-700/50 text-rose-200 font-mono text-[11px]">
          {errText}
        </div>
      )}

      {activeSummary.name_changes?.length > 0 && (
        <div className="p-3 rounded bg-amber-950/30 border border-amber-500/30 space-y-1">
          <div className="font-semibold text-amber-300">
            Normalized Target Names ({activeSummary.name_changes.length})
          </div>
          {activeSummary.name_changes.map((nc) => (
            <div key={nc.logical_id} className="font-mono text-[11px] text-slate-300">
              {nc.source_name} → <span className="text-cyan-300">{nc.deployed_name}</span> ({nc.reason})
            </div>
          ))}
        </div>
      )}

      {aiBanner && (
        <div
          className={`p-3 rounded border text-xs flex flex-wrap items-center justify-between gap-2 ${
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
        projectId={selected.project_id}
        outcomes={aiOutcomes}
        provider={aiProvider}
        onOutcomesChange={setAiOutcomes}
        onDryRunUpdated={(dr) => onRunRefreshed && onRunRefreshed(dr)}
      />

      <LedgerAdvisories advisories={activeSummary.drop_ledger?.advisories} />

      {activeSummary.drop_ledger?.entries?.length > 0 && (
        <div className="p-3 rounded bg-slate-950 border border-slate-800 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="font-semibold text-slate-200">
              Explicit Drop &amp; Exclusion Ledger ({activeSummary.drop_ledger.entries.length})
            </div>
            {unresolvedEntries.length > 0 && selected.project_id && (
              <button
                type="button"
                disabled={resolvingId !== null}
                onClick={() => handleAiResolve(null)}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-violet-600 hover:bg-violet-500 disabled:opacity-60 text-white text-[11px] font-medium"
              >
                {resolvingId === "__all__" ? (
                  <Loader2 className="w-3 h-3 animate-spin" />
                ) : (
                  <Sparkles className="w-3 h-3" />
                )}
                {resolvingId === "__all__"
                  ? "Resolving All..."
                  : `Resolve All with AI (${unresolvedEntries.length})`}
              </button>
            )}
          </div>
          <div className="flex flex-wrap gap-1.5">
            {Object.entries(
              activeSummary.drop_ledger.entries.reduce((acc, d) => {
                const rc = d.reason_code || "unknown";
                acc[rc] = (acc[rc] || 0) + 1;
                return acc;
              }, {})
            )
              .sort((a, b) => b[1] - a[1])
              .map(([code, cnt]) => (
                <span
                  key={code}
                  className="px-2 py-0.5 rounded bg-slate-900 border border-slate-700 font-mono text-[10px] text-slate-300"
                >
                  {code}: <strong className="text-cyan-300">{cnt}</strong>
                </span>
              ))}
          </div>
          {activeSummary.drop_ledger.entries.map((d) => {
            const isUnresolved = d.disposition === "unresolved";
            const isRowBusy = resolvingId === d.object_id || resolvingId === "__all__";
            return (
              <div key={d.object_id} className="flex items-center justify-between gap-2 font-mono text-[11px] text-slate-400">
                <div className="min-w-0">
                  <span className={isUnresolved ? "text-rose-300" : "text-sky-300"}>[{d.disposition}]</span>{" "}
                  <span className="text-slate-200">{d.source_name}</span>:{" "}
                  {d.remediation_hint || d.reason_detail || d.reason_code}
                </div>
                {isUnresolved && selected.project_id && (
                  <button
                    type="button"
                    disabled={resolvingId !== null}
                    onClick={() => handleAiResolve(d.object_id)}
                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-violet-600/25 hover:bg-violet-600/40 border border-violet-500/40 text-violet-200 text-[10px] font-sans font-medium shrink-0 disabled:opacity-50"
                  >
                    {isRowBusy ? <Loader2 className="w-3 h-3 animate-spin" /> : <Sparkles className="w-3 h-3" />}
                    {isRowBusy ? "Resolving..." : "Resolve with AI"}
                  </button>
                )}
              </div>
            );
          })}
        </div>
      )}

      {activeSummary.mappings?.length > 0 && (
        <div className="overflow-x-auto max-h-64">
          <table className="w-full text-left border-collapse font-mono text-[11px]">
            <thead>
              <tr className="border-b border-slate-800 text-slate-400">
                <th className="py-1.5 pr-3">Measure</th>
                <th className="py-1.5 pr-3">Target Field</th>
                <th className="py-1.5 pr-3">Sync Change</th>
                <th className="py-1.5">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {activeSummary.mappings.map((m) => {
                const change = m.change_state || (m.dirty ? "modified" : "unchanged");
                return (
                  <tr key={m.metric_id}>
                    <td className="py-1.5 pr-3 text-slate-200">{m.source_name}</td>
                    <td className="py-1.5 pr-3 text-cyan-300">{m.target_field}</td>
                    <td className="py-1.5 pr-3">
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
                    <td className="py-1.5 text-slate-300">{m.status}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {activeSummary.artifacts && Object.keys(activeSummary.artifacts).length > 0 && (
        <div className="space-y-2 pt-2 border-t border-slate-800">
          {Object.entries(activeSummary.artifacts).map(([fname, code]) => (
            <details key={fname} className="rounded bg-slate-950 border border-slate-800 p-2.5">
              <summary className="font-mono text-amber-300 cursor-pointer">
                Compiled Artifact: {fname}
              </summary>
              <pre className="mt-2 text-[11px] text-slate-300 overflow-x-auto max-h-64">
                {code}
              </pre>
            </details>
          ))}
        </div>
      )}
    </div>
  );
}

