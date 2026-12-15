import React, { useState } from 'react';
import { Download, ExternalLink, RotateCcw, Rocket, Table } from 'lucide-react';
import { api } from '../api';
import type { MigrationRun } from '../types';
import { StatusBadge } from '../components/StatusBadge';

export function DeploymentPage({ run }: { run: MigrationRun | null }) {
  const [rollingBack, setRollingBack] = useState(false);
  const [rbMsg, setRbMsg] = useState<string | null>(null);
  if (!run) {
    return (
      <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-6 text-xs text-zinc-400">
        Select a migration run to view Databricks deployment status.
      </div>
    );
  }

  const dep = run.deployment;
  const deployNode = run.nodes.find((n) => n.id === 'lakeview_dashboard_creation');

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold text-zinc-100">Databricks Deployment</h2>
          <p className="text-xs text-zinc-400 mt-0.5">
            Unity Catalog tables and Lakeview AI/BI dashboard deployment details.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {dep?.pre_change_snapshot && (
            <button
              type="button"
              disabled={rollingBack}
              onClick={async () => {
                setRollingBack(true);
                setRbMsg(null);
                try {
                  const res = await api.rollbackDashboard(run.run_id);
                  setRbMsg(`Rolled back dashboard to pre-change snapshot: ${res.dashboard_url}`);
                } catch (e: unknown) {
                  setRbMsg(e instanceof Error ? e.message : 'Rollback failed');
                } finally {
                  setRollingBack(false);
                }
              }}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-amber-500/40 bg-amber-500/10 text-xs font-medium text-amber-300 hover:bg-amber-500/20 disabled:opacity-50"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              {rollingBack ? 'Rolling back...' : '1-Click Rollback'}
            </button>
          )}
          <a
            href={`/api/migrations/${run.run_id}/bundle.zip`}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-emerald-500/40 bg-emerald-500/10 text-xs font-semibold text-emerald-300 hover:bg-emerald-500/20"
          >
            <Download className="h-3.5 w-3.5" /> Export Bundle (.zip)
          </a>
          {run.dashboard && (
            <a
              href={`/api/migrations/${run.run_id}/dashboard/lvdash`}
              title="Import in Databricks UI: Dashboards → Import"
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-[#272d3a] bg-[#161a22] text-xs font-medium text-zinc-200 hover:bg-[#1c212b]"
            >
              <Download className="h-3.5 w-3.5 text-orange-400" /> Download .lvdash.json
            </a>
          )}
          {dep?.dashboard_url && (
            <a
              href={dep.dashboard_url}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-md bg-orange-500 text-xs font-semibold text-zinc-950 hover:bg-orange-400"
            >
              Open Dashboard <ExternalLink className="h-3.5 w-3.5" />
            </a>
          )}
        </div>
      </div>

      {rbMsg && (
        <div className="rounded-md border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-200">
          {rbMsg}
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-xs">
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-4 space-y-1">
          <div className="text-zinc-500">Databricks Workspace</div>
          <div className="font-mono text-zinc-100 break-all">
            {dep?.workspace || run.workspace_host || 'Not configured'}
          </div>
        </div>
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-4 space-y-1">
          <div className="text-zinc-500">Catalog &amp; Schema</div>
          <div className="font-mono text-zinc-100">
            {run.catalog}.{run.schema}
          </div>
        </div>
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-4 space-y-2">
          <div className="text-zinc-500">Dashboard Status</div>
          <div className="flex items-center gap-2">
            <StatusBadge status={dep?.creation_status || 'Not Deployed'} />
            <StatusBadge status={dep?.publishing_status || 'Unpublished'} />
          </div>
          {dep?.dashboard_id && (
            <div className="font-mono text-[11px] text-zinc-400">ID: {dep.dashboard_id}</div>
          )}
        </div>
      </div>

      <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
        <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] text-xs font-semibold text-zinc-200 flex items-center gap-2">
          <Table className="h-3.5 w-3.5 text-orange-400" />
          Unity Catalog Tables ({run.transfer.length})
        </div>
        <div className="p-4 flex flex-wrap gap-2">
          {run.transfer.length > 0 ? (
            run.transfer.map((t) => (
              <span
                key={t.target_table}
                className="px-2.5 py-1 rounded border border-[#272d3a] bg-[#0b0d10] font-mono text-xs text-zinc-200"
              >
                {t.target_table}
              </span>
            ))
          ) : (
            <span className="text-xs text-zinc-500">No tables created in this run.</span>
          )}
        </div>
      </div>

      {deployNode && (
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
          <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] text-xs font-semibold text-zinc-200 flex items-center gap-2">
            <Rocket className="h-3.5 w-3.5 text-orange-400" />
            Deployment Logs
          </div>
          <pre className="p-4 text-[11px] font-mono text-zinc-300 bg-[#0b0d10] overflow-x-auto">
            {deployNode.logs.length > 0 ? deployNode.logs.join('\n') : 'No deployment logs recorded.'}
          </pre>
        </div>
      )}
    </div>
  );
}
