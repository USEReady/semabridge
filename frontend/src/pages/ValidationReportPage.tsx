import React from 'react';
import { Download } from 'lucide-react';
import type { MigrationRun } from '../types';
import { StatusBadge } from '../components/StatusBadge';

export function ValidationReportPage({ run }: { run: MigrationRun | null }) {
  if (!run || !run.validation_report) {
    return (
      <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-6 text-xs text-zinc-400">
        Validation report will appear once the migration run finishes Stage 20 (Final Migration Report).
      </div>
    );
  }

  const rep = run.validation_report;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold text-zinc-100">Validation &amp; Migration Report</h2>
          <p className="text-xs text-zinc-400 mt-0.5">
            Parity assessment across Data, Structure, Semantics, and Visuals for {run.pbix_name}.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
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
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-orange-500 text-xs font-semibold text-zinc-950 hover:bg-orange-400"
            >
              <Download className="h-3.5 w-3.5" /> Download .lvdash.json
            </a>
          )}
          <a
            href={`/api/migrations/${run.run_id}/report/json`}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-[#272d3a] bg-[#161a22] text-xs font-medium text-zinc-200 hover:bg-[#1c212b]"
          >
            <Download className="h-3.5 w-3.5" /> Download JSON
          </a>
          <a
            href={`/api/migrations/${run.run_id}/report/csv`}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-[#272d3a] bg-[#161a22] text-xs font-medium text-zinc-200 hover:bg-[#1c212b]"
          >
            <Download className="h-3.5 w-3.5" /> Download CSV
          </a>
        </div>
      </div>

      {/* 4 Parity Pillars */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
        {[
          { label: 'Data Parity', val: rep.data_parity },
          { label: 'Structural Parity', val: rep.structural_parity },
          { label: 'Semantic Parity', val: rep.semantic_parity },
          { label: 'Visual Parity', val: rep.visual_parity },
        ].map((p) => (
          <div key={p.label} className="rounded-lg border border-[#272d3a] bg-[#11141a] p-4 space-y-2">
            <div className="text-xs text-zinc-400">{p.label}</div>
            <StatusBadge status={p.val} />
          </div>
        ))}
      </div>

      {/* Summary Counts */}
      <div className="grid grid-cols-2 sm:grid-cols-5 gap-3 text-xs">
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-3.5">
          <div className="text-zinc-500">Tables Migrated</div>
          <div className="text-lg font-semibold text-zinc-100 mt-1">{rep.tables_migrated}</div>
        </div>
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-3.5">
          <div className="text-zinc-500">Rows Migrated</div>
          <div className="text-lg font-semibold text-zinc-100 mt-1">{rep.total_rows_migrated.toLocaleString()}</div>
        </div>
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-3.5">
          <div className="text-zinc-500">Relationships</div>
          <div className="text-lg font-semibold text-zinc-100 mt-1">{rep.relationships_count}</div>
        </div>
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-3.5">
          <div className="text-zinc-500">Visuals Migrated / Skipped</div>
          <div className="text-lg font-semibold text-zinc-100 mt-1">
            {rep.visuals_migrated} / {rep.visuals_skipped}
          </div>
        </div>
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-3.5">
          <div className="text-zinc-500">DAX Measures Flagged</div>
          <div className="text-lg font-semibold text-amber-300 mt-1">{rep.dax_measures_flagged}</div>
        </div>
      </div>

      {/* Row-Count Comparison */}
      {rep.row_comparison && rep.row_comparison.length > 0 && (
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
          <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] text-xs font-semibold text-zinc-200">
            Row-Count Comparison (PBIX Source vs Databricks Target)
          </div>
          <table className="w-full text-left text-xs">
            <thead className="bg-[#0b0d10] text-zinc-400 border-b border-[#272d3a]">
              <tr>
                <th className="px-4 py-2">Target Table</th>
                <th className="px-4 py-2">PBIX Source Rows</th>
                <th className="px-4 py-2">Databricks Rows</th>
                <th className="px-4 py-2">Validation</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#272d3a]/60">
              {rep.row_comparison.map((rc) => (
                <tr key={rc.table}>
                  <td className="px-4 py-2 font-mono text-zinc-200">{rc.table}</td>
                  <td className="px-4 py-2 text-zinc-300">{rc.source_rows.toLocaleString()}</td>
                  <td className="px-4 py-2 text-zinc-300">{rc.target_rows.toLocaleString()}</td>
                  <td className="px-4 py-2">
                    <StatusBadge status={rc.status} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Problems & Warnings */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-4 space-y-2">
          <div className="text-xs font-semibold text-rose-300">
            Validation Errors ({rep.validation_problems.length})
          </div>
          {rep.validation_problems.length === 0 ? (
            <div className="text-xs text-zinc-500">No critical validation errors.</div>
          ) : (
            <ul className="list-disc list-inside text-xs text-rose-200 space-y-1">
              {rep.validation_problems.map((p, i) => (
                <li key={i}>{p}</li>
              ))}
            </ul>
          )}
        </div>
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-4 space-y-2">
          <div className="text-xs font-semibold text-amber-300">
            Validation Warnings ({rep.validation_warnings.length})
          </div>
          {rep.validation_warnings.length === 0 ? (
            <div className="text-xs text-zinc-500">No warnings recorded.</div>
          ) : (
            <ul className="list-disc list-inside text-xs text-amber-200 space-y-1">
              {rep.validation_warnings.map((w, i) => (
                <li key={i}>{w}</li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </div>
  );
}
