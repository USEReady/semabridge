import React, { useEffect, useState } from 'react';
import {
  ArrowDown,
  CheckCircle2,
  Circle,
  Clock,
  Download,
  Loader2,
  Play,
  RotateCcw,
  SkipForward,
  Square,
  Terminal,
  X,
  XCircle,
} from 'lucide-react';
import { api, formatDuration } from '../api';
import type { MigrationRun, NavPage, PipelineNode } from '../types';
import { StatusBadge } from '../components/StatusBadge';

interface PipelinePageProps {
  run: MigrationRun | null;
  onRunUpdated: (run: MigrationRun) => void;
  onNavigate: (page: NavPage) => void;
}

const STAGE_GROUPS = [
  {
    title: 'Phase 1 · Ingestion & DataModel Extraction',
    ids: [
      'pbix_upload',
      'pbix_inspection',
      'datamodel_extraction',
      'table_metadata_extraction',
      'identifier_sanitization',
      'dataframe_generation',
    ],
  },
  {
    title: 'Phase 2 · Databricks Data Transfer & Validation',
    ids: [
      'parquet_generation',
      'databricks_volume_upload',
      'uc_table_creation',
      'copy_into_insert',
      'data_validation',
    ],
  },
  {
    title: 'Phase 3 · Lakeview Dashboard Conversion & Publishing',
    ids: [
      'report_layout_extraction',
      'visual_query_parsing',
      'dax_measure_detection',
      'sql_query_generation',
      'lakeview_widget_conversion',
      'dashboard_json_generation',
      'lakeview_dashboard_creation',
      'dashboard_publishing',
      'final_migration_report',
    ],
  },
];

function nodeIcon(status: PipelineNode['status']) {
  if (status === 'Completed') return <CheckCircle2 className="h-4 w-4 text-emerald-400 shrink-0" />;
  if (status === 'Running') return <Loader2 className="h-4 w-4 text-sky-400 animate-spin shrink-0" />;
  if (status === 'Failed') return <XCircle className="h-4 w-4 text-rose-400 shrink-0" />;
  if (status === 'Skipped') return <SkipForward className="h-4 w-4 text-zinc-500 shrink-0" />;
  return <Circle className="h-4 w-4 text-zinc-600 shrink-0" />;
}

