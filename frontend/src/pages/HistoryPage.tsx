import React from 'react';
import { Trash2 } from 'lucide-react';
import { api, formatDuration } from '../api';
import type { MigrationRun, NavPage } from '../types';
import { StatusBadge } from '../components/StatusBadge';

interface HistoryPageProps {
  runs: MigrationRun[];
  onSelectRun: (runId: string) => void;
  onNavigate: (page: NavPage) => void;
  onRefresh: () => void;
}

export function HistoryPage({ runs, onSelectRun, onNavigate, onRefresh }: HistoryPageProps) {
  const handleDelete = async (e: React.MouseEvent, runId: string) => {
    e.stopPropagation();
    await api.deleteMigration(runId);
    onRefresh();
  };

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-lg font-semibold text-zinc-100">Migration History</h2>
        <p className="text-xs text-zinc-400 mt-0.5">
          Persisted execution runs stored in <span className="font-mono">backend/data/migrations.json</span>.
        </p>
      </div>

      <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
        {runs.length === 0 ? (
          <div className="p-6 text-xs text-zinc-400">No migration runs recorded yet.</div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-[#161a22] text-zinc-400 border-b border-[#272d3a]">
                <tr>
                  <th className="px-4 py-2.5">Run ID</th>
                  <th className="px-4 py-2.5">PBIX File</th>
                  <th className="px-4 py-2.5">Target</th>
                  <th className="px-4 py-2.5">Scope</th>
                  <th className="px-4 py-2.5">Status</th>
                  <th className="px-4 py-2.5">Duration</th>
                  <th className="px-4 py-2.5">Started</th>
                  <th className="px-4 py-2.5 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#272d3a]/60">
                {runs.map((r) => (
                  <tr
                    key={r.run_id}
                    onClick={() => {
                      onSelectRun(r.run_id);
                      onNavigate('pipeline');
                    }}
                    className="hover:bg-[#161a22] cursor-pointer"
                  >
                    <td className="px-4 py-2.5 font-mono text-zinc-300">{r.run_id}</td>
                    <td className="px-4 py-2.5 font-medium text-zinc-100">{r.pbix_name}</td>
                    <td className="px-4 py-2.5 font-mono text-zinc-400">
                      {r.catalog}.{r.schema}
                    </td>
                    <td className="px-4 py-2.5 text-zinc-300">{r.scope}</td>
                    <td className="px-4 py-2.5">
                      <StatusBadge status={r.status} />
                    </td>
                    <td className="px-4 py-2.5 font-mono text-zinc-400">{formatDuration(r.duration_ms)}</td>
                    <td className="px-4 py-2.5 text-zinc-400">
                      {new Date(r.created_at).toLocaleString()}
                    </td>
                    <td className="px-4 py-2.5 text-right">
                      <button
                        onClick={(e) => handleDelete(e, r.run_id)}
                        className="p-1.5 rounded text-zinc-500 hover:text-rose-400 hover:bg-rose-500/10"
                        title="Delete run"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
