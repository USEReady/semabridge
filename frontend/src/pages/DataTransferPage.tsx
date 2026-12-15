import React, { useEffect, useState } from 'react';
import { ArrowRight, Code2 } from 'lucide-react';
import { api, formatBytes, formatDuration } from '../api';
import type { MigrationRun } from '../types';
import { StatusBadge } from '../components/StatusBadge';

export function DataTransferPage({ run }: { run: MigrationRun | null }) {
  const [sqlText, setSqlText] = useState<string | null>(null);

  useEffect(() => {
    if (!run) {
      setSqlText(null);
      return;
    }
    api
      .getSqlArtifacts(run.run_id)
      .then((res) => setSqlText(res.create_tables_sql))
      .catch(() => setSqlText(null));
  }, [run?.run_id, run?.status]);

  if (!run) {
    return (
      <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-6 text-xs text-zinc-400">
        Select or run a migration to inspect Databricks data transfer metrics and generated DDL.
      </div>
    );
  }

  const stages = ['PBIX DataFrame', 'Parquet File', 'Databricks Volume', 'COPY INTO / INSERT', 'Unity Catalog Table'];

  return (
    <div className="space-y-5">
      <div>
        <h2 className="text-lg font-semibold text-zinc-100">Databricks Data Transfer</h2>
        <p className="text-xs text-zinc-400 mt-0.5">
          End-to-end table staging, loading, and DDL generation for <span className="font-mono text-zinc-200">{run.catalog}.{run.schema}</span>.
        </p>
      </div>

      {/* Transfer Pipeline Strip */}
      <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-4 flex flex-wrap items-center justify-center gap-2 text-xs">
        {stages.map((s, idx) => (
          <React.Fragment key={s}>
            <div className="px-3 py-1.5 rounded-md border border-[#272d3a] bg-[#0b0d10] font-medium text-zinc-200">
              {s}
            </div>
            {idx < stages.length - 1 && <ArrowRight className="h-3.5 w-3.5 text-orange-400" />}
          </React.Fragment>
        ))}
      </div>

      {/* Per-table transfer table */}
      <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
        <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] text-xs font-semibold text-zinc-200">
          Table Transfer Summary ({run.transfer.length} tables)
        </div>
        {run.transfer.length === 0 ? (
          <div className="p-4 text-xs text-zinc-400">
            No tables transferred in this run (scope: {run.scope}).
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-[#0b0d10] text-zinc-400 border-b border-[#272d3a]">
                <tr>
                  <th className="px-4 py-2">Source Table</th>
                  <th className="px-4 py-2">Target Unity Catalog Table</th>
                  <th className="px-4 py-2">Extracted</th>
                  <th className="px-4 py-2">Uploaded</th>
                  <th className="px-4 py-2">Inserted</th>
                  <th className="px-4 py-2">Failed</th>
                  <th className="px-4 py-2">Data Size</th>
                  <th className="px-4 py-2">Mode</th>
                  <th className="px-4 py-2">Duration</th>
                  <th className="px-4 py-2">Upload</th>
                  <th className="px-4 py-2">Validation</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#272d3a]/60">
                {run.transfer.map((t) => (
                  <tr key={t.target_table}>
                    <td className="px-4 py-2 text-zinc-200">{t.source_table}</td>
                    <td className="px-4 py-2 font-mono text-orange-300">{t.target_table}</td>
                    <td className="px-4 py-2 text-zinc-300">{t.rows_extracted.toLocaleString()}</td>
                    <td className="px-4 py-2 text-zinc-300">{t.rows_uploaded.toLocaleString()}</td>
                    <td className="px-4 py-2 text-zinc-300">{t.rows_inserted.toLocaleString()}</td>
                    <td className="px-4 py-2 text-zinc-300">{t.failed_records ?? 0}</td>
                    <td className="px-4 py-2 font-mono text-zinc-400">
                      {t.file_size_bytes != null ? formatBytes(t.file_size_bytes) : 'N/A'}
                    </td>
                    <td className="px-4 py-2 text-zinc-400">{t.mode}</td>
                    <td className="px-4 py-2 font-mono text-zinc-400">{formatDuration(t.duration_ms)}</td>
                    <td className="px-4 py-2">
                      <StatusBadge status={t.status} />
                    </td>
                    <td className="px-4 py-2">
                      <StatusBadge status={t.validation_status || 'Pending'} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Generated DDL SQL Viewer */}
      <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
        <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] flex items-center gap-2 text-xs font-semibold text-zinc-200">
          <Code2 className="h-3.5 w-3.5 text-orange-400" />
          Generated Databricks DDL (01_create_tables.sql)
        </div>
        <pre className="p-4 text-[11px] font-mono text-zinc-300 bg-[#0b0d10] overflow-x-auto max-h-96">
          {sqlText || 'SQL artifacts not yet generated for this run.'}
        </pre>
      </div>
    </div>
  );
}