export function PipelinePage({ run, onRunUpdated, onNavigate }: PipelinePageProps) {
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [dataLayerOn, setDataLayerOn] = useState(true);
  const [dashTransferOn, setDashTransferOn] = useState(true);

  useEffect(() => {
    if (!run) return;
    setDataLayerOn(run.scope === 'full' || run.scope === 'data_only');
    setDashTransferOn(run.scope === 'full' || run.scope === 'dashboard_only');
  }, [run?.run_id, run?.scope]);

  if (!run) {
    return (
      <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-8 text-center space-y-3">
        <div className="text-sm font-medium text-zinc-200">No Migration Run Selected</div>
        <p className="text-xs text-zinc-400">
          Start a new migration to watch the 20-stage PBIX → Databricks execution pipeline in real time.
        </p>
        <button
          onClick={() => onNavigate('new-migration')}
          className="px-3.5 py-1.5 rounded-md bg-orange-500 text-xs font-semibold text-zinc-950 hover:bg-orange-400"
        >
          + New Migration
        </button>
      </div>
    );
  }

  const selectedNode = run.nodes.find((n) => n.id === selectedNodeId) || run.nodes[0];
  const completedCount = run.nodes.filter((n) => n.status === 'Completed').length;
  const skippedCount = run.nodes.filter((n) => n.status === 'Skipped').length;
  const pct = Math.round(((completedCount + skippedCount) / run.nodes.length) * 100);

  const handleCancel = async () => {
    setBusy(true);
    try {
      await api.cancelMigration(run.run_id);
    } finally {
      setBusy(false);
    }
  };

  const desiredScope: MigrationRun['scope'] =
    dataLayerOn && dashTransferOn
      ? 'full'
      : dataLayerOn && !dashTransferOn
      ? 'data_only'
      : !dataLayerOn && dashTransferOn
      ? 'dashboard_only'
      : 'extract_only';

  const handleRunWithScope = async (targetScope: MigrationRun['scope']) => {
    setBusy(true);
    try {
      const next = await api.retryMigration(run.run_id, {
        scope: targetScope,
        publish_dashboard: run.publish_dashboard,
      });
      onRunUpdated(next);
    } finally {
      setBusy(false);
    }
  };

  const handleRetry = () => handleRunWithScope(desiredScope);

  return (
    <div className="space-y-5">
      {/* Header Bar */}
      <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="space-y-1">
            <div className="flex items-center gap-2.5">
              <h2 className="text-base font-semibold text-zinc-100">{run.pbix_name}</h2>
              <StatusBadge status={run.status} />
              <span className="text-xs font-mono text-zinc-400">#{run.run_id}</span>
            </div>
            <div className="text-xs text-zinc-400 flex flex-wrap gap-x-4 gap-y-1">
              <span>
                Target: <span className="font-mono text-zinc-200">{run.catalog}.{run.schema}</span>
              </span>
              <span>Scope: <span className="text-zinc-200">{run.scope}</span></span>
              <span>Duration: <span className="text-zinc-200">{formatDuration(run.duration_ms)}</span></span>
              <span>Progress: <span className="text-zinc-200">{pct}% ({completedCount}/{run.nodes.length})</span></span>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {run.status === 'Running' && (
              <button
                onClick={handleCancel}
                disabled={busy}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-rose-500/40 bg-rose-500/10 text-xs font-medium text-rose-300 hover:bg-rose-500/20"
              >
                <Square className="h-3.5 w-3.5" /> Cancel Run
              </button>
            )}
            {run.status !== 'Running' && (
              <button
                onClick={() => handleRunWithScope(desiredScope)}
                disabled={busy}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-orange-500 text-xs font-semibold text-zinc-950 hover:bg-orange-400 disabled:opacity-50"
              >
                {desiredScope !== run.scope ? <Play className="h-3.5 w-3.5" /> : <RotateCcw className="h-3.5 w-3.5" />}
                {desiredScope !== run.scope ? `Run (${desiredScope})` : 'Re-run Pipeline'}
              </button>
            )}
            {run.dashboard && (
              <a
                href={`/api/migrations/${run.run_id}/dashboard/lvdash`}
                title="Import in Databricks UI: Dashboards → Import"
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-[#272d3a] bg-[#161a22] text-xs font-medium text-orange-300 hover:bg-[#1c212b]"
              >
                <Download className="h-3.5 w-3.5" /> .lvdash.json
              </a>
            )}
            <button
              onClick={() => onNavigate('validation')}
              className="px-3 py-1.5 rounded-md border border-[#272d3a] bg-[#161a22] text-xs font-medium text-zinc-200 hover:bg-[#1c212b]"
            >
              View Report
            </button>
          </div>
        </div>

        {/* Connected Pipeline Layer Toggles */}
        <div className="pt-3 border-t border-[#272d3a] flex flex-wrap items-center gap-4 text-xs">
          <span className="text-zinc-400 font-medium">Pipeline Layers:</span>
          <label className="inline-flex items-center gap-2 cursor-pointer select-none">
            <button
              type="button"
              role="switch"
              aria-checked={dataLayerOn}
              disabled={run.status === 'Running'}
              onClick={() => setDataLayerOn((v) => !v)}
              className={`relative inline-flex h-5 w-9 shrink-0 rounded-full border-2 border-transparent transition-colors disabled:opacity-50 ${
                dataLayerOn ? 'bg-orange-500' : 'bg-zinc-700'
              }`}
            >
              <span
                className={`inline-block h-4 w-4 transform rounded-full bg-white transition-transform ${
                  dataLayerOn ? 'translate-x-4' : 'translate-x-0'
                }`}
              />
            </button>
            <span className={dataLayerOn ? 'text-zinc-100 font-medium' : 'text-zinc-500'}>
              Data Layer Transfer
            </span>
          </label>

          <label className="inline-flex items-center gap-2 cursor-pointer select-none">
            <button
              type="button"
              role="switch"
              aria-checked={dashTransferOn}
              disabled={run.status === 'Running'}
              onClick={() => setDashTransferOn((v) => !v)}
              className={`relative inline-flex h-5 w-9 shrink-0 rounded-full border-2 border-transparent transition-colors disabled:opacity-50 ${
                dashTransferOn ? 'bg-orange-500' : 'bg-zinc-700'
              }`}
            >
              <span
                className={`inline-block h-4 w-4 transform rounded-full bg-white transition-transform ${
                  dashTransferOn ? 'translate-x-4' : 'translate-x-0'
                }`}
              />
            </button>
            <span className={dashTransferOn ? 'text-zinc-100 font-medium' : 'text-zinc-500'}>
              Dashboard Transfer
            </span>
          </label>

          <span className="text-[11px] font-mono text-zinc-400 ml-auto">
            Selected Scope: <span className="text-orange-300">{desiredScope}</span>
          </span>
        </div>
      </div>

      {/* Main Split: Connected 20-Node Graph + Detailed Inspector Panel */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-5 items-start">
        <div className="xl:col-span-7 space-y-5">
          {STAGE_GROUPS.map((grp) => {
            const grpNodes = grp.ids
              .map((id) => run.nodes.find((n) => n.id === id))
              .filter(Boolean) as PipelineNode[];
            return (
              <div key={grp.title} className="rounded-lg border border-[#272d3a] bg-[#11141a] p-4">
                <div className="text-xs font-semibold text-zinc-300 mb-3">{grp.title}</div>
                <div className="flex flex-col items-stretch">
                  {grpNodes.map((node, idx) => {
                    const isSel = selectedNode?.id === node.id;
                    return (
                      <React.Fragment key={node.id}>
                        <button
                          onClick={() => setSelectedNodeId(node.id)}
                          className={`w-full text-left rounded-md border px-3.5 py-2.5 transition-all flex items-center justify-between gap-3 ${
                            isSel
                              ? 'border-orange-500/70 bg-[#1c212b]'
                              : node.status === 'Running'
                              ? 'border-sky-500/50 bg-sky-500/5'
                              : node.status === 'Failed'
                              ? 'border-rose-500/50 bg-rose-500/5'
                              : 'border-[#272d3a] bg-[#0b0d10] hover:border-zinc-600'
                          }`}
                        >
                          <div className="flex items-center gap-3 min-w-0">
                            {nodeIcon(node.status)}
                            <div className="min-w-0">
                              <div className="text-xs font-semibold text-zinc-100 truncate">
                                {node.title}
                              </div>
                              <div className="text-[11px] font-mono text-zinc-400 truncate">
                                {node.script} → {node.function}()
                              </div>
                            </div>
                          </div>
                          <div className="flex items-center gap-2.5 shrink-0">
                            {node.duration_ms !== null && (
                              <span className="text-[11px] font-mono text-zinc-400 flex items-center gap-1">
                                <Clock className="h-3 w-3" />
                                {formatDuration(node.duration_ms)}
                              </span>
                            )}
                            <StatusBadge status={node.status} />
                          </div>
                        </button>
                        {idx < grpNodes.length - 1 && (
                          <div className="flex justify-center py-0.5 text-zinc-600">
                            <ArrowDown className="h-3.5 w-3.5" />
                          </div>
                        )}
                      </React.Fragment>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>

        {/* Sticky Node Execution Detail Panel */}
        <div className="xl:col-span-5 xl:sticky xl:top-20 rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
          {selectedNode && (
            <>
              <div className="px-4 py-3 border-b border-[#272d3a] bg-[#161a22] flex items-center justify-between">
                <div className="min-w-0">
                  <div className="text-sm font-semibold text-zinc-100 truncate">{selectedNode.title}</div>
                  <div className="text-[11px] font-mono text-zinc-400 truncate">
                    {selectedNode.script} :: {selectedNode.function}
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <StatusBadge status={selectedNode.status} />
                  {selectedNodeId && (
                    <button
                      onClick={() => setSelectedNodeId(null)}
                      className="p-1 text-zinc-500 hover:text-zinc-300 xl:hidden"
                    >
                      <X className="h-4 w-4" />
                    </button>
                  )}
                </div>
              </div>

              <div className="p-4 space-y-4 text-xs max-h-[calc(100vh-11rem)] overflow-y-auto">
                <div className="grid grid-cols-3 gap-2 rounded-md border border-[#272d3a] bg-[#0b0d10] p-2.5">
                  <div>
                    <div className="text-[10px] text-zinc-500 uppercase">Start</div>
                    <div className="font-mono text-[11px] text-zinc-300 mt-0.5 truncate">
                      {selectedNode.start_time ? new Date(selectedNode.start_time).toLocaleTimeString() : '—'}
                    </div>
                  </div>
                  <div>
                    <div className="text-[10px] text-zinc-500 uppercase">End</div>
                    <div className="font-mono text-[11px] text-zinc-300 mt-0.5 truncate">
                      {selectedNode.end_time ? new Date(selectedNode.end_time).toLocaleTimeString() : '—'}
                    </div>
                  </div>
                  <div>
                    <div className="text-[10px] text-zinc-500 uppercase">Duration</div>
                    <div className="font-mono text-[11px] text-zinc-300 mt-0.5">
                      {formatDuration(selectedNode.duration_ms)}
                    </div>
                  </div>
                </div>

                {selectedNode.error && (
                  <div className="rounded-md border border-rose-500/40 bg-rose-500/10 p-3 text-rose-200 font-mono text-[11px] break-words">
                    {selectedNode.error}
                  </div>
                )}

                <div>
                  <div className="text-zinc-400 font-medium mb-1">Input Payload</div>
                  <pre className="rounded-md border border-[#272d3a] bg-[#0b0d10] p-2.5 font-mono text-[11px] text-zinc-300 overflow-x-auto max-h-40">
                    {JSON.stringify(selectedNode.input, null, 2)}
                  </pre>
                </div>

                <div>
                  <div className="text-zinc-400 font-medium mb-1">Output Result</div>
                  <pre className="rounded-md border border-[#272d3a] bg-[#0b0d10] p-2.5 font-mono text-[11px] text-zinc-300 overflow-x-auto max-h-48">
                    {JSON.stringify(selectedNode.output, null, 2)}
                  </pre>
                </div>

                <div>
                  <div className="text-zinc-400 font-medium mb-1 flex items-center gap-1.5">
                    <Terminal className="h-3.5 w-3.5" /> Execution Logs
                  </div>
                  <pre className="rounded-md border border-[#272d3a] bg-[#0b0d10] p-2.5 font-mono text-[11px] text-emerald-300/90 overflow-x-auto max-h-56">
                    {selectedNode.logs.length > 0
                      ? selectedNode.logs.join('\n')
                      : 'No log output yet.'}
                  </pre>
                </div>

                {selectedNode.status === 'Failed' && selectedNode.retryable && (
                  <button
                    onClick={handleRetry}
                    disabled={busy}
                    className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-md bg-orange-500 text-xs font-semibold text-zinc-950 hover:bg-orange-400"
                  >
                    <RotateCcw className="h-3.5 w-3.5" /> Safe Retry Migration
                  </button>
                )}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
