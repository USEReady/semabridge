import React, { useEffect, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Copy,
  ExternalLink,
  FolderSearch,
  HardDriveUpload,
  Layers,
  Loader2,
  Play,
  UploadCloud,
} from 'lucide-react';
import { api, formatBytes, formatDuration } from '../api';
import type { BulkInventoryResponse, BulkJob, NavPage } from '../types';
import { StatusBadge } from '../components/StatusBadge';

interface BulkMigrationPageProps {
  onSelectRun: (runId: string) => void;
  onNavigate: (page: NavPage) => void;
  onRefreshRuns: () => void;
}

export function BulkMigrationPage({
  onSelectRun,
  onNavigate,
  onRefreshRuns,
}: BulkMigrationPageProps) {
  const [folderPath, setFolderPath] = useState('');
  const [uploadedPaths, setUploadedPaths] = useState<string[]>([]);
  const [uploading, setUploading] = useState(false);
  const [analyzing, setAnalyzing] = useState(false);
  const [inventory, setInventory] = useState<BulkInventoryResponse | null>(null);
  const [selectedPaths, setSelectedPaths] = useState<string[]>([]);
  const [schemaMap, setSchemaMap] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);

  // Target & Scope
  const [catalog, setCatalog] = useState('databricks_poc');
  const [volumeDir, setVolumeDir] = useState('/Volumes/databricks_poc/default/staging/bi_reports');
  const [dataLayerOn, setDataLayerOn] = useState(true);
  const [dashTransferOn, setDashTransferOn] = useState(true);
  const [publishDash, setPublishDash] = useState(false); // Draft mode by default

  // Staging & Jobs
  const [staging, setStaging] = useState(false);
  const [batchSize, setBatchSize] = useState(10);
  const [cleanPackage, setCleanPackage] = useState(true);
  const [stageResult, setStageResult] = useState<{
    volume_dir: string;
    staged: Array<{ file_name: string; remote_path: string; bytes: number; artifact_sha256?: string; batch?: string }>;
    failed: Array<{ file_name?: string; file?: string; error: string }>;
    batches?: Array<{ batch: string; volume_dir: string; files: unknown[]; genie_command: string }>;
    genie_command: string;
  } | null>(null);
  const [copiedCmd, setCopiedCmd] = useState(false);
  const [starting, setStarting] = useState(false);
  const [activeJob, setActiveJob] = useState<BulkJob | null>(null);
  const [pastJobs, setPastJobs] = useState<BulkJob[]>([]);

  useEffect(() => {
    api.getEnvSettings().then((res) => {
      for (const item of res.items) {
        if (item.key === 'DATABRICKS_CATALOG' && item.value) setCatalog(item.value);
        if (item.key === 'DATABRICKS_STAGING_VOLUME' && item.value) {
          setVolumeDir(`${item.value.replace(/\/+$/, '')}/bi_reports`);
        }
      }
    }).catch(() => {});
    api.listBulkJobs().then((res) => {
      setPastJobs(res.jobs);
      if (res.jobs[0]) setActiveJob(res.jobs[0]);
    }).catch(() => {});
  }, []);

  // Poll active bulk job while running
  useEffect(() => {
    if (!activeJob || activeJob.status !== 'Running') return;
    const t = setInterval(async () => {
      try {
        const updated = await api.getBulkJob(activeJob.job_id);
        setActiveJob(updated);
        onRefreshRuns();
      } catch {
        // ignore
      }
    }, 2000);
    return () => clearInterval(t);
  }, [activeJob?.job_id, activeJob?.status]);

  const handleMultiUpload = async (files: FileList) => {
    setError(null);
    setUploading(true);
    try {
      const paths: string[] = [];
      for (const f of Array.from(files)) {
        if (!f.name.toLowerCase().endsWith('.pbix') && !f.name.toLowerCase().endsWith('.pbit')) {
          throw new Error(`Unsupported file: ${f.name}. Only .pbix and .pbit are allowed.`);
        }
        const res = await api.uploadPbixWithProgress(f, () => {});
        paths.push(res.pbix_path);
      }
      setUploadedPaths((prev) => [...prev, ...paths]);
      await runInventory(undefined, [...uploadedPaths, ...paths]);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Upload failed');
    } finally {
      setUploading(false);
    }
  };

  const runInventory = async (dir?: string, paths?: string[]) => {
    setError(null);
    setAnalyzing(true);
    try {
      const res = await api.bulkInventory({
        folder_path: dir !== undefined ? dir : folderPath || undefined,
        pbix_paths: paths !== undefined ? paths : uploadedPaths.length ? uploadedPaths : undefined,
      });
      setInventory(res);
      setSelectedPaths(res.reports.map((r) => r.file_path));
      const nextSchemas: Record<string, string> = {};
      for (const r of res.reports) {
        const base = r.file_name
          .replace(/\.(pbix|pbit)$/i, '')
          .replace(/[^A-Za-z0-9]+/g, '_')
          .replace(/^_+|_+$/g, '')
          .toUpperCase();
        nextSchemas[r.file_path] = base || 'PBIX_MIGRATION';
      }
      setSchemaMap(nextSchemas);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Inventory scan failed');
    } finally {
      setAnalyzing(false);
    }
  };

  const handleStageToVolume = async () => {
    if (selectedPaths.length === 0) return;
    setStaging(true);
    setError(null);
    setStageResult(null);
    try {
      const res = await api.bulkStageVolume({
        pbix_paths: selectedPaths,
        volume_dir: volumeDir,
        batch_size: batchSize,
        clean_package: cleanPackage,
      });
      setStageResult(res);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Volume staging failed');
    } finally {
      setStaging(false);
    }
  };

  const resolvedScope =
    dataLayerOn && dashTransferOn
      ? 'full'
      : dataLayerOn && !dashTransferOn
      ? 'data_only'
      : !dataLayerOn && dashTransferOn
      ? 'dashboard_only'
      : 'extract_only';

  const handleExecuteBulk = async () => {
    if (selectedPaths.length === 0) return;
    setStarting(true);
    setError(null);
    try {
      const job = await api.bulkExecute({
        items: selectedPaths.map((p) => ({
          pbix_path: p,
          schema_name: schemaMap[p] || 'PBIX_MIGRATION',
        })),
        catalog,
        scope: resolvedScope,
        publish_dashboard: publishDash,
      });
      setActiveJob(job);
      setPastJobs((prev) => [job, ...prev.filter((j) => j.job_id !== job.job_id)]);
      onRefreshRuns();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Failed to start bulk migration');
    } finally {
      setStarting(false);
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-lg font-semibold text-zinc-100">
          Bulk Migration &amp; Unity Catalog Volume Staging
        </h2>
        <p className="text-xs text-zinc-400 mt-0.5">
          Inventory and rationalize multiple .pbix/.pbit reports, stage them to a Unity Catalog Volume for Databricks Genie Code <span className="font-mono text-zinc-200">/importBI</span>, or execute a headless batch migration in draft mode.
        </p>
      </div>

      {error && (
        <div className="rounded-md border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-300">
          {error}
        </div>
      )}

      {/* Source Selection */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-4 space-y-3">
          <div className="text-xs font-semibold text-zinc-200 flex items-center gap-2">
            <FolderSearch className="h-4 w-4 text-orange-400" />
            Option A: Scan Local Directory (.pbix / .pbit)
          </div>
          <div className="flex gap-2">
            <input
              type="text"
              value={folderPath}
              onChange={(e) => setFolderPath(e.target.value)}
              placeholder="C:\Users\...\Downloads"
              className="flex-1 rounded-md border border-[#272d3a] bg-[#0b0d10] px-3 py-2 text-xs font-mono text-zinc-100"
            />
            <button
              type="button"
              onClick={() => runInventory(folderPath, [])}
              disabled={analyzing || !folderPath.trim()}
              className="px-3.5 py-2 rounded-md bg-orange-500 text-xs font-semibold text-zinc-950 hover:bg-orange-400 disabled:opacity-50"
            >
              {analyzing ? 'Scanning...' : 'Scan & Inventory'}
            </button>
          </div>
        </div>

        <label className="rounded-lg border-2 border-dashed border-[#272d3a] bg-[#11141a] p-4 flex items-center justify-center gap-3 cursor-pointer hover:border-zinc-600">
          <UploadCloud className="h-6 w-6 text-orange-400 shrink-0" />
          <div className="text-xs">
            <div className="font-semibold text-zinc-200">
              Option B: Upload Multiple .pbix / .pbit Files
            </div>
            <div className="text-zinc-400">
              {uploading ? 'Uploading & inspecting...' : `${uploadedPaths.length} file(s) uploaded`}
            </div>
          </div>
          <input
            type="file"
            accept=".pbix,.pbit"
            multiple
            className="hidden"
            onChange={(e) => {
              if (e.target.files?.length) handleMultiUpload(e.target.files);
            }}
          />
        </label>
      </div>

      {/* Inventory & Rationalization */}
      {inventory && (
        <div className="space-y-4">
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
            <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-3.5">
              <div className="text-zinc-500">Reports Discovered</div>
              <div className="text-lg font-semibold text-zinc-100 mt-1">{inventory.total_reports}</div>
            </div>
            <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-3.5">
              <div className="text-zinc-500">Total Tables</div>
              <div className="text-lg font-semibold text-zinc-100 mt-1">{inventory.total_tables}</div>
            </div>
            <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-3.5">
              <div className="text-zinc-500">Total Rows</div>
              <div className="text-lg font-semibold text-zinc-100 mt-1">{inventory.total_rows.toLocaleString()}</div>
            </div>
            <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-3.5">
              <div className="text-zinc-500">Shared / Duplicate Tables</div>
              <div className="text-lg font-semibold text-amber-300 mt-1">{inventory.shared_tables.length}</div>
            </div>
          </div>

          {inventory.shared_tables.length > 0 && (
            <div className="rounded-md border border-amber-500/30 bg-amber-500/10 p-3.5 text-xs text-amber-200 space-y-1.5">
              <div className="font-semibold flex items-center gap-2">
                <AlertTriangle className="h-4 w-4 shrink-0" />
                Rationalization Audit: {inventory.shared_tables.length} Table(s) Appear Across Multiple Reports
              </div>
              <div className="flex flex-wrap gap-1.5">
                {inventory.shared_tables.slice(0, 12).map((st) => (
                  <span key={st.table} className="px-2 py-0.5 rounded bg-black/30 font-mono text-[11px]">
                    {st.table} ({st.reports.length} reports)
                  </span>
                ))}
              </div>
            </div>
          )}

          <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
            <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] flex items-center justify-between text-xs font-semibold text-zinc-200">
              <span>Report Inventory ({selectedPaths.length} / {inventory.reports.length} selected)</span>
              <div className="flex gap-3 font-normal">
                <button
                  type="button"
                  onClick={() => setSelectedPaths(inventory.reports.map((r) => r.file_path))}
                  className="text-orange-400 hover:underline"
                >
                  Select All
                </button>
                <button
                  type="button"
                  onClick={() => setSelectedPaths([])}
                  className="text-zinc-400 hover:underline"
                >
                  Clear
                </button>
              </div>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="bg-[#0b0d10] text-zinc-400 border-b border-[#272d3a]">
                  <tr>
                    <th className="px-3 py-2 w-8"></th>
                    <th className="px-3 py-2">Report</th>
                    <th className="px-3 py-2">Format</th>
                    <th className="px-3 py-2">Target Schema</th>
                    <th className="px-3 py-2">Tables / Rows</th>
                    <th className="px-3 py-2">Pages / Visuals</th>
                    <th className="px-3 py-2">DAX</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#272d3a]/60">
                  {inventory.reports.map((r) => {
                    const checked = selectedPaths.includes(r.file_path);
                    return (
                      <tr key={r.file_path} className={checked ? '' : 'opacity-50'}>
                        <td className="px-3 py-2">
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() =>
                              setSelectedPaths((prev) =>
                                checked ? prev.filter((p) => p !== r.file_path) : [...prev, r.file_path]
                              )
                            }
                          />
                        </td>
                        <td className="px-3 py-2">
                          <div className="font-medium text-zinc-100">{r.file_name}</div>
                          <div className="text-[11px] text-zinc-500">{formatBytes(r.file_size_bytes)}</div>
                        </td>
                        <td className="px-3 py-2 font-mono text-zinc-300">{r.report_format}</td>
                        <td className="px-3 py-2">
                          <input
                            type="text"
                            value={schemaMap[r.file_path] || ''}
                            onChange={(e) =>
                              setSchemaMap((prev) => ({ ...prev, [r.file_path]: e.target.value.toUpperCase() }))
                            }
                            className="w-44 rounded border border-[#272d3a] bg-[#0b0d10] px-2 py-1 font-mono text-[11px] text-orange-300"
                          />
                        </td>
                        <td className="px-3 py-2 text-zinc-300">
                          {r.tables_count} / {r.total_rows.toLocaleString()}
                        </td>
                        <td className="px-3 py-2 text-zinc-300">
                          {r.pages_count}p · {r.supported_visuals} ok / {r.unsupported_visuals} skip
                        </td>
                        <td className="px-3 py-2 text-amber-300">{r.measures_count}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>

          {/* Execution & UC Volume Staging Controls */}
          <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-4 space-y-4 text-xs">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label className="block text-zinc-400 mb-1">Target Unity Catalog</label>
                <input
                  type="text"
                  value={catalog}
                  onChange={(e) => setCatalog(e.target.value)}
                  className="w-full rounded-md border border-[#272d3a] bg-[#0b0d10] px-3 py-2 font-mono text-zinc-100"
                />
              </div>
              <div>
                <label className="block text-zinc-400 mb-1">Unity Catalog Volume Folder (for Genie Code /importBI)</label>
                <input
                  type="text"
                  value={volumeDir}
                  onChange={(e) => setVolumeDir(e.target.value)}
                  className="w-full rounded-md border border-[#272d3a] bg-[#0b0d10] px-3 py-2 font-mono text-zinc-100"
                />
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-4 pt-2 border-t border-[#272d3a]">
              <div className="flex flex-wrap items-center gap-4">
                <label className="inline-flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={dataLayerOn} onChange={(e) => setDataLayerOn(e.target.checked)} />
                  <span className="text-zinc-200">Data Layer Transfer</span>
                </label>
                <label className="inline-flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={dashTransferOn} onChange={(e) => setDashTransferOn(e.target.checked)} />
                  <span className="text-zinc-200">Dashboard Transfer</span>
                </label>
                <label className="inline-flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={!publishDash} onChange={(e) => setPublishDash(!e.target.checked)} />
                  <span className="text-zinc-200">Draft Mode (Unpublished)</span>
                </label>
                <label className="inline-flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={cleanPackage} onChange={(e) => setCleanPackage(e.target.checked)} />
                  <span className="text-zinc-200">Clean .pbit + visual_spec.json</span>
                </label>
                <label className="inline-flex items-center gap-1.5">
                  <span className="text-zinc-400">Batch:</span>
                  <select
                    value={batchSize}
                    onChange={(e) => setBatchSize(Number(e.target.value))}
                    className="rounded border border-[#272d3a] bg-[#0b0d10] px-2 py-1 text-zinc-200"
                  >
                    {[5, 10, 15, 20].map((n) => (
                      <option key={n} value={n}>{n}/batch</option>
                    ))}
                  </select>
                </label>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={handleStageToVolume}
                  disabled={staging || selectedPaths.length === 0}
                  className="inline-flex items-center gap-1.5 px-3 py-2 rounded-md border border-[#272d3a] bg-[#161a22] text-xs font-medium text-zinc-200 hover:bg-[#1c212b] disabled:opacity-50"
                >
                  {staging ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <HardDriveUpload className="h-3.5 w-3.5 text-sky-400" />}
                  Stage to UC Volume (/importBI)
                </button>
                <button
                  type="button"
                  onClick={handleExecuteBulk}
                  disabled={starting || selectedPaths.length === 0}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-md bg-orange-500 text-xs font-semibold text-zinc-950 hover:bg-orange-400 disabled:opacity-50"
                >
                  {starting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
                  Run Bulk Migration ({selectedPaths.length})
                </button>
              </div>
            </div>

            {stageResult && (
              <div className="rounded-md border border-emerald-500/30 bg-emerald-500/10 p-3.5 space-y-2">
                <div className="flex items-center justify-between text-emerald-300 font-semibold">
                  <span className="flex items-center gap-2">
                    <CheckCircle2 className="h-4 w-4" />
                    Staged {stageResult.staged.length} file(s) to {stageResult.volume_dir}
                  </span>
                  <button
                    type="button"
                    onClick={() => {
                      navigator.clipboard.writeText(stageResult.genie_command);
                      setCopiedCmd(true);
                      setTimeout(() => setCopiedCmd(false), 2000);
                    }}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-black/30 text-[11px] text-zinc-100 hover:bg-black/50"
                  >
                    <Copy className="h-3 w-3" /> {copiedCmd ? 'Copied!' : 'Copy /importBI Command'}
                  </button>
                </div>
                <div className="font-mono text-[11px] bg-[#0b0d10] border border-[#272d3a] rounded px-3 py-2 text-orange-300">
                  {stageResult.genie_command}
                </div>
                {stageResult.batches && stageResult.batches.length > 1 && (
                  <div className="space-y-1 pt-1">
                    {stageResult.batches.map((b) => (
                      <div key={b.batch} className="font-mono text-[11px] bg-black/30 rounded px-2.5 py-1 text-zinc-300">
                        {b.batch}: {b.genie_command}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Batch Status Cards */}
      {activeJob && (
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-4 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <Layers className="h-4 w-4 text-orange-400" />
              <h3 className="text-sm font-semibold text-zinc-100">
                Bulk Job #{activeJob.job_id}
              </h3>
              <StatusBadge status={activeJob.status} />
            </div>
            <div className="text-xs text-zinc-400">
              {activeJob.completed} completed · {activeJob.running} running · {activeJob.failed} failed (of {activeJob.total})
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3">
            {activeJob.runs.map((r) => (
              <div
                key={r.run_id}
                onClick={() => {
                  onSelectRun(r.run_id);
                  onNavigate('pipeline');
                }}
                className="rounded-md border border-[#272d3a] bg-[#0b0d10] p-3.5 space-y-2 cursor-pointer hover:border-orange-500/50 transition-colors"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="text-xs font-semibold text-zinc-100 truncate">{r.pbix_name}</div>
                    <div className="text-[11px] font-mono text-zinc-400 truncate">
                      {activeJob.catalog}.{r.schema}
                    </div>
                  </div>
                  <StatusBadge status={r.status} />
                </div>
                <div className="h-1.5 w-full rounded-full bg-[#1c212b] overflow-hidden">
                  <div className="h-full bg-orange-500 transition-all" style={{ width: `${r.progress_pct}%` }} />
                </div>
                <div className="flex items-center justify-between text-[11px] text-zinc-400">
                  <span>{r.progress_pct}% · {formatDuration(r.duration_ms)}</span>
                  {r.dashboard_url && (
                    <a
                      href={r.dashboard_url}
                      target="_blank"
                      rel="noreferrer"
                      onClick={(e) => e.stopPropagation()}
                      className="inline-flex items-center gap-1 text-orange-400 hover:underline"
                    >
                      Open Draft <ExternalLink className="h-3 w-3" />
                    </a>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
