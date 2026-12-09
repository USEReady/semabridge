import React, { useState } from "react";
import { Link } from "react-router-dom";
import { ChevronDown, ChevronRight, AlertCircle, AlertTriangle } from "lucide-react";
import { routeLabel } from "../../lib/platformLabels";

export function ProjectsSummaryPanel({ projects = [], runs = [], onSelectProject }) {
  const [open, setOpen] = useState(true);

  const latestByProject = new Map();
  const latestMappingsByProject = new Map();
  for (const r of runs) {
    if (!latestByProject.has(r.project_id)) latestByProject.set(r.project_id, r);
    if (!latestMappingsByProject.has(r.project_id) && Array.isArray(r.summary?.mappings)) {
      latestMappingsByProject.set(r.project_id, r);
    }
  }

  let totalMeasures = 0;
  let convertedMeasures = 0;
  let aiMeasures = 0;
  let reportedProjects = 0;

  for (const p of projects) {
    const r = latestMappingsByProject.get(p.project_id) || latestByProject.get(p.project_id);
    const s = r?.summary || {};
    const mappings = Array.isArray(s.mappings) ? s.mappings : null;
    if (mappings && mappings.length > 0) {
      const biz = mappings.filter((m) => m.status !== "excluded");
      const ready = biz.filter((m) => m.status === "ready");
      const aiCnt = biz.filter((m) => m.ai_resolved).length;
      reportedProjects += 1;
      totalMeasures += biz.length;
      convertedMeasures += ready.length;
      aiMeasures += aiCnt;
    } else if (p.readiness_status === "deployed" && p.active_names && Object.keys(p.active_names).length > 0) {
      const cnt = Object.keys(p.active_names).length;
      reportedProjects += 1;
      totalMeasures += cnt;
      convertedMeasures += cnt;
    }
  }

  const convPct = totalMeasures > 0 ? Math.round((convertedMeasures / totalMeasures) * 100) : 0;
  const deployedCount = projects.filter((p) => p.readiness_status === "deployed" || Boolean(p.deployed_view_fqn)).length;
  const readyCount = projects.filter((p) => p.readiness_status === "ready" && !p.deployed_view_fqn).length;
  const draftCount = projects.filter((p) => !["deployed", "ready"].includes(p.readiness_status)).length;

  const totalRuns = runs.length;
  const okRuns = runs.filter((r) => r.status === "succeeded").length;
  const failedRuns = runs.filter((r) => r.status === "failed").length;
  const healthPct = totalRuns > 0 ? ((okRuns / totalRuns) * 100).toFixed(1) : "100.0";

  const attention = [];
  for (const p of projects) {
    const latest = latestByProject.get(p.project_id);
    if (latest?.status === "failed" || p.readiness_status === "dry_run_failed") {
      attention.push({
        id: p.project_id,
        name: p.name,
        kind: "error",
        text: latest?.error_message ? `Last run failed · ${String(latest.error_message).slice(0, 72)}` : "Last run failed",
        cta: "Open run",
        to: "/runs",
      });
    } else if (!latest && p.readiness_status !== "deployed") {
      attention.push({
        id: p.project_id,
        name: p.name,
        kind: "warn",
        text: "Draft · never synced",
        cta: "Finish setup",
        to: `/projects/${p.project_id}/wizard`,
      });
    }
  }

  const routeCounts = new Map();
  for (const p of projects) {
    const lbl = routeLabel(p);
    routeCounts.set(lbl, (routeCounts.get(lbl) || 0) + 1);
  }
  const routes = Array.from(routeCounts.entries()).sort((a, b) => b[1] - a[1]);
  const maxRoute = Math.max(1, ...routes.map((r) => r[1]));

  const cardStyle = {
    background: "var(--bg-surface)",
    border: "1px solid var(--border-main)",
    borderRadius: 14,
    padding: "16px 18px",
    boxShadow: "var(--shadow-card)",
  };

  return (
    <section className="space-y-3.5">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider"
        style={{ color: "var(--text-secondary)" }}
      >
        {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        Migration Summary
        <span className="normal-case font-normal tracking-normal ml-1" style={{ color: "var(--text-tertiary)" }}>
          · latest run of each project
        </span>
      </button>

      {open && (
        <div className="space-y-3.5">
          {/* 4 Executive KPI Cards */}
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3.5">
            <div style={cardStyle} className="space-y-2">
              <div className="text-[11px] font-semibold uppercase tracking-wider" style={{ color: "var(--text-tertiary)" }}>
                Measures Migrated
              </div>
              <div className="flex items-baseline gap-1">
                <span className="text-2xl font-bold" style={{ color: "var(--text-primary)" }}>{convertedMeasures}</span>
                <span className="text-sm font-medium" style={{ color: "var(--text-tertiary)" }}>/ {totalMeasures}</span>
              </div>
              <div className="w-full h-2 rounded-full overflow-hidden flex" style={{ background: "var(--bg-button)" }}>
                <div style={{ width: `${convPct}%`, background: "var(--color-success)" }} />
              </div>
              <div className="text-[11px]" style={{ color: "var(--text-secondary)" }}>
                <strong>{convPct}%</strong> converted · {reportedProjects} of {projects.length} projects reported
              </div>
            </div>

            <div style={cardStyle} className="space-y-1.5">
              <div className="text-[11px] font-semibold uppercase tracking-wider" style={{ color: "var(--text-tertiary)" }}>
                Projects &amp; Models
              </div>
              <div className="text-2xl font-bold" style={{ color: "var(--text-primary)" }}>{projects.length}</div>
              <div className="text-xs" style={{ color: "var(--text-secondary)" }}>
                {deployedCount} deployed · {readyCount} ready
              </div>
              <div className="text-[11px]" style={{ color: "var(--text-tertiary)" }}>
                {draftCount} draft / pending setup
              </div>
            </div>

            <div style={cardStyle} className="space-y-1.5">
              <div className="text-[11px] font-semibold uppercase tracking-wider" style={{ color: "var(--text-tertiary)" }}>
                AI Help
              </div>
              <div className="text-2xl font-bold" style={{ color: "var(--color-info)" }}>{aiMeasures}</div>
              <div className="text-xs" style={{ color: "var(--text-secondary)" }}>
                measures lifted with SIR AI resolver
              </div>
              <div className="text-[11px]" style={{ color: "var(--text-tertiary)" }}>
                Verified in DuckDB symbolic engine
              </div>
            </div>

            <div style={cardStyle} className="space-y-1.5">
              <div className="text-[11px] font-semibold uppercase tracking-wider" style={{ color: "var(--text-tertiary)" }}>
                Run Health · Recent
              </div>
              <div className="flex items-baseline gap-1.5">
                <span className="text-2xl font-bold" style={{ color: "var(--text-primary)" }}>{healthPct}%</span>
                <span className="text-xs" style={{ color: "var(--text-secondary)" }}>succeeded</span>
              </div>
              <div className="w-full h-2 rounded-full overflow-hidden" style={{ background: "var(--color-error-bg)" }}>
                <div style={{ width: `${healthPct}%`, background: "var(--color-success)", height: "100%" }} />
              </div>
              <div className="text-[11px]" style={{ color: "var(--text-secondary)" }}>
                {totalRuns} runs · <span style={{ color: failedRuns > 0 ? "var(--color-error)" : "var(--text-tertiary)", fontWeight: 600 }}>{failedRuns} failed</span>
              </div>
            </div>
          </div>

          {/* Needs Attention + By Route */}
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-3.5">
            <div style={cardStyle} className="lg:col-span-8 space-y-2.5">
              <div className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wider" style={{ color: "var(--text-tertiary)" }}>
                Needs Attention
                <span className="px-1.5 py-0.5 rounded-full text-[10px] font-bold" style={{ background: "var(--color-warning-bg)", color: "var(--color-warning)" }}>
                  {attention.length}
                </span>
              </div>
              {attention.length === 0 ? (
                <div className="text-xs py-2" style={{ color: "var(--color-success)" }}>
                  ✓ All projects are healthy with zero pending failures.
                </div>
              ) : (
                <div className="divide-y" style={{ borderColor: "var(--border-main)" }}>
                  {attention.slice(0, 4).map((it) => (
                    <div key={it.id} className="py-2 flex items-center justify-between gap-3 text-xs" style={{ borderColor: "var(--border-main)" }}>
                      <div className="flex items-center gap-2 min-w-0">
                        {it.kind === "error" ? (
                          <AlertCircle size={14} className="shrink-0" style={{ color: "var(--color-error)" }} />
                        ) : (
                          <AlertTriangle size={14} className="shrink-0" style={{ color: "var(--color-warning)" }} />
                        )}
                        <span className="font-semibold truncate" style={{ color: "var(--text-primary)" }}>{it.name}</span>
                        <span className="truncate" style={{ color: "var(--text-secondary)" }}>· {it.text}</span>
                      </div>
                      <Link
                        to={it.to}
                        onClick={() => onSelectProject(it.id)}
                        className="px-2.5 py-1 rounded-lg text-[11px] font-medium shrink-0"
                        style={{ background: "var(--bg-surface)", border: "1px solid var(--border-main)", color: "var(--text-primary)" }}
                      >
                        {it.cta}
                      </Link>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div style={cardStyle} className="lg:col-span-4 space-y-2.5">
              <div className="text-[11px] font-semibold uppercase tracking-wider" style={{ color: "var(--text-tertiary)" }}>
                By Route
              </div>
              {routes.length === 0 ? (
                <div className="text-xs" style={{ color: "var(--text-tertiary)" }}>No routes configured yet.</div>
              ) : (
                <div className="space-y-2.5 text-xs">
                  {routes.slice(0, 5).map(([lbl, cnt]) => (
                    <div key={lbl} className="grid grid-cols-12 items-center gap-2">
                      <span className="col-span-6 truncate" style={{ color: "var(--text-secondary)" }}>{lbl}</span>
                      <div className="col-span-5 h-2 rounded-full overflow-hidden" style={{ background: "var(--bg-button)" }}>
                        <div style={{ width: `${Math.round((cnt / maxRoute) * 100)}%`, height: "100%", background: "var(--accent-primary)", borderRadius: 999 }} />
                      </div>
                      <span className="col-span-1 text-right font-mono text-[11px]" style={{ color: "var(--text-tertiary)" }}>{cnt}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </section>
  );
}

