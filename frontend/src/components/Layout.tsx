import React, { useState } from 'react';
import {
  LayoutDashboard,
  PlusCircle,
  GitBranch,
  Code2,
  Database,
  ArrowRightLeft,
  BarChart3,
  Rocket,
  ClipboardCheck,
  History,
  Settings,
  Menu,
  X,
  Layers,
} from 'lucide-react';
import type { MigrationRun, NavPage } from '../types';
import { StatusBadge } from './StatusBadge';

interface LayoutProps {
  activePage: NavPage;
  onNavigate: (page: NavPage) => void;
  runs: MigrationRun[];
  selectedRun: MigrationRun | null;
  onSelectRun: (runId: string) => void;
  children: React.ReactNode;
}

const NAV_ITEMS: Array<{ id: NavPage; label: string; icon: React.ComponentType<{ className?: string }> }> = [
  { id: 'overview', label: 'Overview', icon: LayoutDashboard },
  { id: 'new-migration', label: 'New Migration', icon: PlusCircle },
  { id: 'bulk-migration', label: 'Bulk Migration', icon: Layers },
  { id: 'pipeline', label: 'Migration Pipeline', icon: GitBranch },
  { id: 'code-explorer', label: 'Code Flow Explorer', icon: Code2 },
  { id: 'extraction', label: 'Data Extraction', icon: Database },
  { id: 'transfer', label: 'Data Transfer', icon: ArrowRightLeft },
  { id: 'dashboard', label: 'Dashboard Conversion', icon: BarChart3 },
  { id: 'deployment', label: 'Databricks Deployment', icon: Rocket },
  { id: 'validation', label: 'Validation & Reports', icon: ClipboardCheck },
  { id: 'history', label: 'Migration History', icon: History },
  { id: 'settings', label: 'Settings', icon: Settings },
];

export function Layout({
  activePage,
  onNavigate,
  runs,
  selectedRun,
  onSelectRun,
  children,
}: LayoutProps) {
  const [mobileOpen, setMobileOpen] = useState(false);

  const sidebarContent = (
    <div className="flex h-full flex-col bg-[#11141a] border-r border-[#272d3a]">
      <div className="px-4 py-4 border-b border-[#272d3a]">
        <div className="min-w-0">
          <div className="text-sm font-semibold tracking-tight text-zinc-100 truncate">
            Migrato
          </div>
          <div className="text-[11px] text-zinc-400 truncate">
            PBIX → Databricks
          </div>
        </div>
      </div>

      <nav className="flex-1 overflow-y-auto px-2.5 py-3 space-y-0.5">
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const active = activePage === item.id;
          return (
            <button
              key={item.id}
              onClick={() => {
                onNavigate(item.id);
                setMobileOpen(false);
              }}
              className={`w-full flex items-center gap-2.5 px-3 py-2 rounded-md text-xs font-medium transition-colors ${active
                  ? 'bg-[#1c212b] text-zinc-100 border border-[#353d4d]'
                  : 'text-zinc-400 hover:text-zinc-200 hover:bg-[#161a22] border border-transparent'
                }`}
            >
              <Icon className={`h-4 w-4 shrink-0 ${active ? 'text-orange-400' : 'text-zinc-500'}`} />
              <span className="truncate">{item.label}</span>
            </button>
          );
        })}
      </nav>

      <div className="p-3 border-t border-[#272d3a] text-[11px] text-zinc-500">
        <div className="flex items-center justify-between">
          <span>Engine</span>
          <span className="text-zinc-300 font-mono">FastAPI + PBIXRay</span>
        </div>
      </div>
    </div>
  );

  return (
    <div className="min-h-screen flex bg-[#0b0d10] text-zinc-100">
      {/* Desktop Sidebar */}
      <aside className="hidden lg:block w-60 shrink-0 sticky top-0 h-screen">
        {sidebarContent}
      </aside>

      {/* Mobile Drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 lg:hidden flex">
          <div className="w-64 h-full">{sidebarContent}</div>
          <div
            className="flex-1 bg-black/60"
            onClick={() => setMobileOpen(false)}
          />
        </div>
      )}

      {/* Main Content */}
      <div className="flex-1 flex flex-col min-w-0">
        <header className="sticky top-0 z-30 h-14 bg-[#11141a]/95 backdrop-blur border-b border-[#272d3a] px-4 lg:px-6 flex items-center justify-between gap-4">
          <div className="flex items-center gap-3 min-w-0">
            <button
              onClick={() => setMobileOpen(!mobileOpen)}
              className="lg:hidden p-1.5 rounded-md border border-[#272d3a] text-zinc-300 hover:bg-[#1c212b]"
              aria-label="Toggle navigation"
            >
              {mobileOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
            </button>
            <h1 className="text-sm font-semibold text-zinc-100 truncate">
              {NAV_ITEMS.find((n) => n.id === activePage)?.label}
            </h1>
          </div>

          <div className="flex items-center gap-3">
            {runs.length > 0 && (
              <div className="flex items-center gap-2">
                <span className="hidden sm:inline text-xs text-zinc-400">Active Run:</span>
                <select
                  value={selectedRun?.run_id || ''}
                  onChange={(e) => onSelectRun(e.target.value)}
                  className="bg-[#161a22] border border-[#272d3a] rounded-md px-2.5 py-1.5 text-xs text-zinc-200 focus:outline-none focus:border-orange-500/60 max-w-[240px]"
                >
                  {runs.map((r) => (
                    <option key={r.run_id} value={r.run_id}>
                      {r.pbix_name} ({r.schema}) [{r.run_id}]
                    </option>
                  ))}
                </select>
                {selectedRun && <StatusBadge status={selectedRun.status} />}
              </div>
            )}
          </div>
        </header>

        <main className="flex-1 p-4 lg:p-6 max-w-[1600px] w-full mx-auto">
          {children}
        </main>
      </div>
    </div>
  );
}
