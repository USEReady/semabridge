import React from "react";

export function DryRunSummaryCard({ dryRunResult, onBack, onProceed }) {
  if (!dryRunResult) return null;

  const mappings = dryRunResult.mappings || [];
  const readyCount = mappings.filter((m) => m.status === "ready").length;
  const excludedCount = mappings.filter((m) => m.status === "excluded").length;
  const droppedCount = mappings.filter((m) => m.status === "dropped").length;
  const entries = dryRunResult.drop_ledger?.entries || [];

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-slate-100">
            SIR Compilation &amp; DuckDB Symbolic Check:{" "}
            <span className="text-emerald-300">{dryRunResult.readiness_status.toUpperCase()}</span>
          </h2>
          <p className="text-[11px] font-mono text-slate-400">
            {readyCount} SQL metrics verified · {excludedCount} UI text helpers excluded by design ·{" "}
            {droppedCount} unresolved · Verified in {dryRunResult.symbolic_verification?.elapsed_ms}ms
          </p>
        </div>
        <div className="flex items-center gap-2">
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

      <div className="overflow-x-auto max-h-64 border border-slate-800 rounded">
        <table className="w-full text-xs text-left">
          <thead className="bg-slate-900 text-slate-400 text-[11px]">
            <tr>
              <th className="p-2.5">Source Field</th>
              <th className="p-2.5">Target Field (Deployed Name)</th>
              <th className="p-2.5">Synonyms</th>
              <th className="p-2.5">Sync Change</th>
              <th className="p-2.5">Status</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/70 font-mono text-[11px]">
            {mappings.map((m) => {
              const change = m.change_state || (m.dirty ? "modified" : "unchanged");
              return (
                <tr key={m.metric_id}>
                  <td className="p-2.5 text-slate-200">{m.source_name}</td>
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
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {dryRunResult.name_changes?.length > 0 && (
        <div className="text-xs space-y-1">
          <div className="font-semibold text-amber-300">
            Planner Name Normalizations ({dryRunResult.name_changes.length})
          </div>
          <div className="text-[11px] font-mono text-slate-400">
            {dryRunResult.name_changes
              .slice(0, 8)
              .map((r) => `${r.source_name} → ${r.deployed_name}`)
              .join(" · ")}
          </div>
        </div>
      )}

      {entries.length > 0 && (
        <div className="text-xs space-y-1 pt-2 border-t border-slate-800">
          <div className="font-semibold text-slate-300">
            DropLedger Transparency ({entries.length} non-SQL item(s))
          </div>
          {entries.map((e) => (
            <div key={e.object_id} className="text-[11px] font-mono text-slate-400">
              <span
                className={
                  e.disposition === "excluded_by_design" ? "text-sky-300" : "text-rose-300"
                }
              >
                [{e.disposition}]
              </span>{" "}
              <span className="text-slate-200">{e.source_name}</span>: {e.reason_detail}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
