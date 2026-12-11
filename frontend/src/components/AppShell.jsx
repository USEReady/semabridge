import React, { useEffect, useState } from "react";
import { NavLink, Link, useLocation } from "react-router-dom";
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
  Sun,
  Moon,
  Compass,
  Layers,
} from "lucide-react";

const WORKSPACE_NAV = [
  { to: "/projects", label: "Projects", icon: Boxes },
  { to: "/projects/new", label: "New Sync Wizard", icon: PlusCircle },
  { to: "/runs", label: "Runs & Queue", icon: PlayCircle },
  { to: "/drift", label: "Drift Monitoring", icon: Activity },
  { to: "/advisor", label: "Migration Advisor", icon: Compass },
  { to: "/ask", label: "Ask AI", icon: Sparkles },
];

const SEMANTIC_LAYER_NAV = [
  { to: "/ontology", label: "Explorer & Linter", icon: BookOpen },
  { to: "/power-query", label: "Power Query Studio", icon: Layers },
  { to: "/metric-comparator", label: "Metric Comparator", icon: Scale },
  { to: "/blast-radius", label: "Blast Radius", icon: Zap },
  { to: "/bi-truth", label: "BI-Truth Suite", icon: CheckCircle2 },
  { to: "/cross-platform", label: "Cross-Platform", icon: ArrowLeftRight },
  { to: "/map", label: "Model Map", icon: GitBranch },
  { to: "/history", label: "History & Compare", icon: History },
];

const ROUTE_LABELS = {
  projects: "Projects",
  runs: "Runs & Queue",
  drift: "Drift Monitoring",
  advisor: "Migration Advisor",
  ask: "Ask AI",
  ontology: "Explorer & Linter",
  "power-query": "Power Query Studio",
  "metric-comparator": "Metric Comparator",
  "blast-radius": "Blast Radius",
  "bi-truth": "BI-Truth Suite",
  "cross-platform": "Cross-Platform",
  map: "Model Map",
  history: "History & Compare",
  settings: "Settings & Accounts",
};

