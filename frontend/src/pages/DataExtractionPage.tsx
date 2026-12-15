import React, { useState } from 'react';
import { ArrowRight, Database, GitFork, Table as TableIcon } from 'lucide-react';
import type { MigrationRun } from '../types';

export function DataExtractionPage({ run }: { run: MigrationRun | null }) {
  const ext = run?.extraction;
  const [selectedTable, setSelectedTable] = useState<string>('');
  const [tab, setTab] = useState<'tables' | 'mappings' | 'relationships' | 'dax'>('tables');

  if (!run || !ext) {
    return (
      <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-6 text-xs text-zinc-400">
        No PBIX extraction data available for the active run. Run a migration or select a completed run.
      </div>
    );
  }

  const activeTable = ext.tables.find((t) => t.original_name === selectedTable) || ext.tables[0];

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold text-zinc-100">Data Extraction — {ext.file_name}</h2>
          <p className="text-xs text-zinc-400 mt-0.5">
            DataModel: {ext.has_datamodel ? 'Embedded VertiPaq' : 'None (Thin Report)'} • Format: {ext.report_format} •{' '}
            {ext.tables.length} tables ({ext.total_rows.toLocaleString()} rows)
          </p>
        </div>
        <div className="flex gap-1.5 bg-[#11141a] border border-[#272d3a] rounded-md p-1">
          {(
            [
              ['tables', `Tables & Preview (${ext.tables.length})`],
              ['mappings', `Identifier Mappings (${ext.identifier_mappings.length})`],
              ['relationships', `Relationships (${ext.relationships.length})`],
              ['dax', `Measures & Calc Cols (${ext.measures.length + ext.calculated_columns.length})`],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              onClick={() => setTab(id)}
              className={`px-3 py-1 rounded text-xs font-medium transition-colors ${
                tab === id ? 'bg-[#1c212b] text-orange-300' : 'text-zinc-400 hover:text-zinc-200'
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {tab === 'tables' && (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
          <div className="lg:col-span-4 rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
            <div className="px-3.5 py-2.5 border-b border-[#272d3a] bg-[#161a22] text-xs font-semibold text-zinc-200 flex items-center gap-2">
              <Database className="h-3.5 w-3.5 text-orange-400" /> Extracted Tables
            </div>
            <div className="divide-y divide-[#272d3a]/60 max-h-[480px] overflow-y-auto">
              {ext.tables.map((t) => (
                <button
                  key={t.original_name}
                  onClick={() => setSelectedTable(t.original_name)}
                  className={`w-full text-left px-3.5 py-2.5 text-xs transition-colors ${
                    activeTable?.original_name === t.original_name
                      ? 'bg-[#1c212b] text-zinc-100'
                      : 'hover:bg-[#161a22] text-zinc-300'
                  }`}
                >
                  <div className="font-medium truncate">{t.original_name}</div>
                  <div className="text-[11px] font-mono text-zinc-500 flex justify-between mt-0.5">
                    <span>→ {t.sanitized_name}</span>
                    <span>{t.rows.toLocaleString()} rows</span>
                  </div>
                </button>
              ))}
            </div>
            {(ext.date_tables_skipped.length > 0 || ext.measure_only_tables_skipped.length > 0) && (
              <div className="p-3 border-t border-[#272d3a] bg-[#0b0d10] text-[11px] text-zinc-400 space-y-1">
                <div>Skipped auto-date tables: {ext.date_tables_skipped.length}</div>
                <div>Skipped measure-only tables: {ext.measure_only_tables_skipped.length}</div>
              </div>
            )}
          </div>

          <div className="lg:col-span-8 space-y-4">
            {activeTable ? (
              <>
                <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
                  <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] flex items-center justify-between text-xs">
                    <span className="font-semibold text-zinc-200 flex items-center gap-2">
                      <TableIcon className="h-3.5 w-3.5 text-orange-400" />
                      {activeTable.original_name} → <span className="font-mono text-orange-300">{activeTable.sanitized_name}</span>
                    </span>
                    <span className="text-zinc-400">
                      {activeTable.column_count} cols • {activeTable.rows.toLocaleString()} rows
                    </span>
                  </div>
                  <div className="max-h-64 overflow-y-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="bg-[#0b0d10] text-zinc-400 border-b border-[#272d3a]">
                        <tr>
                          <th className="px-3 py-2">Original Column</th>
                          <th className="px-3 py-2">Sanitized Column</th>
                          <th className="px-3 py-2">Databricks Type</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[#272d3a]/60">
                        {activeTable.columns.map((c) => (
                          <tr key={c.sanitized}>
                            <td className="px-3 py-1.5 text-zinc-200">{c.original}</td>
                            <td className="px-3 py-1.5 font-mono text-emerald-300">{c.sanitized}</td>
                            <td className="px-3 py-1.5 font-mono text-sky-300">{c.type}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>

                <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
                  <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] text-xs font-semibold text-zinc-200">
                    Table Data Preview (Top 5 Rows)
                  </div>
                  <div className="overflow-x-auto">
                    {activeTable.preview.length > 0 ? (
                      <table className="w-full text-left text-[11px] font-mono">
                        <thead className="bg-[#0b0d10] text-zinc-400 border-b border-[#272d3a]">
                          <tr>
                            {Object.keys(activeTable.preview[0]).map((k) => (
                              <th key={k} className="px-3 py-2 whitespace-nowrap">{k}</th>
                            ))}
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-[#272d3a]/60">
                          {activeTable.preview.map((row, idx) => (
                            <tr key={idx}>
                              {Object.values(row).map((val, cidx) => (
                                <td key={cidx} className="px-3 py-1.5 text-zinc-300 whitespace-nowrap max-w-[200px] truncate">
                                  {val === null || val === undefined ? 'NULL' : String(val)}
                                </td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    ) : (
                      <div className="p-4 text-xs text-zinc-500">Table has 0 rows.</div>
                    )}
                  </div>
                </div>
              </>
            ) : (
              <div className="text-xs text-zinc-400">No physical tables extracted.</div>
            )}
          </div>
        </div>
      )}

      {tab === 'mappings' && (
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
          <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] text-xs font-semibold text-zinc-200">
            Detected Identifier Sanitization Mappings (Power BI → Databricks)
          </div>
          {ext.identifier_mappings.length === 0 ? (
            <div className="p-4 text-xs text-zinc-400">No identifier transformations required.</div>
          ) : (
            <div className="max-h-[500px] overflow-y-auto">
              <table className="w-full text-left text-xs">
                <thead className="bg-[#0b0d10] text-zinc-400 border-b border-[#272d3a]">
                  <tr>
                    <th className="px-4 py-2">Kind</th>
                    <th className="px-4 py-2">Table</th>
                    <th className="px-4 py-2">Original Name</th>
                    <th className="px-4 py-2"></th>
                    <th className="px-4 py-2">Sanitized Name</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#272d3a]/60">
                  {ext.identifier_mappings.map((m, i) => (
                    <tr key={i}>
                      <td className="px-4 py-2 text-zinc-400">{m.kind}</td>
                      <td className="px-4 py-2 text-zinc-300">{m.table}</td>
                      <td className="px-4 py-2 text-zinc-200">{m.original}</td>
                      <td className="px-4 py-2 text-zinc-500">
                        <ArrowRight className="h-3.5 w-3.5" />
                      </td>
                      <td className="px-4 py-2 font-mono text-orange-300">{m.sanitized}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {tab === 'relationships' && (
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
          <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] text-xs font-semibold text-zinc-200 flex items-center gap-2">
            <GitFork className="h-3.5 w-3.5 text-orange-400" /> Model Relationships
          </div>
          <table className="w-full text-left text-xs">
            <thead className="bg-[#0b0d10] text-zinc-400 border-b border-[#272d3a]">
              <tr>
                <th className="px-4 py-2">From</th>
                <th className="px-4 py-2">To</th>
                <th className="px-4 py-2">Active</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#272d3a]/60">
              {ext.relationships.map((r, i) => (
                <tr key={i}>
                  <td className="px-4 py-2 font-mono text-zinc-200">
                    {r.from_table}[{r.from_column}]
                  </td>
                  <td className="px-4 py-2 font-mono text-zinc-200">
                    {r.to_table}[{r.to_column}]
                  </td>
                  <td className="px-4 py-2 text-zinc-300">{r.active ? 'Active' : 'Inactive'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {tab === 'dax' && (
        <div className="space-y-4">
          <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
            <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] text-xs font-semibold text-zinc-200">
              DAX Measures ({ext.measures.length})
            </div>
            <div className="divide-y divide-[#272d3a]/60 max-h-72 overflow-y-auto">
              {ext.measures.map((m, i) => (
                <div key={i} className="p-3 text-xs space-y-1">
                  <div className="font-semibold text-amber-300">
                    {m.table}[{m.name}]
                  </div>
                  <pre className="font-mono text-[11px] text-zinc-300 whitespace-pre-wrap">{m.expression}</pre>
                </div>
              ))}
              {ext.measures.length === 0 && <div className="p-4 text-xs text-zinc-500">No DAX measures found.</div>}
            </div>
          </div>

          <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
            <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] text-xs font-semibold text-zinc-200">
              Calculated Columns ({ext.calculated_columns.length})
            </div>
            <div className="divide-y divide-[#272d3a]/60 max-h-60 overflow-y-auto">
              {ext.calculated_columns.map((c, i) => (
                <div key={i} className="p-3 text-xs space-y-1">
                  <div className="font-semibold text-sky-300">
                    {c.table}[{c.name}]
                  </div>
                  <pre className="font-mono text-[11px] text-zinc-300 whitespace-pre-wrap">{c.expression}</pre>
                </div>
              ))}
              {ext.calculated_columns.length === 0 && (
                <div className="p-4 text-xs text-zinc-500">No calculated columns found.</div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
