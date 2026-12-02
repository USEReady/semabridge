import React, { useState } from "react";
import { NavLink, Link } from "react-router-dom";
import {
  Boxes,
  PlusCircle,
  PlayCircle,
  Activity,
  Sparkles,
  BookOpen,
  Scale,
  Zap,
  CheckCircle2,
  ArrowLeftRight,
  GitBranch,
  History,
  Settings,
  Server,
  Cpu,
  PanelLeftClose,
  PanelLeftOpen,
} from "lucide-react";

const WORKSPACE_NAV = [
  { to: "/projects", label: "Projects", icon: Boxes },
  { to: "/projects/new", label: "New Sync Wizard", icon: PlusCircle },
  { to: "/runs", label: "Runs & Queue", icon: PlayCircle },
  { to: "/drift", label: "Drift Monitoring", icon: Activity },
  { to: "/ask", label: "Ask AI", icon: Sparkles },
];

const SEMANTIC_LAYER_NAV = [
  { to: "/ontology", label: "Explorer & Linter", icon: BookOpen },
  { to: "/metric-comparator", label: "Metric Comparator", icon: Scale },
  { to: "/blast-radius", label: "Blast Radius", icon: Zap },
  { to: "/bi-truth", label: "BI-Truth Suite", icon: CheckCircle2 },
  { to: "/cross-platform", label: "Cross-Platform", icon: ArrowLeftRight },
  { to: "/map", label: "Model Map", icon: GitBranch },
  { to: "/history", label: "History & Compare", icon: History },
];

export function AppShell({
  runtime,
  projects = [],
  activeProjectId,
  onSelectProject,
  children,
}) {
  const [collapsed, setCollapsed] = useState(false);

  const renderLink = ({ to, label, icon: Icon }) => (
    <NavLink
      key={to}
      to={to}
      end={to === "/projects"}
      title={collapsed ? label : undefined}
      className={({ isActive }) =>
        `flex items-center gap-2.5 px-3 py-1.5 rounded-md text-xs font-medium transition-colors ${
          isActive
            ? "bg-cyan-500/15 text-cyan-300 border border-cyan-500/30"
            : "text-slate-400 hover:text-slate-100 hover:bg-slate-800/60 border border-transparent"
        }`
      }
    >
      <Icon className="w-4 h-4 shrink-0" />
      {!collapsed && <span className="truncate">{label}</span>}
    </NavLink>
  );

  return (
    <div className="min-h-screen flex bg-slate-950 text-slate-100">
      {/* Sidebar */}
      <aside
        className={`${
          collapsed ? "w-16" : "w-64"
        } shrink-0 border-r border-slate-800/90 bg-slate-900/50 flex flex-col transition-all duration-150`}
      >
        <div className="h-14 px-3.5 border-b border-slate-800/90 flex items-center justify-between gap-2">
          <Link to="/projects" className="flex items-center gap-2.5 min-w-0">
            <div className="w-7 h-7 shrink-0 rounded-md bg-cyan-500/15 border border-cyan-400/40 flex items-center justify-center text-cyan-300 font-mono text-xs font-bold">
              SB
            </div>
            {!collapsed && (
              <div className="min-w-0">
                <div className="text-sm font-semibold tracking-tight text-slate-100 truncate">
                  SemaBridge
                </div>
                <div className="text-[10px] font-mono text-slate-400 truncate">
                  SIR Semantic Compiler
                </div>
              </div>
            )}
          </Link>
          <button
            type="button"
            onClick={() => setCollapsed((v) => !v)}
            title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            className="p-1 rounded text-slate-400 hover:text-slate-200 hover:bg-slate-800"
          >
            {collapsed ? (
              <PanelLeftOpen className="w-4 h-4" />
            ) : (
              <PanelLeftClose className="w-4 h-4" />
            )}
          </button>
        </div>

        <nav className="p-2.5 space-y-4 flex-1 overflow-y-auto">
          <div className="space-y-0.5">
            {!collapsed && (
              <div className="px-3 pb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                Workspace
              </div>
            )}
            {WORKSPACE_NAV.map(renderLink)}
          </div>

          <div className="space-y-0.5 pt-2 border-t border-slate-800/70">
            {!collapsed && (
              <div className="px-3 pb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                Semantic Layer
              </div>
            )}
            {SEMANTIC_LAYER_NAV.map(renderLink)}
          </div>
        </nav>

        {/* Footer: Settings + Host Profile */}
        <div className="p-2.5 border-t border-slate-800/90 space-y-2">
          {renderLink({ to: "/settings", label: "Settings & Accounts", icon: Settings })}

          {!collapsed && runtime && (
            <div className="p-2.5 rounded-lg bg-slate-900 border border-slate-800 space-y-1 text-[11px]">
              <div className="flex items-center justify-between text-slate-400">
                <span className="inline-flex items-center gap-1">
                  <Server className="w-3 h-3 text-emerald-400" />
                  Profile
                </span>
                <span className="font-mono text-emerald-300">{runtime.profile}</span>
              </div>
              <div className="flex items-center justify-between text-slate-400">
                <span className="inline-flex items-center gap-1">
                  <Cpu className="w-3 h-3 text-cyan-400" />
                  Host LLM
                </span>
                <span className="font-mono text-slate-200 truncate max-w-[110px]">
                  {runtime.llm_provider}
                </span>
              </div>
              {runtime.auto_bound_endpoint && (
                <div className="pt-1 border-t border-slate-800 text-[10px] text-cyan-300 font-mono">
                  Auto-bound: {runtime.auto_bound_endpoint.toUpperCase()}
                </div>
              )}
            </div>
          )}
        </div>
      </aside>

      {/* Main Content */}
      <div className="flex-1 flex flex-col min-w-0">
        <header className="h-14 px-6 border-b border-slate-800/90 bg-slate-950/80 flex items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <span className="text-xs font-medium text-slate-400">Active Project:</span>
            <select
              value={activeProjectId || ""}
              onChange={(e) => onSelectProject(e.target.value)}
              className="rounded-md bg-slate-900 border border-slate-700 px-3 py-1.5 text-xs font-medium text-slate-100 focus:border-cyan-400 focus:outline-none min-w-[250px]"
            >
              {projects.length === 0 ? (
                <option value="">No projects yet — create one in Wizard</option>
              ) : (
                projects.map((p) => (
                  <option key={p.project_id} value={p.project_id}>
                    {p.name} ({p.source_plugin.toUpperCase()} → {p.target_plugin.toUpperCase()})
                  </option>
                ))
              )}
            </select>
          </div>

          <div className="flex items-center gap-3 text-xs">
            <Link
              to="/settings"
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded bg-slate-900 hover:bg-slate-800 border border-slate-800 text-slate-300"
            >
              <Settings className="w-3.5 h-3.5 text-cyan-400" />
              Accounts &amp; Settings
            </Link>
            {runtime?.actor && (
              <span className="px-2 py-0.5 rounded bg-slate-900 border border-slate-800 font-mono text-[11px] text-slate-300">
                {runtime.actor.provider}:{runtime.actor.display_name}
              </span>
            )}
          </div>
        </header>

        <main className="flex-1 p-6 overflow-y-auto">{children}</main>
      </div>
    </div>
  );
}