export function AppShell({
  runtime,
  projects = [],
  activeProjectId,
  onSelectProject,
  notice = "",
  onDismissNotice,
  children,
}) {
  const [collapsed, setCollapsed] = useState(false);
  const [theme, setTheme] = useState(() => {
    const saved = localStorage.getItem("semabridge-theme");
    return saved === "dark" || saved === "light" ? saved : "light";
  });
  const location = useLocation();

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    document.documentElement.classList.toggle("dark", theme === "dark");
    localStorage.setItem("semabridge-theme", theme);
  }, [theme]);

  const firstSeg = location.pathname.split("/").filter(Boolean)[0] || "projects";
  const pageTitle = ROUTE_LABELS[firstSeg] || "SemaBridge";
  const isLight = theme === "light";

  const renderLink = ({ to, label, icon: Icon }) => (
    <NavLink
      key={to}
      to={to}
      end={to === "/projects"}
      title={collapsed ? label : undefined}
      className="flex items-center gap-2.5 px-3 py-2 rounded-lg text-[13px] font-medium transition-colors"
      style={({ isActive }) => ({
        background: isActive ? "var(--sidebar-active)" : "transparent",
        color: isActive ? "#FFFFFF" : "rgba(255, 255, 255, 0.78)",
        fontWeight: isActive ? 600 : 500,
      })}
    >
      <Icon className="w-4 h-4 shrink-0" />
      {!collapsed && <span className="truncate">{label}</span>}
    </NavLink>
  );

  return (
    <div className="min-h-screen flex" style={{ backgroundColor: "var(--bg-app)", color: "var(--text-primary)" }}>
      <aside
        className={`${collapsed ? "w-16" : "w-60"} shrink-0 flex flex-col transition-all duration-150`}
        style={{ backgroundColor: "var(--sidebar-bg)", borderRight: "1px solid var(--sidebar-border)", color: "#FFFFFF" }}
      >
        <div className="h-16 px-3.5 flex items-center justify-between gap-2" style={{ borderBottom: "1px solid var(--sidebar-border)" }}>
          <Link to="/projects" className="flex items-center gap-2.5 min-w-0">
            <div
              className="w-8 h-8 shrink-0 rounded-lg flex items-center justify-center font-mono text-xs font-bold text-white"
              style={{
                background: isLight ? "#D9593D" : "rgba(99, 102, 241, 0.25)",
                border: isLight ? "none" : "1px solid rgba(129, 140, 248, 0.45)",
              }}
            >
              SB
            </div>
            {!collapsed && (
              <div className="min-w-0">
                <div className="text-[15px] font-bold tracking-tight text-white truncate">SemaBridge</div>
                <div className="text-[10px] font-mono truncate" style={{ color: "rgba(255, 255, 255, 0.58)" }}>
                  SIR Semantic Compiler
                </div>
              </div>
            )}
          </Link>
          <button
            type="button"
            onClick={() => setCollapsed((v) => !v)}
            title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            className="p-1.5 rounded-lg transition-colors"
            style={{ color: "rgba(255, 255, 255, 0.72)" }}
          >
            {collapsed ? <PanelLeftOpen className="w-4 h-4" /> : <PanelLeftClose className="w-4 h-4" />}
          </button>
        </div>

        <nav className="p-2.5 space-y-4 flex-1 overflow-y-auto">
          <div className="space-y-0.5">
            {!collapsed && (
              <div className="px-3 pb-1 text-[10.5px] font-semibold uppercase tracking-wider" style={{ color: "rgba(255, 255, 255, 0.45)" }}>
                Workspace
              </div>
            )}
            {WORKSPACE_NAV.map(renderLink)}
          </div>

          <div className="space-y-0.5 pt-3" style={{ borderTop: "1px solid var(--sidebar-border)" }}>
            {!collapsed && (
              <div className="px-3 pb-1 text-[10.5px] font-semibold uppercase tracking-wider" style={{ color: "rgba(255, 255, 255, 0.45)" }}>
                Semantic Layer
              </div>
            )}
            {SEMANTIC_LAYER_NAV.map(renderLink)}
          </div>
        </nav>

        <div className="p-2.5 space-y-2" style={{ borderTop: "1px solid var(--sidebar-border)" }}>
          {renderLink({ to: "/settings", label: "Settings & Accounts", icon: Settings })}
          {!collapsed && runtime && (
            <div className="p-2.5 rounded-lg space-y-1 text-[11px]" style={{ background: "rgba(255, 255, 255, 0.06)", border: "1px solid rgba(255, 255, 255, 0.10)" }}>
              <div className="flex items-center justify-between" style={{ color: "rgba(255, 255, 255, 0.72)" }}>
                <span className="inline-flex items-center gap-1"><Server className="w-3 h-3 text-emerald-400" />Profile</span>
                <span className="font-mono text-emerald-300">{runtime.profile}</span>
              </div>
              <div className="flex items-center justify-between" style={{ color: "rgba(255, 255, 255, 0.72)" }}>
                <span className="inline-flex items-center gap-1"><Cpu className="w-3 h-3" style={{ color: "#93C5FD" }} />Host LLM</span>
                <span className="font-mono text-white truncate max-w-[110px]">{runtime.llm_provider}</span>
              </div>
            </div>
          )}
        </div>
      </aside>

      <div className="sb-content flex-1 flex flex-col min-w-0">
        <header className="h-16 px-6 flex items-center justify-between gap-4 shrink-0" style={{ backgroundColor: "var(--bg-surface)", borderBottom: "1px solid var(--border-main)" }}>
          <div className="flex items-center gap-4 min-w-0">
            <span className="text-sm font-semibold truncate" style={{ color: "var(--text-primary)" }}>{pageTitle}</span>
            <span style={{ color: "var(--border-main)" }}>|</span>
            <div className="flex items-center gap-2 min-w-0">
              <span className="text-xs font-medium shrink-0" style={{ color: "var(--text-secondary)" }}>Active Project:</span>
              <select aria-label="Active project"
                value={activeProjectId || ""}
                onChange={(e) => onSelectProject(e.target.value)}
                className="rounded-lg px-3 py-1.5 text-xs font-medium focus:outline-none min-w-[230px]"
                style={{ backgroundColor: "var(--bg-input)", border: "1px solid var(--border-main)", color: "var(--text-primary)" }}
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
          </div>

          <div className="flex items-center gap-2.5 text-xs shrink-0">
            <button
              type="button"
              onClick={() => setTheme((t) => (t === "light" ? "dark" : "light"))}
              title={isLight ? "Switch to Dark Mode" : "Switch to Light Mode"}
              aria-label={isLight ? "Switch to Dark Mode" : "Switch to Light Mode"}
              className="inline-flex items-center justify-center w-9 h-9 rounded-lg transition-colors"
              style={{ backgroundColor: "var(--bg-button)", border: "1px solid var(--border-main)", color: "var(--text-primary)" }}
            >
              {isLight ? <Moon className="w-4 h-4" /> : <Sun className="w-4 h-4" />}
            </button>
            <Link
              to="/settings"
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg font-medium transition-colors"
              style={{ backgroundColor: "var(--bg-button)", border: "1px solid var(--border-main)", color: "var(--text-primary)" }}
            >
              <Settings className="w-3.5 h-3.5" style={{ color: "var(--accent-primary)" }} />
              Accounts &amp; Settings
            </Link>
          </div>
        </header>

        <main className="flex-1 p-6 overflow-y-auto" style={{ backgroundColor: "var(--bg-app)" }}>
          {notice && (
            <div
              role="alert"
              className="mb-4 flex items-start justify-between gap-3 px-4 py-2.5 rounded-lg text-xs"
              style={{ background: "var(--color-error-bg)", border: "1px solid var(--color-error)", color: "var(--color-error)" }}
            >
              <span>{notice}</span>
              {onDismissNotice && (
                <button type="button" onClick={onDismissNotice} aria-label="Dismiss error" className="font-semibold">
                  ×
                </button>
              )}
            </div>
          )}
          {children}
        </main>
      </div>
    </div>
  );
}
