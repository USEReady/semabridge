import React, { useEffect, useState } from 'react';
import {
  Activity,
  AlertCircle,
  BarChart3,
  CheckCircle2,
  Clock,
  Database,
  FileSpreadsheet,
  Play,
  Rocket,
  XCircle,
} from 'lucide-react';
import { api, formatDuration } from '../api';
import type { NavPage, OverviewMetrics } from '../types';
import { StatusBadge } from '../components/StatusBadge';

interface OverviewPageProps {
  onNavigate: (page: NavPage) => void;
  onSelectRun: (runId: string) => void;
}

export function OverviewPage({ onNavigate, onSelectRun }: OverviewPageProps) {
  const [metrics, setMetrics] = useState<OverviewMetrics | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = async () => {
    try {
      const data = await api.overview();
      setMetrics(data);
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Failed to load overview metrics');
    }
  };

  useEffect(() => {
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, []);

  if (error) {
    return (
      <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-4 text-sm text-rose-300">
        {error}
      </div>
    );
  }

  if (!metrics) {
    return <div className="text-sm text-zinc-400">Loading backend metrics...</div>;
  }

  const statCards = [
    { label: 'Total Migrations', value: metrics.total_migrations, icon: Activity, color: 'text-zinc-200' },
    { label: 'Successful', value: metrics.successful_migrations, icon: CheckCircle2, color: 'text-emerald-400' },
    { label: 'Failed', value: metrics.failed_migrations, icon: XCircle, color: 'text-rose-400' },
    { label: 'Running', value: metrics.running_migrations, icon: Play, color: 'text-sky-400' },
    { label: 'PBIX Files Processed', value: metrics.total_pbix_processed, icon: FileSpreadsheet, color: 'text-orange-400' },
    { label: 'Tables Migrated', value: metrics.tables_migrated, icon: Database, color: 'text-indigo-400' },
    { label: 'Visuals Converted', value: metrics.visuals_converted, icon: BarChart3, color: 'text-amber-400' },
    { label: 'Dashboards Published', value: metrics.dashboards_published, icon: Rocket, color: 'text-emerald-400' },
  ];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold text-zinc-100">Migration Control Plane</h2>
          <p className="text-xs text-zinc-400 mt-0.5">
            Live metrics computed from persisted backend migration runs.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={() => onNavigate('settings')}
            className="px-3 py-1.5 rounded-md border border-[#272d3a] bg-[#161a22] text-xs font-medium text-zinc-200 hover:bg-[#1c212b]"
          >
            Configure .env
          </button>
          <button
            onClick={() => onNavigate('new-migration')}
            className="px-3.5 py-1.5 rounded-md bg-orange-500 text-xs font-semibold text-zinc-950 hover:bg-orange-400"
          >
            + New Migration
          </button>
        </div>
      </div>

      {/* 8 KPI Cards */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        {statCards.map((c) => {
          const Icon = c.icon;
          return (
            <div
              key={c.label}
              className="rounded-lg border border-[#272d3a] bg-[#11141a] p-4 flex flex-col justify-between"
            >
              <div className="flex items-center justify-between">
                <span className="text-xs text-zinc-400">{c.label}</span>
                <Icon className={`h-4 w-4 ${c.color}`} />
              </div>
              <div className="mt-3 text-2xl font-semibold tracking-tight text-zinc-100">
                {c.value}
              </div>
            </div>
          );
        })}
      </div>

      {/* Secondary Metrics Row */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-4">
          <div className="text-xs text-zinc-400">Migration Success Rate</div>
          <div className="mt-2 text-xl font-semibold text-zinc-100">
            {metrics.success_rate !== null ? `${metrics.success_rate}%` : 'Unavailable (no runs yet)'}
          </div>
          {metrics.success_rate !== null && (
            <div className="mt-2 h-1.5 w-full rounded-full bg-[#1c212b] overflow-hidden">
              <div
                className="h-full bg-emerald-500"
                style={{ width: `${metrics.success_rate}%` }}
              />
            </div>
          )}
        </div>

        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-4">
          <div className="flex items-center justify-between text-xs text-zinc-400">
            <span>Average Execution Duration</span>
            <Clock className="h-3.5 w-3.5 text-zinc-500" />
          </div>
          <div className="mt-2 text-xl font-semibold text-zinc-100">
            {metrics.avg_duration_ms !== null
              ? formatDuration(metrics.avg_duration_ms)
              : 'Unavailable (no completed runs)'}
          </div>
        </div>

        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-4">
          <div className="text-xs text-zinc-400">Run Distribution &amp; Engine Status</div>
          <div className="mt-2 flex items-center gap-2">
            <span className="h-2 w-2 rounded-full bg-emerald-400" />
            <span className="text-sm font-medium text-zinc-100">
              {metrics.running_migrations > 0
                ? `${metrics.running_migrations} active pipeline(s) executing`
                : 'Ready — Idle'}
            </span>
          </div>
          {metrics.total_migrations > 0 && (
            <div className="mt-3 space-y-1.5">
              <div className="h-2 w-full rounded-full bg-[#1c212b] overflow-hidden flex">
                <div
                  className="bg-emerald-500 h-full"
                  style={{ width: `${(metrics.successful_migrations / metrics.total_migrations) * 100}%` }}
                  title={`Successful: ${metrics.successful_migrations}`}
                />
                <div
                  className="bg-sky-500 h-full"
                  style={{ width: `${(metrics.running_migrations / metrics.total_migrations) * 100}%` }}
                  title={`Running: ${metrics.running_migrations}`}
                />
                <div
                  className="bg-rose-500 h-full"
                  style={{ width: `${(metrics.failed_migrations / metrics.total_migrations) * 100}%` }}
                  title={`Failed: ${metrics.failed_migrations}`}
                />
              </div>
              <div className="flex justify-between text-[11px] text-zinc-400">
                <span>Success: {metrics.successful_migrations}</span>
                <span>Failed: {metrics.failed_migrations}</span>
                <span>Cancelled: {metrics.cancelled_migrations}</span>
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Recent Activity + Recent Errors */}
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
        <div className="xl:col-span-2 rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
          <div className="px-4 py-3 border-b border-[#272d3a] flex items-center justify-between">
            <h3 className="text-sm font-semibold text-zinc-100">Recent Migration Activity</h3>
            <button
              onClick={() => onNavigate('history')}
              className="text-xs text-orange-400 hover:text-orange-300"
            >
              View all →
            </button>
          </div>
          {metrics.recent_activity.length === 0 ? (
            <div className="p-6 text-xs text-zinc-400">
              No migrations executed yet. Start a new migration to trace the 20-stage pipeline.
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="bg-[#161a22] text-zinc-400 border-b border-[#272d3a]">
                  <tr>
                    <th className="px-4 py-2.5 font-medium">PBIX File</th>
                    <th className="px-4 py-2.5 font-medium">Target</th>
                    <th className="px-4 py-2.5 font-medium">Scope</th>
                    <th className="px-4 py-2.5 font-medium">Status</th>
                    <th className="px-4 py-2.5 font-medium">Duration</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#272d3a]/60">
                  {metrics.recent_activity.map((r) => (
                    <tr
                      key={r.run_id}
                      onClick={() => {
                        onSelectRun(r.run_id);
                        onNavigate('pipeline');
                      }}
                      className="hover:bg-[#161a22] cursor-pointer"
                    >
                      <td className="px-4 py-2.5 font-medium text-zinc-200">{r.pbix_name}</td>
                      <td className="px-4 py-2.5 font-mono text-zinc-400">
                        {r.catalog}.{r.schema}
                      </td>
                      <td className="px-4 py-2.5 text-zinc-300">{r.scope}</td>
                      <td className="px-4 py-2.5">
                        <StatusBadge status={r.status} />
                      </td>
                      <td className="px-4 py-2.5 text-zinc-400">{formatDuration(r.duration_ms)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
          <div className="px-4 py-3 border-b border-[#272d3a] flex items-center gap-2">
            <AlertCircle className="h-4 w-4 text-rose-400" />
            <h3 className="text-sm font-semibold text-zinc-100">Recent Errors</h3>
          </div>
          {metrics.recent_errors.length === 0 ? (
            <div className="p-6 text-xs text-zinc-400">No recent pipeline errors recorded.</div>
          ) : (
            <div className="divide-y divide-[#272d3a]/60 max-h-80 overflow-y-auto">
              {metrics.recent_errors.map((err, i) => (
                <div key={`${err.run_id}-${i}`} className="p-3.5 text-xs space-y-1">
                  <div className="flex items-center justify-between text-zinc-400">
                    <span className="font-mono text-rose-300">{err.node_id}</span>
                    <span>{err.run_id}</span>
                  </div>
                  <div className="text-zinc-200 break-words">{err.error}</div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
