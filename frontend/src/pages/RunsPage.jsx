import React, { useCallback, useEffect, useState } from "react";
import { PlayCircle, Eye, Play, XCircle, RefreshCw } from "lucide-react";
import { api } from "../lib/api";

export function RunsPage({ activeProjectId, projects = [] }) {
  const [filterProject, setFilterProject] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [runs, setRuns] = useState([]);
  const [selected, setSelected] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      const list = await api.listRuns(filterProject);
      setRuns(list);
      if (list.length > 0 && !selected) {
        setSelected(list[0]);
      }
    } catch {
      // ignore
    }
  }, [filterProject, selected]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const handleTrigger = async (kind) => {
    const pid = filterProject || activeProjectId;
    if (!pid) return;
    setBusy(true);
    setError("");
    try {
      const summary = await api.triggerRun({ project_id: pid, run_kind: kind });
      const list = await api.listRuns(filterProject);
      setRuns(list);
      setSelected({
        run_id: summary.run_id,
        project_id: pid,
        run_kind: kind,
        status: summary.status,
        summary,
      });
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const visibleRuns = runs.filter((r) => statusFilter === "all" || r.status === statusFilter);
  const activeSummary = selected?.summary || selected;

  return (
    <div className="max-w-6xl space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-4">
        <div>
          <h1 className="text-lg font-semibold text-slate-100 flex items-center gap-2">
            <PlayCircle className="w-5 h-5 text-cyan-400" />
            Durable Run Queue &amp; Artifact Inspector
          </h1>
          <p className="text-xs text-slate-400">
            Inspect Dry-Run symbolic checks, incremental sync changes, cumulative rename history, DropLedger entries, and compiled DDL/YAML/TMDL.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          <select
            value={filterProject}
            onChange={(e) => setFilterProject(e.target.value)}
            className="rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-slate-100"
          >
            <option value="">All Projects</option>
            {projects.map((p) => (
              <option key={p.project_id} value={p.project_id}>
                {p.name}
              </option>
            ))}
          </select>
          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-slate-100"
          >
            <option value="all">All Statuses</option>
            <option value="succeeded">Succeeded</option>
            <option value="failed">Failed</option>
            <option value="running">Running</option>
            <option value="queued">Queued</option>
            <option value="cancelled">Cancelled</option>
          </select>
          <button
            type="button"
            disabled={busy || (!filterProject && !activeProjectId)}
            onClick={() => handleTrigger("dry_run")}
            className="inline-flex items-center gap-1 px-3 py-1.5 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-100"
          >
            <Eye className="w-3.5 h-3.5 text-cyan-400" />
            Dry Run
          </button>
          <button
            type="button"
            disabled={busy || (!filterProject && !activeProjectId)}
            onClick={() => handleTrigger("sync")}
            className="inline-flex items-center gap-1 px-3 py-1.5 rounded bg-emerald-600 hover:bg-emerald-500 text-white font-medium"
          >
            <Play className="w-3.5 h-3.5" />
            Sync
          </button>
          <button
            type="button"
            onClick={refresh}
            className="p-1.5 rounded bg-slate-900 border border-slate-800 text-slate-300 hover:text-white"
          >
            <RefreshCw className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      {error && (
        <div className="p-3 rounded-md bg-rose-950/60 border border-rose-700/60 text-xs text-rose-200">
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
        {/* Left: Run Queue List */}
        <div className="rounded-lg border border-slate-800 bg-slate-900/40 divide-y divide-slate-800 max-h-[600px] overflow-y-auto text-xs">
          {visibleRuns.length === 0 ? (
            <div className="p-6 text-center text-slate-400">No runs recorded yet.</div>
          ) : (
            visibleRuns.map((r) => (
              <div
                key={r.run_id}
                onClick={() => setSelected(r)}
                className={`p-3.5 cursor-pointer space-y-1 transition-colors ${
                  selected?.run_id === r.run_id
                    ? "bg-cyan-500/10 border-l-2 border-l-cyan-400"
                    : "hover:bg-slate-900/70"
                }`}
              >
                <div className="flex items-center justify-between">
                  <span className="font-mono font-semibold text-slate-100">{r.run_id}</span>
                  <span
                    className={`px-2 py-0.5 rounded font-mono text-[10px] ${
                      r.status === "succeeded"
                        ? "bg-emerald-500/15 text-emerald-300"
                        : r.status === "failed"
                        ? "bg-rose-500/15 text-rose-300"
                        : "bg-slate-800 text-slate-300"
                    }`}
                  >
                    {r.status}
                  </span>
                </div>
                <div className="text-[11px] font-mono text-cyan-300">
                  {r.run_kind.toUpperCase()} · {r.project_id}
                </div>
                {(r.status === "queued" || r.status === "running") && (
                  <button
                    type="button"
                    onClick={async (e) => {
                      e.stopPropagation();
                      await api.cancelRun(r.run_id);
                      await refresh();
                    }}
                    className="inline-flex items-center gap-1 text-[10px] text-rose-300 hover:underline pt-1"
                  >
                    <XCircle className="w-3 h-3" />
                    Cancel Run
                  </button>
                )}
              </div>
            ))
          )}
        </div>

        {/* Right: Run Detail Inspector */}
        <div className="lg:col-span-2 rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4 text-xs">
          {!activeSummary ? (
            <div className="text-slate-400">Select a run on the left to inspect mappings, DropLedger, and artifacts.</div>
          ) : (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-3">
                <div>
                  <div className="font-mono font-semibold text-sm text-slate-100">
                    {selected.run_id} ({selected.run_kind?.toUpperCase()})
                  </div>
                  {activeSummary.deployed_view && (
                    <div className="text-[11px] font-mono text-emerald-300">
                      Deployed View: {activeSummary.deployed_view}
                    </div>
                  )}
                </div>
                {activeSummary.symbolic_verification && (
                  <span className="px-2.5 py-1 rounded bg-emerald-500/15 text-emerald-300 font-mono text-[11px]">
                    DuckDB Symbolic Verifier: {activeSummary.symbolic_verification.elapsed_ms}ms
                  </span>
                )}
              </div>

              {activeSummary.name_changes?.length > 0 && (
                <div className="p-3 rounded bg-amber-950/30 border border-amber-500/30 space-y-1">
                  <div className="font-semibold text-amber-300">
                    Cumulative Name Changes ({activeSummary.name_changes.length})
                  </div>
                  {activeSummary.name_changes.map((nc) => (
                    <div key={nc.logical_id} className="font-mono text-[11px] text-slate-300">
                      {nc.source_name} → <span className="text-cyan-300">{nc.deployed_name}</span> ({nc.reason})
                    </div>
                  ))}
                </div>
              )}

              {activeSummary.drop_ledger?.entries?.length > 0 && (
                <div className="p-3 rounded bg-slate-950 border border-slate-800 space-y-1">
                  <div className="font-semibold text-slate-200">
                    Explicit Drop &amp; Exclusion Ledger ({activeSummary.drop_ledger.entries.length})
                  </div>
                  {activeSummary.drop_ledger.entries.map((d) => (
                    <div key={d.object_id} className="font-mono text-[11px] text-slate-400">
                      [{d.disposition}] <span className="text-slate-200">{d.source_name}</span>:{" "}
                      {d.remediation_hint || d.reason_code}
                    </div>
                  ))}
                </div>
              )}

              {activeSummary.mappings?.length > 0 && (
                <div className="overflow-x-auto max-h-60">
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
            </>
          )}
        </div>
      </div>
    </div>
  );
}

