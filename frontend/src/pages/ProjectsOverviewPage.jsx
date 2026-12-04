import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Play, Eye, CheckCircle2, AlertTriangle, ArrowRight, Plus } from "lucide-react";
import { api } from "../lib/api";
import { formatRunTime, shortRunTag } from "../components/RunDetailInspector";

export function ProjectsOverviewPage({ projects = [], onRefresh, onSelectProject }) {
  const [runs, setRuns] = useState([]);
  const [busyId, setBusyId] = useState(null);
  const [selectedRun, setSelectedRun] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    api.listRuns().then(setRuns).catch(() => {});
  }, [projects]);

  const handleRun = async (projectId, runKind) => {
    setBusyId(`${projectId}:${runKind}`);
    setError("");
    try {
      const summary = await api.triggerRun({ project_id: projectId, run_kind: runKind });
      setSelectedRun(summary);
      onSelectProject(projectId);
      await onRefresh();
      const latestRuns = await api.listRuns();
      setRuns(latestRuns);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="space-y-6 max-w-6xl">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-lg font-semibold text-slate-100">
            Bidirectional Semantic Sync Portfolio
          </h1>
          <p className="text-xs text-slate-400 mt-0.5">
            Manage BI ↔ Data Warehouse semantic compilations, Merkle-DAG deltas, and staged deployments.
          </p>
        </div>
        <Link
          to="/projects/new"
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-md bg-cyan-500 hover:bg-cyan-400 text-slate-950 text-xs font-semibold"
        >
          <Plus className="w-3.5 h-3.5" />
          New Sync Project
        </Link>
      </div>

      {error && (
        <div className="p-3 rounded-md bg-rose-950/60 border border-rose-700/60 text-xs text-rose-200">
          {error}
        </div>
      )}

      {projects.length === 0 ? (
        <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-8 text-center space-y-3">
          <div className="text-sm font-medium text-slate-200">
            No semantic sync projects registered yet
          </div>
          <p className="text-xs text-slate-400 max-w-md mx-auto">
            Connect Power BI (.pbix), Microsoft Fabric, or Tableau to Snowflake Semantic Views or Databricks Unity Catalog Metric Views — or reverse-sync warehouse views back to BI.
          </p>
          <Link
            to="/projects/new"
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-md bg-cyan-500 text-slate-950 text-xs font-semibold"
          >
            Launch Sync Wizard
          </Link>
        </div>
      ) : (
        <div className="rounded-lg border border-slate-800 overflow-hidden bg-slate-900/40">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="border-b border-slate-800 bg-slate-900/80 text-[11px] uppercase tracking-wider text-slate-400">
                <th className="py-2.5 px-4">Project</th>
                <th className="py-2.5 px-4">Sync Pair</th>
                <th className="py-2.5 px-4">Readiness</th>
                <th className="py-2.5 px-4">Deployed Object</th>
                <th className="py-2.5 px-4 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/80 text-xs">
              {projects.map((p) => (
                <tr key={p.project_id} className="hover:bg-slate-900/70">
                  <td className="py-3 px-4">
                    <Link
                      to={`/projects/${p.project_id}`}
                      onClick={() => onSelectProject(p.project_id)}
                      className="font-medium text-slate-100 hover:text-cyan-300 text-left"
                    >
                      {p.name}
                    </Link>
                    {p.description && (
                      <div className="text-[11px] text-slate-500">{p.description}</div>
                    )}
                  </td>
                  <td className="py-3 px-4 font-mono text-[11px]">
                    <span className="px-2 py-0.5 rounded bg-slate-800 text-cyan-300">
                      {p.source_plugin}
                    </span>
                    <ArrowRight className="w-3 h-3 inline mx-1.5 text-slate-500" />
                    <span className="px-2 py-0.5 rounded bg-slate-800 text-amber-300">
                      {p.target_plugin}
                    </span>
                  </td>
                  <td className="py-3 px-4">
                    <span
                      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded text-[11px] font-medium ${
                        p.readiness_status === "deployed" || p.readiness_status === "ready"
                          ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                          : p.readiness_status === "dry_run_failed"
                          ? "bg-rose-500/15 text-rose-300 border border-rose-500/30"
                          : "bg-slate-800 text-slate-300"
                      }`}
                    >
                      {p.readiness_status === "deployed" || p.readiness_status === "ready" ? (
                        <CheckCircle2 className="w-3 h-3" />
                      ) : (
                        <AlertTriangle className="w-3 h-3" />
                      )}
                      {p.readiness_status}
                    </span>
                  </td>
                  <td className="py-3 px-4 font-mono text-[11px] text-slate-300">
                    {p.deployed_view_fqn || "—"}
                  </td>
                  <td className="py-3 px-4 text-right space-x-2">
                    <Link
                      to={`/projects/${p.project_id}/wizard`}
                      onClick={() => onSelectProject(p.project_id)}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 text-cyan-300 text-[11px] font-medium"
                    >
                      Wizard
                    </Link>
                    <button
                      type="button"
                      disabled={busyId !== null}
                      onClick={() => handleRun(p.project_id, "dry_run")}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200 text-[11px] font-medium"
                    >
                      <Eye className="w-3 h-3 text-cyan-400" />
                      {busyId === `${p.project_id}:dry_run` ? "Checking..." : "Dry Run"}
                    </button>
                    <button
                      type="button"
                      disabled={busyId !== null}
                      onClick={() => handleRun(p.project_id, "sync")}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-emerald-600 hover:bg-emerald-500 text-white text-[11px] font-medium"
                    >
                      <Play className="w-3 h-3" />
                      {busyId === `${p.project_id}:sync` ? "Syncing..." : "Sync"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {selectedRun && (
        <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-4 space-y-3">
          <div className="flex items-center justify-between flex-wrap gap-2">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-cyan-300">
              Latest Run Inspection ({selectedRun.run_kind.toUpperCase()} · {selectedRun.status})
            </h2>
            <div className="flex items-center gap-3">
              {selectedRun.run_kind === "sync" && typeof selectedRun.executed_sql_steps === "number" && (
                <span
                  className={`text-[11px] font-mono px-2 py-0.5 rounded ${
                    selectedRun.executed_sql_steps > 0
                      ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                      : "bg-amber-500/15 text-amber-300 border border-amber-500/30"
                  }`}
                >
                  {selectedRun.executed_sql_steps > 0
                    ? `Live Warehouse Deploy (${selectedRun.executed_sql_steps} SQL steps executed)`
                    : "Offline Plan Only (0 warehouse steps executed)"}
                </span>
              )}
              {selectedRun.symbolic_verification && (
                <span className="text-[11px] font-mono text-emerald-300">
                  DuckDB Symbolic Check: {selectedRun.symbolic_verification.elapsed_ms}ms
                </span>
              )}
            </div>
          </div>
          {selectedRun.mappings?.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-xs text-left border-collapse">
                <thead>
                  <tr className="border-b border-slate-800 text-slate-400">
                    <th className="py-1.5 pr-4">Source Measure</th>
                    <th className="py-1.5 pr-4">Target Field (Deployed)</th>
                    <th className="py-1.5 pr-4">Sync Change</th>
                    <th className="py-1.5">Status</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60 font-mono text-[11px]">
                  {selectedRun.mappings.map((m) => {
                    const change = m.change_state || (m.dirty ? "modified" : "unchanged");
                    return (
                      <tr key={m.metric_id}>
                        <td className="py-1.5 pr-4 text-slate-200">{m.source_name}</td>
                        <td className="py-1.5 pr-4 text-cyan-300">{m.target_field}</td>
                        <td className="py-1.5 pr-4">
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
          {selectedRun.artifacts && Object.keys(selectedRun.artifacts).length > 0 && (
            <div className="space-y-2 pt-2 border-t border-slate-800">
              {Object.entries(selectedRun.artifacts).map(([fname, code]) => (
                <details key={fname} className="rounded bg-slate-950 border border-slate-800 p-2.5">
                  <summary className="text-xs font-mono text-amber-300 cursor-pointer">
                    Artifact: {fname}
                  </summary>
                  <pre className="mt-2 text-[11px] text-slate-300 overflow-x-auto max-h-60">
                    {code}
                  </pre>
                </details>
              ))}
            </div>
          )}
        </div>
      )}

      {runs.length > 0 && (
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Recent Activity
            </h2>
            <Link to="/runs" className="text-[11px] text-cyan-400 hover:underline">
              Open Sync &amp; Dry-Run Tabs →
            </Link>
          </div>
          <div className="rounded-lg border border-slate-800 bg-slate-900/30 divide-y divide-slate-800 text-xs">
            {runs.slice(0, 5).map((r) => {
              const pName =
                (r.project_name && !String(r.project_name).startsWith("proj-") && r.project_name) ||
                projects.find((p) => p.project_id === r.project_id)?.name ||
                r.project_id;
              return (
                <div key={r.run_id} className="px-4 py-2.5 flex items-center justify-between gap-3">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <span className="font-semibold text-slate-100 truncate">{pName}</span>
                    <span
                      className={`px-2 py-0.5 rounded text-[10px] font-medium shrink-0 ${
                        r.run_kind === "sync"
                          ? "bg-emerald-500/15 text-emerald-300"
                          : "bg-cyan-500/15 text-cyan-300"
                      }`}
                    >
                      {r.run_kind === "sync" ? "Sync" : "Dry Run"}
                    </span>
                    <span className="font-mono text-[10px] text-slate-500 shrink-0">{shortRunTag(r.run_id)}</span>
                  </div>
                  <div className="flex items-center gap-3 text-[11px] shrink-0">
                    <span className="text-slate-400">{formatRunTime(r.created_at)}</span>
                    <span
                      className={`px-2 py-0.5 rounded font-mono text-[10px] ${
                        r.status === "succeeded"
                          ? "bg-emerald-500/15 text-emerald-300"
                          : r.status === "failed"
                          ? "bg-rose-500/15 text-rose-300"
                          : "bg-slate-800 text-slate-200"
                      }`}
                    >
                      {r.status}
                    </span>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}

