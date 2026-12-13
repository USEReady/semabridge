import React, { useCallback, useMemo, useState } from "react";
import { PlayCircle, Eye, Play, XCircle, RefreshCw, Layers } from "lucide-react";
import { api } from "../lib/api";
import { activateOnKey } from "../lib/a11y";
import { isCancelled } from "../lib/requestOptions";
import { useAbortableLoad } from "../hooks/useAbortableLoad";
import { RunDetailInspector } from "../components/RunDetailInspector";
import { formatRunTime, shortRunTag } from "../lib/runFormat";

export function RunsPage({ activeProjectId, projects = [] }) {
  const [filterProject, setFilterProject] = useState("");
  const [activeTab, setActiveTab] = useState("sync"); // "sync" | "dry_run" | "all"
  const [tabInitialized, setTabInitialized] = useState(false);
  const [statusFilter, setStatusFilter] = useState("all");
  const [runs, setRuns] = useState([]);
  const [selected, setSelected] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const projectMap = useMemo(() => {
    const m = {};
    for (const p of projects) {
      m[p.project_id] = p;
    }
    return m;
  }, [projects]);

  const resolveProjectName = useCallback(
    (run) => {
      if (!run) return "";
      if (run.project_name && !String(run.project_name).startsWith("proj-")) {
        return run.project_name;
      }
      return projectMap[run.project_id]?.name || run.project_name || run.project_id;
    },
    [projectMap]
  );

  const resolveRoute = useCallback(
    (run) => {
      if (!run) return "";
      if (run.route_label) return run.route_label;
      const p = projectMap[run.project_id];
      return p ? `${p.source_plugin.toUpperCase()} → ${p.target_plugin.toUpperCase()}` : "";
    },
    [projectMap]
  );

  const refresh = useAbortableLoad(async (signal) => {
    try {
      const list = await api.listRuns(filterProject, { signal });
      setRuns(list);
      if (!tabInitialized && list.length > 0) {
        const hasSync = list.some((r) => r.run_kind === "sync");
        const initialTab = hasSync ? "sync" : "dry_run";
        setActiveTab(initialTab);
        setSelected(list.find((r) => r.run_kind === initialTab) || list[0]);
        setTabInitialized(true);
      } else if (list.length > 0 && !selected) {
        setSelected(list[0]);
      }
    } catch (err) {
      if (!isCancelled(err)) setError(`Could not load runs: ${err?.message || err}`);
    }
  }, filterProject);

  const handleTabChange = (nextTab) => {
    setActiveTab(nextTab);
    const matching = runs.filter(
      (r) => (nextTab === "all" || r.run_kind === nextTab) && (statusFilter === "all" || r.status === statusFilter)
    );
    setSelected(matching[0] || null);
  };

  const handleTrigger = async (kind) => {
    const pid = filterProject || activeProjectId;
    if (!pid) return;
    setBusy(true);
    setError("");
    try {
      const summary = await api.triggerRun({ project_id: pid, run_kind: kind });
      const list = await api.listRuns(filterProject);
      setRuns(list);
      setActiveTab(kind);
      const created = list.find((r) => r.run_id === summary.run_id);
      setSelected(
        created || {
          run_id: summary.run_id,
          project_id: pid,
          project_name: projectMap[pid]?.name || pid,
          run_kind: kind,
          status: summary.status,
          created_at: new Date().toISOString(),
          summary,
        }
      );
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const syncCount = runs.filter((r) => r.run_kind === "sync" && (statusFilter === "all" || r.status === statusFilter)).length;
  const dryRunCount = runs.filter((r) => r.run_kind === "dry_run" && (statusFilter === "all" || r.status === statusFilter)).length;

  const visibleRuns = runs.filter(
    (r) =>
      (activeTab === "all" || r.run_kind === activeTab) &&
      (statusFilter === "all" || r.status === statusFilter)
  );

  return (
    <div className="max-w-7xl mx-auto space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-100 flex items-center gap-2">
            <PlayCircle className="w-5 h-5 text-cyan-400" />
            Runs &amp; Deployment Queue
          </h1>
          <p className="text-xs text-slate-400">
            Separate views for live warehouse sync deployments and pre-flight Dry-Run checks by project name.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          <select aria-label="Filter runs by project"
            value={filterProject}
            onChange={(e) => {
              setFilterProject(e.target.value);
              setSelected(null);
            }}
            className="rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-slate-100"
          >
            <option value="">All Projects</option>
            {projects.map((p) => (
              <option key={p.project_id} value={p.project_id}>
                {p.name}
              </option>
            ))}
          </select>
          <select aria-label="Filter runs by status"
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
            Run Dry-Check
          </button>
          <button
            type="button"
            disabled={busy || (!filterProject && !activeProjectId)}
            onClick={() => handleTrigger("sync")}
            className="inline-flex items-center gap-1 px-3 py-1.5 rounded bg-emerald-600 hover:bg-emerald-500 text-white font-medium"
          >
            <Play className="w-3.5 h-3.5" />
            Run Sync
          </button>
          <button
            type="button"
            onClick={() => refresh()}
            aria-label="Refresh runs"
            className="p-1.5 rounded bg-slate-900 border border-slate-800 text-slate-300 hover:text-white"
            title="Refresh runs"
          >
            <RefreshCw className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      {/* Dedicated Tabs: Sync Deployments vs Dry-Run Pre-Checks */}
      <div className="flex items-center gap-2 border-b border-slate-800">
        <button
          type="button"
          onClick={() => handleTabChange("sync")}
          className={`inline-flex items-center gap-2 px-4 py-2.5 text-xs font-medium border-b-2 transition-colors ${
            activeTab === "sync"
              ? "border-emerald-400 text-emerald-300 bg-emerald-500/5"
              : "border-transparent text-slate-400 hover:text-slate-200"
          }`}
        >
          <Play className="w-3.5 h-3.5" />
          Sync Deployments
          <span className="px-1.5 py-0.5 rounded-full bg-slate-800 text-[10px] font-mono text-slate-200">
            {syncCount}
          </span>
        </button>

        <button
          type="button"
          onClick={() => handleTabChange("dry_run")}
          className={`inline-flex items-center gap-2 px-4 py-2.5 text-xs font-medium border-b-2 transition-colors ${
            activeTab === "dry_run"
              ? "border-cyan-400 text-cyan-300 bg-cyan-500/5"
              : "border-transparent text-slate-400 hover:text-slate-200"
          }`}
        >
          <Eye className="w-3.5 h-3.5" />
          Dry-Run Pre-Checks
          <span className="px-1.5 py-0.5 rounded-full bg-slate-800 text-[10px] font-mono text-slate-200">
            {dryRunCount}
          </span>
        </button>

        <button
          type="button"
          onClick={() => handleTabChange("all")}
          className={`inline-flex items-center gap-2 px-4 py-2.5 text-xs font-medium border-b-2 transition-colors ${
            activeTab === "all"
              ? "border-slate-300 text-slate-100 bg-slate-800/40"
              : "border-transparent text-slate-400 hover:text-slate-200"
          }`}
        >
          <Layers className="w-3.5 h-3.5" />
          All
          <span className="px-1.5 py-0.5 rounded-full bg-slate-800 text-[10px] font-mono text-slate-300">
            {syncCount + dryRunCount}
          </span>
        </button>
      </div>

      {error && (
        <div role="alert" className="p-3 rounded-md bg-rose-950/60 border border-rose-700/60 text-xs text-rose-200">
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
        {/* Left: Clean Project-Named Run List */}
        <div className="rounded-lg border border-slate-800 bg-slate-900/40 divide-y divide-slate-800 max-h-[600px] overflow-y-auto text-xs">
          {visibleRuns.length === 0 ? (
            <div className="p-6 text-center text-slate-400">
              {activeTab === "sync"
                ? "No Sync Deployments yet. Switch to Dry-Run Pre-Checks or click Run Sync."
                : "No Dry-Run Pre-Checks recorded yet."}
            </div>
          ) : (
            visibleRuns.map((r) => {
              const pName = resolveProjectName(r);
              const route = resolveRoute(r);
              const steps = r.summary?.executed_sql_steps;
              const isSelected = selected?.run_id === r.run_id;
              return (
                <div
                  key={r.run_id}
                  role="button"
                  tabIndex={0}
                  aria-pressed={isSelected}
                  onClick={() => setSelected(r)}
                  onKeyDown={activateOnKey(() => setSelected(r))}
                  className={`p-3.5 cursor-pointer space-y-1.5 transition-colors ${
                    isSelected
                      ? "bg-cyan-500/10 border-l-2 border-l-cyan-400"
                      : "hover:bg-slate-900/70"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-slate-100 text-sm truncate">{pName}</span>
                    <span
                      className={`px-2 py-0.5 rounded font-mono text-[10px] shrink-0 ${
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

                  <div className="flex flex-wrap items-center gap-2 text-[11px]">
                    {activeTab === "all" && (
                      <span
                        className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${
                          r.run_kind === "sync"
                            ? "bg-emerald-500/15 text-emerald-300"
                            : "bg-cyan-500/15 text-cyan-300"
                        }`}
                      >
                        {r.run_kind === "sync" ? "Sync" : "Dry Run"}
                      </span>
                    )}
                    {route && <span className="font-mono text-slate-400">{route}</span>}
                    {r.run_kind === "sync" && typeof steps === "number" && steps > 0 && (
                      <span className="font-mono text-emerald-300 text-[10px]">· {steps} SQL steps</span>
                    )}
                  </div>

                  <div className="flex items-center justify-between text-[10px] text-slate-500">
                    <span>{formatRunTime(r.created_at)}</span>
                    <span className="font-mono">{shortRunTag(r.run_id)}</span>
                  </div>

                  {(r.status === "queued" || r.status === "running") && (
                    <button
                      type="button"
                      onClick={async (e) => {
                        e.stopPropagation();
                        try {
                          await api.cancelRun(r.run_id);
                          await refresh();
                        } catch (err) {
                          setError(err?.message || String(err));
                        }
                      }}
                      className="inline-flex items-center gap-1 text-[10px] text-rose-300 hover:underline pt-1"
                    >
                      <XCircle className="w-3 h-3" />
                      Cancel Run
                    </button>
                  )}
                </div>
              );
            })
          )}
        </div>

        {/* Right: Run Detail Inspector */}
        <RunDetailInspector
          selected={selected}
          projectName={resolveProjectName(selected)}
          routeLabel={resolveRoute(selected)}
          onRunRefreshed={async (newDryRun) => {
            try {
              const list = await api.listRuns(filterProject);
              setRuns(list);
              if (newDryRun?.run_id) {
                const hit = list.find((item) => item.run_id === newDryRun.run_id);
                if (hit) setSelected(hit);
              }
            } catch (err) {
              setError(err?.message || String(err));
            }
          }}
        />
      </div>
    </div>
  );
}
