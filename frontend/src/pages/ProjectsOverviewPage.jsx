import React, { useState } from "react";
import { Link } from "react-router-dom";
import { Play, Eye, CheckCircle2, AlertTriangle, Plus, Search, X, FolderOpen, ChevronDown, ChevronRight } from "lucide-react";
import { api } from "../lib/api";
import { unlessCancelled } from "../lib/requestOptions";
import { useAbortableLoad } from "../hooks/useAbortableLoad";
import { formatRunTime } from "../lib/runFormat";
import { ProjectsSummaryPanel } from "../components/projects/ProjectsSummaryPanel";
import { routeLabel } from "../lib/platformLabels";

export function ProjectsOverviewPage({ projects = [], onRefresh, onSelectProject }) {
  const [runs, setRuns] = useState([]);
  const [busyId, setBusyId] = useState(null);
  const [selectedRun, setSelectedRun] = useState(null);
  const [error, setError] = useState("");
  const [routeFilter, setRouteFilter] = useState("all");
  const [query, setQuery] = useState("");
  const [showDrafts, setShowDrafts] = useState(true);
  const [groupByCollection, setGroupByCollection] = useState(true);
  const [collapsedGroups, setCollapsedGroups] = useState({});

  const toggleGroup = (key) => setCollapsedGroups((prev) => ({ ...prev, [key]: !prev[key] }));

  // Reloads whenever the project list changes (runs reference projects).
  useAbortableLoad(async (signal) => {
    await api.listRuns("", { signal }).then(
      setRuns,
      unlessCancelled((err) => setError(`Could not load run history: ${err?.message || err}`))
    );
  }, projects);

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

  const latestByProject = new Map();
  for (const r of runs) {
    if (!latestByProject.has(r.project_id)) latestByProject.set(r.project_id, r);
  }

  const allRoutes = Array.from(new Set(projects.map(routeLabel))).sort();
  const draftCount = projects.filter((p) => !["deployed", "ready"].includes(p.readiness_status)).length;
  const getGroup = (p) => String(p.target_config?.project_group || "").trim();
  const hasAnyGroups = projects.some((p) => Boolean(getGroup(p)));

  const visibleProjects = projects.filter((p) => {
    if (!showDrafts && !["deployed", "ready"].includes(p.readiness_status)) return false;
    if (routeFilter !== "all" && routeLabel(p) !== routeFilter) return false;
    const q = query.trim().toLowerCase();
    if (
      q &&
      !p.name.toLowerCase().includes(q) &&
      !routeLabel(p).toLowerCase().includes(q) &&
      !getGroup(p).toLowerCase().includes(q)
    ) {
      return false;
    }
    return true;
  });

  const groupedSections = (() => {
    if (!groupByCollection || !hasAnyGroups) return [{ key: "__flat__", label: "", items: visibleProjects }];
    const map = new Map();
    visibleProjects.forEach((p) => {
      const g = getGroup(p) || "__standalone__";
      if (!map.has(g)) map.set(g, []);
      map.get(g).push(p);
    });
    return Array.from(map.entries()).map(([k, items]) => ({
      key: k,
      label: k === "__standalone__" ? "Standalone Projects" : k,
      items,
    }));
  })();

  return (
    <div className="space-y-5 max-w-7xl mx-auto">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight" style={{ color: "var(--text-primary)" }}>
            Projects
          </h1>
          <p className="text-xs mt-0.5" style={{ color: "var(--text-secondary)" }}>
            {projects.length} project{projects.length === 1 ? "" : "s"}
          </p>
        </div>
        <Link
          to="/projects/new"
          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-semibold text-white transition-opacity hover:opacity-95"
          style={{ background: "var(--accent-primary)" }}
        >
          <Plus className="w-3.5 h-3.5" />
          New Sync Project
        </Link>
      </div>

      {error && (
        <div role="alert"
          className="p-3 rounded-xl text-xs"
          style={{ background: "var(--color-error-bg)", border: "1px solid var(--color-error)", color: "var(--color-error)" }}
        >
          {error}
        </div>
      )}

      {projects.length > 0 && (
        <ProjectsSummaryPanel
          projects={projects}
          runs={runs}
          onSelectProject={onSelectProject}
        />
      )}

      {projects.length > 0 && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-4 text-[11px]" style={{ color: "var(--text-secondary)" }}>
            <span className="inline-flex items-center gap-1.5"><span className="w-2 h-2 rounded-full" style={{ background: "var(--color-success)" }} /> converted cleanly</span>
            <span className="inline-flex items-center gap-1.5"><span className="w-2 h-2 rounded-full" style={{ background: "var(--color-info)" }} /> converted with ai help</span>
            <span className="inline-flex items-center gap-1.5"><span className="w-2 h-2 rounded-full" style={{ background: "var(--color-warning)" }} /> needs review</span>
            <span className="inline-flex items-center gap-1.5"><span className="w-2 h-2 rounded-full" style={{ background: "var(--color-error)" }} /> failed / blocked</span>
          </div>

          <div className="flex flex-wrap items-center gap-2.5 text-xs">
            <select aria-label="Filter by route"
              value={routeFilter}
              onChange={(e) => setRouteFilter(e.target.value)}
              className="rounded-lg px-3 py-2 text-xs"
              style={{ background: "var(--bg-surface)", border: "1px solid var(--border-main)", color: "var(--text-primary)" }}
            >
              <option value="all">Route: All</option>
              {allRoutes.map((r) => <option key={r} value={r}>{r}</option>)}
            </select>

            <div className="relative flex-1 min-w-[220px] max-w-md">
              <Search size={14} className="absolute left-3 top-2.5" style={{ color: "var(--text-tertiary)" }} />
              <input aria-label="Search projects"
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search projects by name or route…"
                className="w-full rounded-lg pl-9 pr-3 py-2 text-xs"
                style={{ background: "var(--bg-surface)", border: "1px solid var(--border-main)", color: "var(--text-primary)", outline: "none" }}
              />
            </div>

            <label
              className="inline-flex items-center gap-2 px-3 py-2 rounded-lg cursor-pointer select-none"
              style={{ background: "var(--bg-surface)", border: "1px solid var(--border-main)", color: "var(--text-primary)" }}
            >
              <input type="checkbox" checked={showDrafts} onChange={(e) => setShowDrafts(e.target.checked)} />
              <span>Show drafts ({draftCount})</span>
            </label>

            {hasAnyGroups && (
              <label
                className="inline-flex items-center gap-2 px-3 py-2 rounded-lg cursor-pointer select-none"
                style={{ background: "var(--bg-surface)", border: "1px solid var(--border-main)", color: "var(--text-primary)" }}
              >
                <input type="checkbox" checked={groupByCollection} onChange={(e) => setGroupByCollection(e.target.checked)} />
                <span>Group by Collection</span>
              </label>
            )}
          </div>
        </div>
      )}

      {projects.length === 0 ? (
        <div
          className="rounded-2xl p-10 text-center space-y-3"
          style={{ background: "var(--bg-surface)", border: "1px solid var(--border-main)", boxShadow: "var(--shadow-card)" }}
        >
          <div className="text-sm font-semibold" style={{ color: "var(--text-primary)" }}>
            No semantic sync projects registered yet
          </div>
          <p className="text-xs max-w-md mx-auto" style={{ color: "var(--text-secondary)" }}>
            Connect Power BI (.pbix), Microsoft Fabric, or Tableau to Snowflake Semantic Views or Databricks Unity Catalog Metric Views.
          </p>
          <Link
            to="/projects/new"
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-semibold text-white"
            style={{ background: "var(--accent-primary)" }}
          >
            Launch Sync Wizard
          </Link>
        </div>
      ) : (
        <div
          className="rounded-2xl overflow-hidden"
          style={{ background: "var(--bg-surface)", border: "1px solid var(--border-main)", boxShadow: "var(--shadow-card)" }}
        >
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr
                  className="text-[11px] font-semibold uppercase tracking-wider"
                  style={{ borderBottom: "1px solid var(--border-main)", background: "var(--bg-app)", color: "var(--text-tertiary)" }}
                >
                  <th className="py-3 px-4">Project</th>
                  <th className="py-3 px-4">Route</th>
                  <th className="py-3 px-4">Last Run</th>
                  <th className="py-3 px-4">Readiness</th>
                  <th className="py-3 px-4">Deployed Object</th>
                  <th className="py-3 px-4 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="text-xs">
                {groupedSections.map((sec) => {
                  const isCollapsed = Boolean(collapsedGroups[sec.key]);
                  const deployedCnt = sec.items.filter((x) => x.readiness_status === "deployed" || Boolean(x.deployed_view_fqn)).length;
                  return (
                    <React.Fragment key={sec.key}>
                      {sec.label && (
                        <tr style={{ background: "var(--bg-app)", borderBottom: "1px solid var(--border-main)" }}>
                          <td colSpan={6} className="p-0">
                            <button
                              type="button"
                              aria-expanded={!isCollapsed}
                              onClick={() => toggleGroup(sec.key)}
                              className="w-full py-2.5 px-4 flex items-center justify-between gap-2 text-left cursor-pointer select-none"
                            >
                              <div className="flex items-center gap-2 font-semibold" style={{ color: "var(--text-primary)" }}>
                                {isCollapsed ? <ChevronRight className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
                                <FolderOpen className="w-3.5 h-3.5" style={{ color: "var(--accent-primary)" }} />
                                <span>{sec.label}</span>
                                <span className="text-[11px] font-normal" style={{ color: "var(--text-tertiary)" }}>
                                  ({sec.items.length} model{sec.items.length === 1 ? "" : "s"})
                                </span>
                              </div>
                              <span className="text-[11px] font-mono" style={{ color: "var(--color-success)" }}>
                                {deployedCnt}/{sec.items.length} deployed
                              </span>
                            </button>
                          </td>
                        </tr>
                      )}
                      {!isCollapsed &&
                        sec.items.map((p) => {
                  const latest = latestByProject.get(p.project_id);
                  const isOk = p.readiness_status === "deployed" || p.readiness_status === "ready";
                  const isFail = p.readiness_status === "dry_run_failed";
                  return (
                    <tr key={p.project_id} style={{ borderBottom: "1px solid var(--border-main)" }}>
                      <td className="py-3.5 px-4">
                        <Link
                          to={`/projects/${p.project_id}`}
                          onClick={() => onSelectProject(p.project_id)}
                          className="font-semibold hover:underline"
                          style={{ color: "var(--text-primary)" }}
                        >
                          {p.name}
                        </Link>
                        {p.description && (
                          <div className="text-[11px] truncate max-w-xs" style={{ color: "var(--text-tertiary)" }}>
                            {p.description}
                          </div>
                        )}
                      </td>
                      <td className="py-3.5 px-4 font-mono text-[11px]" style={{ color: "var(--text-secondary)" }}>
                        {routeLabel(p)}
                      </td>
                      <td className="py-3.5 px-4 text-[11px]" style={{ color: "var(--text-secondary)" }}>
                        {latest ? (
                          <span className="inline-flex items-center gap-1.5">
                            <span
                              className="w-2 h-2 rounded-full"
                              style={{ background: latest.status === "succeeded" ? "var(--color-success)" : latest.status === "failed" ? "var(--color-error)" : "var(--color-warning)" }}
                            />
                            {formatRunTime(latest.created_at)}
                          </span>
                        ) : (
                          <span style={{ color: "var(--text-tertiary)" }}>Never run</span>
                        )}
                      </td>
                      <td className="py-3.5 px-4">
                        <span
                          className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-medium"
                          style={{
                            background: isOk ? "var(--color-success-bg)" : isFail ? "var(--color-error-bg)" : "var(--bg-button)",
                            color: isOk ? "var(--color-success)" : isFail ? "var(--color-error)" : "var(--text-secondary)",
                          }}
                        >
                          {isOk ? <CheckCircle2 className="w-3 h-3" /> : <AlertTriangle className="w-3 h-3" />}
                          {p.readiness_status}
                        </span>
                      </td>
                      <td className="py-3.5 px-4 font-mono text-[11px]" style={{ color: "var(--text-secondary)" }}>
                        {p.deployed_view_fqn || "—"}
                      </td>
                      <td className="py-3.5 px-4 text-right whitespace-nowrap space-x-1.5">
                        <Link
                          to={`/projects/${p.project_id}/wizard`}
                          onClick={() => onSelectProject(p.project_id)}
                          className="inline-flex items-center px-2.5 py-1 rounded-lg text-[11px] font-medium"
                          style={{ background: "var(--bg-app)", border: "1px solid var(--border-main)", color: "var(--text-primary)" }}
                        >
                          Wizard
                        </Link>
                        <button
                          type="button"
                          disabled={busyId !== null}
                          onClick={() => handleRun(p.project_id, "dry_run")}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-medium"
                          style={{ background: "var(--bg-app)", border: "1px solid var(--border-main)", color: "var(--text-primary)" }}
                        >
                          <Eye className="w-3 h-3" style={{ color: "var(--color-info)" }} />
                          {busyId === `${p.project_id}:dry_run` ? "Checking…" : "Dry Run"}
                        </button>
                        <button
                          type="button"
                          disabled={busyId !== null}
                          onClick={() => handleRun(p.project_id, "sync")}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-semibold text-white"
                          style={{ background: "var(--accent-primary)" }}
                        >
                          <Play className="w-3 h-3" />
                          {busyId === `${p.project_id}:sync` ? "Syncing…" : "Sync"}
                        </button>
                      </td>
                    </tr>
                  );
                })}
                    </React.Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {selectedRun && (
        <div
          className="rounded-2xl p-4 space-y-3 text-xs"
          style={{ background: "var(--bg-surface)", border: "1px solid var(--border-main)", boxShadow: "var(--shadow-card)" }}
        >
          <div className="flex items-center justify-between flex-wrap gap-2">
            <h2 className="font-semibold uppercase tracking-wider" style={{ color: "var(--accent-primary)" }}>
              Latest Run Inspection ({selectedRun.run_kind.toUpperCase()} · {selectedRun.status})
            </h2>
            <button type="button" onClick={() => setSelectedRun(null)} style={{ color: "var(--text-secondary)" }}>
              <X size={15} />
            </button>
          </div>
          {selectedRun.mappings?.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-xs text-left border-collapse">
                <thead>
                  <tr style={{ borderBottom: "1px solid var(--border-main)", color: "var(--text-tertiary)" }}>
                    <th className="py-1.5 pr-4">Source Measure</th>
                    <th className="py-1.5 pr-4">Target Field</th>
                    <th className="py-1.5 pr-4">Change</th>
                    <th className="py-1.5">Status</th>
                  </tr>
                </thead>
                <tbody className="font-mono text-[11px]">
                  {selectedRun.mappings.map((m) => (
                    <tr key={m.metric_id} style={{ borderBottom: "1px solid var(--border-main)" }}>
                      <td className="py-1.5 pr-4" style={{ color: "var(--text-primary)" }}>{m.source_name}</td>
                      <td className="py-1.5 pr-4" style={{ color: "var(--color-info)" }}>{m.target_field}</td>
                      <td className="py-1.5 pr-4">{m.change_state || (m.dirty ? "modified" : "unchanged")}</td>
                      <td className="py-1.5">{m.status}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
