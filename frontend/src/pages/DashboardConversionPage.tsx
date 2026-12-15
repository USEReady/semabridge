import React, { useState } from 'react';
import { AlertTriangle, ArrowRight, BarChart3, CheckCircle2, Code2, Download, FileJson, LayoutGrid, Loader2, Play, Save, Upload, XCircle } from 'lucide-react';
import { api } from '../api';
import type { MigrationRun } from '../types';

interface LakeviewLayoutItem {
  position?: { x: number; y: number; width: number; height: number };
  widget?: {
    name?: string;
    queries?: Array<{ query?: { datasetName?: string } }>;
    spec?: { widgetType?: string; frame?: { title?: string } };
    textbox_spec?: string;
  };
}

export function DashboardConversionPage({ run }: { run: MigrationRun | null }) {
  const [tab, setTab] = useState<'visuals' | 'grid' | 'sql' | 'json'>('visuals');
  const [sqlEdits, setSqlEdits] = useState<Record<string, string>>({});
  const [testingDs, setTestingDs] = useState<string | null>(null);
  const [savingDs, setSavingDs] = useState<string | null>(null);
  const [dsFeedback, setDsFeedback] = useState<Record<string, { ok: boolean; msg: string; rows?: Record<string, unknown>[] }>>({});
  const dash = run?.dashboard;

  if (!run || !dash) {
    return (
      <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-6 text-xs text-zinc-400">
        {run?.status === 'Running'
          ? 'Migration is currently running — Lakeview dashboard conversion artifacts will appear here once Phase 3 (SQL Query Generation & Widget Conversion) completes.'
          : `No Lakeview dashboard conversion artifacts available for this run (scope: ${run?.scope || 'none'}).`}
      </div>
    );
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold text-zinc-100">Dashboard Conversion (Power BI → Lakeview)</h2>
          <p className="text-xs text-zinc-400 mt-0.5">
            Structural conversion of Report/Layout pages, visuals, and SQL datasets. DAX measures require semantic translation.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <a
            href={`/api/migrations/${run.run_id}/dashboard/lvdash`}
            title="Import in Databricks UI: Dashboards → Import"
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-orange-500 text-xs font-semibold text-zinc-950 hover:bg-orange-400"
          >
            <Download className="h-3.5 w-3.5" />
            Download .lvdash.json
          </a>
          <div className="flex gap-1.5 bg-[#11141a] border border-[#272d3a] rounded-md p-1">
            {(
              [
                ['visuals', `Visual Mapping (${dash.migrated_visuals.length})`],
                ['grid', `Layout Grid (${dash.pages.length})`],
                ['sql', `SQL Datasets (${dash.datasets.length})`],
                ['json', 'Lakeview JSON'],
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
      </div>

      {tab === 'visuals' && (
        <div className="space-y-4">
          {run.extraction && run.extraction.report_pages.length > 0 && (
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              {run.extraction.report_pages.map((pg) => (
                <div key={pg.name} className="rounded-lg border border-[#272d3a] bg-[#11141a] p-3.5 text-xs">
                  <div className="font-semibold text-zinc-100 truncate">{pg.name}</div>
                  <div className="text-zinc-400 mt-1">{pg.visualCount} Power BI visual(s)</div>
                </div>
              ))}
            </div>
          )}

          <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
            <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] text-xs font-semibold text-zinc-200 flex items-center gap-2">
              <BarChart3 className="h-3.5 w-3.5 text-orange-400" />
              Converted Visuals ({dash.migrated_visuals.length})
            </div>
            <table className="w-full text-left text-xs">
              <thead className="bg-[#0b0d10] text-zinc-400 border-b border-[#272d3a]">
                <tr>
                  <th className="px-4 py-2">Page</th>
                  <th className="px-4 py-2">Title</th>
                  <th className="px-4 py-2">Power BI Visual</th>
                  <th className="px-4 py-2"></th>
                  <th className="px-4 py-2">Databricks Widget</th>
                  <th className="px-4 py-2">Dataset</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#272d3a]/60">
                {dash.migrated_visuals.map((v, i) => (
                  <tr key={i}>
                    <td className="px-4 py-2 text-zinc-400">{v.page || '—'}</td>
                    <td className="px-4 py-2 text-zinc-200">{v.title || '(Untitled)'}</td>
                    <td className="px-4 py-2 font-mono text-zinc-300">{v.pbi_type || v.visualType || '—'}</td>
                    <td className="px-4 py-2 text-zinc-500">
                      <ArrowRight className="h-3.5 w-3.5" />
                    </td>
                    <td className="px-4 py-2 font-mono text-emerald-300">{v.db_type || v.lakeviewType || 'widget'}</td>
                    <td className="px-4 py-2 font-mono text-zinc-400">{v.dataset || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {dash.skipped_visuals.length > 0 && (
            <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
              <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] text-xs font-semibold text-amber-300">
                Unsupported / Skipped Visuals ({dash.skipped_visuals.length})
              </div>
              <table className="w-full text-left text-xs">
                <thead className="bg-[#0b0d10] text-zinc-400 border-b border-[#272d3a]">
                  <tr>
                    <th className="px-4 py-2">Page</th>
                    <th className="px-4 py-2">Visual Type</th>
                    <th className="px-4 py-2">Reason</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#272d3a]/60">
                  {dash.skipped_visuals.map((v, i) => (
                    <tr key={i}>
                      <td className="px-4 py-2 text-zinc-400">{v.page || '—'}</td>
                      <td className="px-4 py-2 font-mono text-amber-300">{v.visualType}</td>
                      <td className="px-4 py-2 text-zinc-300">{v.reason || 'Unsupported visual type'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {tab === 'grid' && (
        <div className="space-y-5">
          {dash.pages.map((pg) => {
            const items = (pg.layout || []) as LakeviewLayoutItem[];
            return (
              <div key={pg.name} className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
                <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] flex items-center justify-between text-xs font-semibold text-zinc-200">
                  <span className="flex items-center gap-2">
                    <LayoutGrid className="h-3.5 w-3.5 text-orange-400" />
                    {pg.displayName || pg.name}
                  </span>
                  <span className="text-zinc-400 font-normal">6-Column Lakeview Canvas ({items.length} widgets)</span>
                </div>
                <div className="p-4 grid grid-cols-6 gap-2.5 bg-[#0b0d10]">
                  {items.map((item, idx) => {
                    const pos = item.position || { x: 0, y: 0, width: 3, height: 4 };
                    const w = item.widget || {};
                    const wType = w.spec?.widgetType || (w.textbox_spec ? 'textbox' : 'widget');
                    const title = w.spec?.frame?.title || w.name || 'Widget';
                    const ds = w.queries?.[0]?.query?.datasetName;
                    return (
                      <div
                        key={w.name || idx}
                        style={{
                          gridColumn: `span ${Math.max(1, Math.min(6, pos.width || 3))}`,
                          minHeight: `${Math.max(76, (pos.height || 3) * 20)}px`,
                        }}
                        className="rounded-md border border-[#272d3a] bg-[#11141a] p-3 flex flex-col justify-between text-xs"
                      >
                        <div className="flex items-start justify-between gap-2">
                          <span className="font-medium text-zinc-100 truncate">{title}</span>
                          <span className="px-1.5 py-0.5 rounded bg-orange-500/15 text-orange-300 font-mono text-[10px] shrink-0">
                            {wType}
                          </span>
                        </div>
                        <div className="text-[10px] font-mono text-zinc-500 mt-2 flex justify-between">
                          <span>{ds || 'static'}</span>
                          <span>{pos.width}×{pos.height}</span>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {tab === 'sql' && run && (
        <div className="space-y-4">
          {dash.datasets.map((ds) => {
            const initialSql = ds.query || (ds.queryLines ? ds.queryLines.join('\n') : '');
            const currentSql = sqlEdits[ds.name] ?? initialSql;
            const fb = dsFeedback[ds.name];
            return (
              <div key={ds.name} className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
                <div className="px-4 py-2 border-b border-[#272d3a] bg-[#161a22] flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="font-semibold text-zinc-200 flex items-center gap-2">
                    <Code2 className="h-3.5 w-3.5 text-orange-400" />
                    {ds.displayName || ds.name}
                    <span className="font-mono text-[11px] text-zinc-500">({ds.name})</span>
                  </span>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={testingDs === ds.name}
                      onClick={async () => {
                        setTestingDs(ds.name);
                        try {
                          const res = await api.testDatasetSql(run.run_id, currentSql);
                          setDsFeedback((p) => ({
                            ...p,
                            [ds.name]: {
                              ok: res.ok,
                              msg: res.ok ? `Query valid (${res.row_count} sample row(s) returned)` : res.error || 'Query failed',
                              rows: res.rows,
                            },
                          }));
                        } catch (e: unknown) {
                          setDsFeedback((p) => ({
                            ...p,
                            [ds.name]: { ok: false, msg: e instanceof Error ? e.message : 'Query failed' },
                          }));
                        } finally {
                          setTestingDs(null);
                        }
                      }}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded border border-[#272d3a] bg-[#0b0d10] text-[11px] text-sky-300 hover:bg-[#1c212b] disabled:opacity-50"
                    >
                      {testingDs === ds.name ? <Loader2 className="h-3 w-3 animate-spin" /> : <Play className="h-3 w-3" />}
                      Test SQL
                    </button>
                    <button
                      type="button"
                      disabled={savingDs === ds.name}
                      onClick={async () => {
                        setSavingDs(ds.name);
                        try {
                          await api.updateDatasetSql(run.run_id, ds.name, currentSql, false);
                          setDsFeedback((p) => ({ ...p, [ds.name]: { ok: true, msg: 'Saved to .lvdash.json' } }));
                        } catch (e: unknown) {
                          setDsFeedback((p) => ({ ...p, [ds.name]: { ok: false, msg: e instanceof Error ? e.message : 'Save failed' } }));
                        } finally {
                          setSavingDs(null);
                        }
                      }}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded border border-[#272d3a] bg-[#0b0d10] text-[11px] text-zinc-200 hover:bg-[#1c212b] disabled:opacity-50"
                    >
                      <Save className="h-3 w-3" /> Save
                    </button>
                    <button
                      type="button"
                      disabled={savingDs === ds.name}
                      onClick={async () => {
                        setSavingDs(ds.name);
                        try {
                          const res = await api.updateDatasetSql(run.run_id, ds.name, currentSql, true);
                          setDsFeedback((p) => ({
                            ...p,
                            [ds.name]: { ok: true, msg: res.dashboard_url ? 'Updated & pushed to Databricks Lakeview!' : 'Saved locally' },
                          }));
                        } catch (e: unknown) {
                          setDsFeedback((p) => ({ ...p, [ds.name]: { ok: false, msg: e instanceof Error ? e.message : 'Push failed' } }));
                        } finally {
                          setSavingDs(null);
                        }
                      }}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-orange-500 text-[11px] font-semibold text-zinc-950 hover:bg-orange-400 disabled:opacity-50"
                    >
                      <Upload className="h-3 w-3" /> Save &amp; Push
                    </button>
                  </div>
                </div>
                <textarea
                  value={currentSql}
                  onChange={(e) => setSqlEdits((p) => ({ ...p, [ds.name]: e.target.value }))}
                  rows={Math.min(12, Math.max(4, currentSql.split('\n').length + 1))}
                  spellCheck={false}
                  className="w-full p-3.5 text-[11px] font-mono text-zinc-200 bg-[#0b0d10] focus:outline-none resize-y"
                />
                {fb && (
                  <div className={`px-4 py-2 border-t border-[#272d3a] text-[11px] space-y-2 ${fb.ok ? 'bg-emerald-500/5 text-emerald-300' : 'bg-rose-500/10 text-rose-300'}`}>
                    <div className="flex items-center gap-1.5">
                      {fb.ok ? <CheckCircle2 className="h-3.5 w-3.5 shrink-0" /> : <XCircle className="h-3.5 w-3.5 shrink-0" />}
                      <span className="break-all">{fb.msg}</span>
                    </div>
                    {fb.rows && fb.rows.length > 0 && (
                      <pre className="p-2 rounded bg-black/40 text-zinc-300 overflow-x-auto text-[10px]">
                        {JSON.stringify(fb.rows, null, 2)}
                      </pre>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {tab === 'json' && (
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
          <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] flex items-center justify-between text-xs font-semibold text-zinc-200">
            <span className="flex items-center gap-2">
              <FileJson className="h-3.5 w-3.5 text-orange-400" />
              Generated {run.schema}.lvdash.json (Databricks Lakeview Import Format)
            </span>
            <a
              href={`/api/migrations/${run.run_id}/dashboard/lvdash`}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded border border-[#272d3a] bg-[#1c212b] text-xs font-medium text-orange-300 hover:bg-[#272d3a]"
            >
              <Download className="h-3.5 w-3.5" /> Download .lvdash.json
            </a>
          </div>
          <pre className="p-4 text-[11px] font-mono text-zinc-300 bg-[#0b0d10] overflow-x-auto max-h-[540px]">
            {JSON.stringify(dash.lvdash_json, null, 2)}
          </pre>
        </div>
      )}
    </div>
  );
}
