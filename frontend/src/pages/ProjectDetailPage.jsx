import React, { useEffect, useState } from "react";
import { useNavigate, useParams, Link } from "react-router-dom";
import { ArrowLeft, Eye, Play, Trash2, GitBranch, History } from "lucide-react";
import { api } from "../lib/api";
import { SyncScheduleCard } from "../components/SyncScheduleCard";
import { unlessCancelled } from "../lib/requestOptions";
import { useAbortableLoad } from "../hooks/useAbortableLoad";

export function ProjectDetailPage({ onRefresh, onSelectProject }) {
  const { projectId } = useParams();
  const navigate = useNavigate();
  const [project, setProject] = useState(null);
  const [runResult, setRunResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (projectId) onSelectProject(projectId);
  }, [projectId, onSelectProject]);

  useAbortableLoad(async (signal) => {
    if (!projectId) return;
    await api
      .getProject(projectId, { signal })
      .then(setProject, unlessCancelled((e) => setError(e.message)));
  }, projectId);

  const handleRun = async (kind) => {
    setBusy(true);
    setError("");
    try {
      const res = await api.triggerRun({ project_id: projectId, run_kind: kind });
      setRunResult(res);
      const updated = await api.getProject(projectId);
      setProject(updated);
      if (onRefresh) await onRefresh(projectId);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async () => {
    await api.deleteProject(projectId);
    if (onRefresh) await onRefresh();
    navigate("/projects");
  };

  if (!project) {
    return <div className="text-xs text-slate-400">{error || "Loading project..."}</div>;
  }

  return (
    <div className="max-w-5xl space-y-6 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-4">
        <div className="space-y-1">
          <Link
            to="/projects"
            className="inline-flex items-center gap-1 text-slate-400 hover:text-cyan-300"
          >
            <ArrowLeft className="w-3.5 h-3.5" />
            Back to Projects
          </Link>
          <h1 className="text-lg font-semibold text-slate-100">{project.name}</h1>
          <div className="font-mono text-[11px] text-slate-400">
            {project.project_id} · {project.source_plugin.toUpperCase()} →{" "}
            {project.target_plugin.toUpperCase()} · Status:{" "}
            <span className="text-cyan-300">{project.readiness_status}</span>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <Link
            to={`/projects/${project.project_id}/wizard`}
            className="inline-flex items-center gap-1 px-3 py-1.5 rounded bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-500/40 text-cyan-300 font-medium"
          >
            Open in Wizard
          </Link>
          <button
            type="button"
            disabled={busy}
            onClick={() => handleRun("dry_run")}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-100"
          >
            <Eye className="w-3.5 h-3.5 text-cyan-400" />
            Dry Run
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => handleRun("sync")}
            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded bg-emerald-600 hover:bg-emerald-500 text-white font-semibold"
          >
            <Play className="w-3.5 h-3.5" />
            Sync Now
          </button>
          <Link
            to="/map"
            className="inline-flex items-center gap-1 px-3 py-1.5 rounded bg-slate-900 border border-slate-800 text-slate-200 hover:bg-slate-800"
          >
            <GitBranch className="w-3.5 h-3.5 text-cyan-400" />
            Map
          </Link>
          <Link
            to="/history"
            className="inline-flex items-center gap-1 px-3 py-1.5 rounded bg-slate-900 border border-slate-800 text-slate-200 hover:bg-slate-800"
          >
            <History className="w-3.5 h-3.5 text-amber-400" />
            Snapshots ({project.snapshots?.length || 0})
          </Link>
          <button
            type="button"
            onClick={handleDelete}
            aria-label="Delete project"
            className="p-1.5 rounded bg-rose-950/60 hover:bg-rose-900/70 text-rose-300"
            title="Delete Project"
          >
            <Trash2 className="w-4 h-4" />
          </button>
        </div>
      </div>

      {error && (
        <div role="alert" className="p-3 rounded bg-rose-950/60 border border-rose-700/60 text-rose-200">
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div className="p-4 rounded-lg border border-slate-800 bg-slate-900/40 space-y-2">
          <div className="font-semibold text-cyan-300 uppercase tracking-wider">
            Source Configuration ({project.source_plugin})
          </div>
          {project.source_account_id && (
            <div className="font-mono text-[11px] text-emerald-300">
              Linked Vault Account: {project.source_account_id}
            </div>
          )}
          <pre className="p-2.5 rounded bg-slate-950 border border-slate-800 font-mono text-[11px] text-slate-300 overflow-x-auto">
            {JSON.stringify(project.source_config, null, 2)}
          </pre>
        </div>

        <div className="p-4 rounded-lg border border-slate-800 bg-slate-900/40 space-y-2">
          <div className="font-semibold text-amber-300 uppercase tracking-wider">
            Target Configuration ({project.target_plugin})
          </div>
          {project.target_account_id && (
            <div className="font-mono text-[11px] text-emerald-300">
              Linked Vault Account: {project.target_account_id}
            </div>
          )}
          <pre className="p-2.5 rounded bg-slate-950 border border-slate-800 font-mono text-[11px] text-slate-300 overflow-x-auto">
            {JSON.stringify(project.target_config, null, 2)}
          </pre>
        </div>
      </div>

      <SyncScheduleCard projectId={project.project_id} onRunCompleted={() => onRefresh && onRefresh(project.project_id)} />

      {runResult && (
        <div className="p-4 rounded-lg border border-emerald-500/40 bg-emerald-950/20 space-y-1 font-mono text-[11px]">
          <div className="text-emerald-300 font-semibold">
            Latest Execution: {runResult.run_kind.toUpperCase()} → {runResult.status}
          </div>
          {runResult.deployed_view && <div>Deployed View: {runResult.deployed_view}</div>}
        </div>
      )}
    </div>
  );
}

