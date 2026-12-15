import React, { useEffect, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  CheckCircle2,
  Database,
  FileUp,
  Layers,
  Loader2,
  Play,
  ShieldCheck,
  Wifi,
  XCircle,
} from 'lucide-react';
import { api, formatBytes } from '../api';
import type { MigrationRun, NavPage, PbixInspection } from '../types';

interface NewMigrationPageProps {
  onRunCreated: (run: MigrationRun) => void;
  onNavigate: (page: NavPage) => void;
}

const SCOPES = [
  {
    id: 'full',
    title: 'Full Migration (Data + Lakeview Dashboard)',
    desc: 'Extracts DataModel, creates Unity Catalog tables, loads data, validates parity, converts visuals, and publishes Lakeview dashboard.',
    limitations: 'Classic Report/Layout only; PBIR and unsupported visual types are flagged and skipped.',
  },
  {
    id: 'data_only',
    title: 'Table & Data Migration Only',
    desc: 'Extracts DataModel tables, sanitizes identifiers, creates UC tables, loads rows via Parquet/COPY INTO or batched INSERT, and validates counts.',
    limitations: 'Skips Lakeview dashboard generation and publishing.',
  },
  {
    id: 'dashboard_only',
    title: 'Report / Dashboard Conversion Only',
    desc: 'Parses Report/Layout, generates SQL datasets and .lvdash.json, and optionally publishes to Databricks Lakeview.',
    limitations: 'Assumes target tables already exist in Unity Catalog; DAX measures require manual/semantic translation.',
  },
  {
    id: 'extract_only',
    title: 'Data Model & Metadata Extraction Only',
    desc: 'Inspects PBIX archive, extracts schema, relationships, DAX measures, and writes local SQL & mapping artifacts without connecting to Databricks.',
    limitations: 'Does not upload data or create tables/dashboards in Databricks.',
  },
];

export function NewMigrationPage({ onRunCreated, onNavigate }: NewMigrationPageProps) {
  const [step, setStep] = useState<1 | 2 | 3 | 4>(1);

  // Step 1: Upload (supports single or multi-PBIX batch queue)
  const [dragActive, setDragActive] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [uploadPct, setUploadPct] = useState(0);
  const [uploadedFiles, setUploadedFiles] = useState<
    Array<{
      upload_id: string;
      file_name: string;
      pbix_path: string;
      file_size_bytes: number;
    }>
  >([]);
  const uploadedFile = uploadedFiles[0] || null;
  const [uploadError, setUploadError] = useState<string | null>(null);

  // Step 2: Databricks Connection & Discovery
  const [hostname, setHostname] = useState('');
  const [httpPath, setHttpPath] = useState('');
  const [authType, setAuthType] = useState('databricks-oauth');
  const [token, setToken] = useState('');
  const [hasStoredToken, setHasStoredToken] = useState(false);
  const [catalog, setCatalog] = useState('databricks_poc');
  const [schemaName, setSchemaName] = useState('');
  const [stagingVolume, setStagingVolume] = useState('');
  const [testingConn, setTestingConn] = useState(false);
  const [connResult, setConnResult] = useState<{ ok: boolean; msg: string } | null>(null);
  const [discovering, setDiscovering] = useState(false);
  const [discoveredCatalogs, setDiscoveredCatalogs] = useState<string[]>([]);
  const [discoveredSchemas, setDiscoveredSchemas] = useState<string[]>([]);
  const [discoveredVolumes, setDiscoveredVolumes] = useState<string[]>([]);

  // Step 3: Scope
  const [scope, setScope] = useState<'full' | 'data_only' | 'dashboard_only' | 'extract_only'>('full');
  const [publishDashboard, setPublishDashboard] = useState(true);

  // Step 4: Inspection Plan & Table Selection
  const [inspecting, setInspecting] = useState(false);
  const [inspection, setInspection] = useState<PbixInspection | null>(null);
  const [selectedTables, setSelectedTables] = useState<string[]>([]);
  const [inspectError, setInspectError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);
  const [planLock, setPlanLock] = useState<{ manifest_sha256: string; approver: string } | null>(null);

  useEffect(() => {
    api.getEnvSettings().then((res) => {
      const map: Record<string, string> = {};
      for (const item of res.items) {
        map[item.key] = item.value;
        if (item.key === 'DATABRICKS_TOKEN' && item.is_set) {
          setHasStoredToken(true);
        }
      }
      if (map.DATABRICKS_SERVER_HOSTNAME) setHostname(map.DATABRICKS_SERVER_HOSTNAME);
      if (map.DATABRICKS_HTTP_PATH) setHttpPath(map.DATABRICKS_HTTP_PATH);
      if (map.DATABRICKS_CATALOG) setCatalog(map.DATABRICKS_CATALOG);
      if (map.DATABRICKS_AUTH_TYPE) setAuthType(map.DATABRICKS_AUTH_TYPE);
      if (map.DATABRICKS_STAGING_VOLUME) setStagingVolume(map.DATABRICKS_STAGING_VOLUME);
      if (map.DEFAULT_TARGET_SCHEMA && !schemaName) setSchemaName(map.DEFAULT_TARGET_SCHEMA);
    }).catch(() => {});
  }, []);

  const handleFiles = async (files: FileList | File[]) => {
    setUploadError(null);
    const list = Array.from(files);
    if (list.length === 0) return;
    for (const f of list) {
      if (!f.name.toLowerCase().endsWith('.pbix') && !f.name.toLowerCase().endsWith('.pbit')) {
        setUploadError(`Invalid file type: ${f.name}. Only .pbix and .pbit files are supported.`);
        return;
      }
    }
    setUploading(true);
    setUploadPct(0);
    try {
      const results = [];
      for (let i = 0; i < list.length; i++) {
        const res = await api.uploadPbixWithProgress(list[i], (p) =>
          setUploadPct(Math.round(((i + p / 100) / list.length) * 100))
        );
        results.push(res);
      }
      setUploadedFiles(results);
      setInspection(null);
      setSelectedTables([]);
      if (!schemaName && results[0]) {
        const derived = results[0].file_name
          .replace(/\.pbix$/i, '')
          .replace(/[^A-Za-z0-9]+/g, '_')
          .replace(/^_+|_+$/g, '')
          .toUpperCase();
        setSchemaName(derived || 'PBIX_MIGRATION');
      }
    } catch (e: unknown) {
      setUploadError(e instanceof Error ? e.message : 'Upload failed');
    } finally {
      setUploading(false);
    }
  };

  const handleDiscover = async () => {
    setDiscovering(true);
    setConnResult(null);
    try {
      const res = await api.discoverDatabricks({
        server_hostname: hostname || undefined,
        http_path: httpPath || undefined,
        catalog: catalog || undefined,
        auth_type: authType,
        access_token: token || undefined,
      });
      if (res.ok) {
        setDiscoveredCatalogs(res.catalogs);
        setDiscoveredSchemas(res.schemas);
        setDiscoveredVolumes(res.volumes);
        setConnResult({
          ok: true,
          msg: `Discovered ${res.catalogs.length} catalog(s), ${res.schemas.length} schema(s), ${res.volumes.length} volume(s).`,
        });
      }
    } catch (e: unknown) {
      setConnResult({ ok: false, msg: e instanceof Error ? e.message : 'Discovery failed' });
    } finally {
      setDiscovering(false);
    }
  };

  const handleTestConn = async () => {
    setTestingConn(true);
    setConnResult(null);
    try {
      const res = await api.testDatabricksConnection({
        server_hostname: hostname || undefined,
        http_path: httpPath || undefined,
        catalog: catalog || undefined,
        auth_type: authType,
        access_token: token || undefined,
        staging_volume: stagingVolume || undefined,
      });
      setConnResult({
        ok: res.ok,
        msg: res.ok ? `Connected to ${res.workspace} (${res.catalog})` : res.error || 'Connection failed',
      });
    } catch (e: unknown) {
      setConnResult({ ok: false, msg: e instanceof Error ? e.message : 'Connection failed' });
    } finally {
      setTestingConn(false);
    }
  };

  const goToPlanReview = async () => {
    setStep(4);
    if (!uploadedFile || inspection) return;
    setInspecting(true);
    setInspectError(null);
    try {
      const plan = await api.inspectPbix(uploadedFile.pbix_path);
      setInspection(plan);
      setSelectedTables(plan.tables.map((t) => t.original_name));
    } catch (e: unknown) {
      setInspectError(e instanceof Error ? e.message : 'Failed to inspect PBIX');
    } finally {
      setInspecting(false);
    }
  };

  const handleStartMigration = async () => {
    if (uploadedFiles.length === 0) return;
    setStarting(true);
    setStartError(null);
    try {
      let lastRun: MigrationRun | null = null;
      for (const f of uploadedFiles) {
        const derivedSchema =
          uploadedFiles.length === 1
            ? schemaName || 'PBIX_MIGRATION'
            : f.file_name
                .replace(/\.pbix$/i, '')
                .replace(/[^A-Za-z0-9]+/g, '_')
                .replace(/^_+|_+$/g, '')
                .toUpperCase() || 'PBIX_MIGRATION';
        const run = await api.startMigration({
          pbix_path: f.pbix_path,
          catalog: catalog || 'databricks_poc',
          schema_name: derivedSchema,
          scope,
          publish_dashboard: publishDashboard,
          selected_tables:
            uploadedFiles.length === 1 && selectedTables.length > 0 ? selectedTables : undefined,
          server_hostname: hostname || undefined,
          http_path: httpPath || undefined,
          auth_type: authType,
          access_token: token || undefined,
          staging_volume: stagingVolume || undefined,
        });
        lastRun = run;
        onRunCreated(run);
      }
      setToken('');
      if (lastRun) onNavigate('pipeline');
    } catch (e: unknown) {
      setStartError(e instanceof Error ? e.message : 'Failed to start migration');
    } finally {
      setStarting(false);
    }
  };

  const steps = [
    { num: 1, label: 'Upload PBIX' },
    { num: 2, label: 'Connect Databricks' },
    { num: 3, label: 'Migration Scope' },
    { num: 4, label: 'Review Plan' },
  ];

  return (
    <div className="max-w-4xl space-y-6">
      {/* Stepper */}
      <div className="grid grid-cols-4 gap-2">
        {steps.map((s) => (
          <button
            key={s.num}
            type="button"
            onClick={() => {
              if (s.num === 1 || uploadedFile) {
                if (s.num === 4) goToPlanReview();
                else setStep(s.num as 1 | 2 | 3 | 4);
              }
            }}
            className={`rounded-lg border px-3 py-2.5 text-left transition-colors ${
              step === s.num
                ? 'border-orange-500/60 bg-[#1c212b] text-zinc-100'
                : step > s.num
                ? 'border-emerald-500/30 bg-[#11141a] text-emerald-300'
                : 'border-[#272d3a] bg-[#11141a] text-zinc-500'
            }`}
          >
            <div className="text-[11px] font-mono">STEP {s.num}</div>
            <div className="text-xs font-semibold truncate">{s.label}</div>
          </button>
        ))}
      </div>

      {/* Step 1: Upload PBIX */}
      {step === 1 && (
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-6 space-y-4">
          <div>
            <h2 className="text-base font-semibold text-zinc-100">Upload Power BI (.pbix) File</h2>
            <p className="text-xs text-zinc-400 mt-0.5">
              Drag and drop a classic or PBIR .pbix archive to inspect and migrate.
            </p>
          </div>

          <label
            onDragOver={(e) => {
              e.preventDefault();
              setDragActive(true);
            }}
            onDragLeave={() => setDragActive(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDragActive(false);
              if (e.dataTransfer.files?.length) handleFiles(e.dataTransfer.files);
            }}
            className={`flex flex-col items-center justify-center rounded-lg border-2 border-dashed p-10 cursor-pointer transition-colors ${
              dragActive
                ? 'border-orange-400 bg-orange-500/5'
                : 'border-[#272d3a] bg-[#0b0d10] hover:border-zinc-600'
            }`}
          >
            <FileUp className="h-8 w-8 text-orange-400 mb-3" />
            <span className="text-sm font-medium text-zinc-200">
              Drop one or more .pbix files here or click to browse
            </span>
            <span className="text-xs text-zinc-500 mt-1">Supports single migration or multi-PBIX batch queue</span>
            <input
              type="file"
              accept=".pbix,.pbit"
              multiple
              className="hidden"
              onChange={(e) => {
                if (e.target.files?.length) handleFiles(e.target.files);
              }}
            />
          </label>

          {uploading && (
            <div className="space-y-1.5">
              <div className="flex justify-between text-xs text-zinc-300">
                <span>Uploading PBIX...</span>
                <span>{uploadPct}%</span>
              </div>
              <div className="h-2 rounded-full bg-[#1c212b] overflow-hidden">
                <div className="h-full bg-orange-500 transition-all" style={{ width: `${uploadPct}%` }} />
              </div>
            </div>
          )}

          {uploadError && (
            <div className="rounded-md border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-300 flex items-center gap-2">
              <XCircle className="h-4 w-4 shrink-0" />
              {uploadError}
            </div>
          )}

          {uploadedFiles.length > 0 && (
            <div className="rounded-md border border-emerald-500/30 bg-emerald-500/10 p-3.5 flex items-center justify-between gap-4">
              <div className="flex items-center gap-3 min-w-0">
                <CheckCircle2 className="h-5 w-5 text-emerald-400 shrink-0" />
                <div className="min-w-0">
                  <div className="text-xs font-semibold text-zinc-100 truncate">
                    {uploadedFiles.length === 1
                      ? uploadedFiles[0].file_name
                      : `${uploadedFiles.length} PBIX files queued for batch migration`}
                  </div>
                  <div className="text-[11px] text-zinc-400 truncate">
                    {uploadedFiles.map((f) => `${f.file_name} (${formatBytes(f.file_size_bytes)})`).join(' · ')}
                  </div>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setStep(2)}
                className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-md bg-orange-500 text-xs font-semibold text-zinc-950 hover:bg-orange-400 shrink-0"
              >
                Next: Connect Databricks <ArrowRight className="h-3.5 w-3.5" />
              </button>
            </div>
          )}
        </div>
      )}

      {/* Step 2: Connect Databricks */}
      {step === 2 && (
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-6 space-y-4">
          <div className="flex items-center justify-between">
            <div>
              <h2 className="text-base font-semibold text-zinc-100">Connect Databricks Target</h2>
              <p className="text-xs text-zinc-400 mt-0.5">
                Pre-filled from your .env / Settings. Credentials are never logged or displayed after submission.
              </p>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={handleDiscover}
                disabled={discovering}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-[#272d3a] bg-[#161a22] text-xs font-medium text-zinc-200 hover:bg-[#1c212b]"
              >
                {discovering ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Database className="h-3.5 w-3.5 text-orange-400" />}
                Discover Catalogs
              </button>
              <button
                type="button"
                onClick={handleTestConn}
                disabled={testingConn}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-[#272d3a] bg-[#161a22] text-xs font-medium text-zinc-200 hover:bg-[#1c212b]"
              >
                {testingConn ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Wifi className="h-3.5 w-3.5 text-sky-400" />}
                Test Connection
              </button>
            </div>
          </div>

          {connResult && (
            <div
              className={`rounded-md border p-3 text-xs flex items-center gap-2 ${
                connResult.ok
                  ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
                  : 'border-rose-500/30 bg-rose-500/10 text-rose-300'
              }`}
            >
              {connResult.ok ? <ShieldCheck className="h-4 w-4" /> : <XCircle className="h-4 w-4" />}
              {connResult.msg}
            </div>
          )}

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs">
            <div>
              <label className="block text-zinc-300 mb-1">Workspace Hostname</label>
              <input
                type="text"
                value={hostname}
                onChange={(e) => setHostname(e.target.value)}
                placeholder="dbc-xxxx.cloud.databricks.com"
                className="w-full rounded-md border border-[#272d3a] bg-[#0b0d10] px-3 py-2 font-mono text-zinc-100"
              />
            </div>
            <div>
              <label className="block text-zinc-300 mb-1">SQL Warehouse HTTP Path</label>
              <input
                type="text"
                value={httpPath}
                onChange={(e) => setHttpPath(e.target.value)}
                placeholder="/sql/1.0/warehouses/xxxx"
                className="w-full rounded-md border border-[#272d3a] bg-[#0b0d10] px-3 py-2 font-mono text-zinc-100"
              />
            </div>
            <div>
              <label className="block text-zinc-300 mb-1">Authentication Method</label>
              <select
                value={authType}
                onChange={(e) => setAuthType(e.target.value)}
                className="w-full rounded-md border border-[#272d3a] bg-[#0b0d10] px-3 py-2 text-zinc-100"
              >
                <option value="databricks-oauth">Databricks OAuth (Browser SSO)</option>
                <option value="pat">Personal Access Token (PAT)</option>
              </select>
            </div>
            <div>
              <label className="block text-zinc-300 mb-1">
                Access Token {hasStoredToken && '(stored in .env)'}
              </label>
              <input
                type="password"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder={hasStoredToken ? 'Leave blank to use .env token' : 'dapi... (optional for OAuth)'}
                className="w-full rounded-md border border-[#272d3a] bg-[#0b0d10] px-3 py-2 font-mono text-zinc-100"
              />
            </div>
            <div>
              <label className="block text-zinc-300 mb-1">Unity Catalog</label>
              <input
                type="text"
                list="discovered-catalogs"
                value={catalog}
                onChange={(e) => setCatalog(e.target.value)}
                className="w-full rounded-md border border-[#272d3a] bg-[#0b0d10] px-3 py-2 font-mono text-zinc-100"
              />
              <datalist id="discovered-catalogs">
                {discoveredCatalogs.map((c) => (
                  <option key={c} value={c} />
                ))}
              </datalist>
            </div>
            <div>
              <label className="block text-zinc-300 mb-1">Target Schema</label>
              <input
                type="text"
                list="discovered-schemas"
                value={schemaName}
                onChange={(e) => setSchemaName(e.target.value.toUpperCase())}
                placeholder="MY_PBIX_SCHEMA"
                className="w-full rounded-md border border-[#272d3a] bg-[#0b0d10] px-3 py-2 font-mono text-zinc-100"
              />
              <datalist id="discovered-schemas">
                {discoveredSchemas.map((s) => (
                  <option key={s} value={s.toUpperCase()} />
                ))}
              </datalist>
            </div>
            <div className="md:col-span-2">
              <label className="block text-zinc-300 mb-1">Staging Volume (Optional, enables Parquet + COPY INTO)</label>
              <input
                type="text"
                list="discovered-volumes"
                value={stagingVolume}
                onChange={(e) => setStagingVolume(e.target.value)}
                placeholder="/Volumes/databricks_poc/default/staging"
                className="w-full rounded-md border border-[#272d3a] bg-[#0b0d10] px-3 py-2 font-mono text-zinc-100"
              />
              <datalist id="discovered-volumes">
                {discoveredVolumes.map((v) => (
                  <option key={v} value={v} />
                ))}
              </datalist>
            </div>
          </div>

          <div className="flex justify-between pt-2">
            <button
              type="button"
              onClick={() => setStep(1)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-[#272d3a] bg-[#161a22] text-xs text-zinc-300"
            >
              <ArrowLeft className="h-3.5 w-3.5" /> Back
            </button>
            <button
              type="button"
              onClick={() => setStep(3)}
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-md bg-orange-500 text-xs font-semibold text-zinc-950 hover:bg-orange-400"
            >
              Next: Migration Scope <ArrowRight className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}

      {/* Step 3: Migration Scope */}
      {step === 3 && (() => {
        const dataEnabled = scope === 'full' || scope === 'data_only';
        const dashEnabled = scope === 'full' || scope === 'dashboard_only';
        const setToggles = (nextData: boolean, nextDash: boolean) => {
          if (nextData && nextDash) setScope('full');
          else if (nextData && !nextDash) setScope('data_only');
          else if (!nextData && nextDash) setScope('dashboard_only');
          else setScope('extract_only');
        };
        return (
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-6 space-y-5">
          <div>
            <h2 className="text-base font-semibold text-zinc-100">Select Migration Scope</h2>
            <p className="text-xs text-zinc-400 mt-0.5">
              Toggle Data Layer and/or Dashboard Transfer independently, or pick a preset below.
            </p>
          </div>

          {/* Primary Layer Toggles */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div className="rounded-lg border border-[#272d3a] bg-[#0b0d10] p-4 flex items-center justify-between gap-4">
              <div>
                <div className="text-xs font-semibold text-zinc-100">Data Layer Transfer</div>
                <div className="text-[11px] text-zinc-400 mt-0.5">
                  Create Unity Catalog tables, load Parquet/INSERT rows, and validate parity.
                </div>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={dataEnabled}
                onClick={() => setToggles(!dataEnabled, dashEnabled)}
                className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors ${
                  dataEnabled ? 'bg-orange-500' : 'bg-zinc-700'
                }`}
              >
                <span
                  className={`inline-block h-5 w-5 transform rounded-full bg-white transition-transform ${
                    dataEnabled ? 'translate-x-5' : 'translate-x-0'
                  }`}
                />
              </button>
            </div>

            <div className="rounded-lg border border-[#272d3a] bg-[#0b0d10] p-4 flex items-center justify-between gap-4">
              <div>
                <div className="text-xs font-semibold text-zinc-100">Dashboard Transfer</div>
                <div className="text-[11px] text-zinc-400 mt-0.5">
                  Convert Power BI visuals to Lakeview JSON, generate SQL datasets, and deploy.
                </div>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={dashEnabled}
                onClick={() => setToggles(dataEnabled, !dashEnabled)}
                className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors ${
                  dashEnabled ? 'bg-orange-500' : 'bg-zinc-700'
                }`}
              >
                <span
                  className={`inline-block h-5 w-5 transform rounded-full bg-white transition-transform ${
                    dashEnabled ? 'translate-x-5' : 'translate-x-0'
                  }`}
                />
              </button>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {SCOPES.map((sc) => {
              const isSelected =
                sc.id === 'full'
                  ? dataEnabled && dashEnabled
                  : sc.id === 'data_only'
                  ? dataEnabled
                  : sc.id === 'dashboard_only'
                  ? dashEnabled
                  : !dataEnabled && !dashEnabled;
              const handleCardToggle = () => {
                if (sc.id === 'full') setToggles(!(dataEnabled && dashEnabled), !(dataEnabled && dashEnabled));
                else if (sc.id === 'data_only') setToggles(!dataEnabled, dashEnabled);
                else if (sc.id === 'dashboard_only') setToggles(dataEnabled, !dashEnabled);
                else setToggles(false, false);
              };
              return (
                <button
                  key={sc.id}
                  type="button"
                  onClick={handleCardToggle}
                  className={`text-left rounded-lg border p-4 transition-colors ${
                    isSelected
                      ? 'border-orange-500 bg-[#1c212b]'
                      : 'border-[#272d3a] bg-[#0b0d10] hover:border-zinc-600'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={isSelected}
                        readOnly
                        className="rounded border-[#272d3a] bg-[#0b0d10] text-orange-500 pointer-events-none"
                      />
                      <span className="text-xs font-semibold text-zinc-100">{sc.title}</span>
                    </div>
                    <Layers className={`h-4 w-4 shrink-0 ${isSelected ? 'text-orange-400' : 'text-zinc-500'}`} />
                  </div>
                  <p className="text-xs text-zinc-400 mt-1.5">{sc.desc}</p>
                  <p className="text-[11px] text-amber-300/90 mt-2">Limitation: {sc.limitations}</p>
                </button>
              );
            })}
          </div>

          {(scope === 'full' || scope === 'dashboard_only') && (
            <label className="flex items-center gap-2 text-xs text-zinc-300 pt-1 cursor-pointer">
              <input
                type="checkbox"
                checked={publishDashboard}
                onChange={(e) => setPublishDashboard(e.target.checked)}
                className="rounded border-[#272d3a] bg-[#0b0d10]"
              />
              Automatically publish Lakeview dashboard after creation
            </label>
          )}

          <div className="flex justify-between pt-2">
            <button
              type="button"
              onClick={() => setStep(2)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-[#272d3a] bg-[#161a22] text-xs text-zinc-300"
            >
              <ArrowLeft className="h-3.5 w-3.5" /> Back
            </button>
            <button
              type="button"
              onClick={goToPlanReview}
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-md bg-orange-500 text-xs font-semibold text-zinc-950 hover:bg-orange-400"
            >
              Inspect PBIX &amp; Review Plan <ArrowRight className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
        );
      })()}

      {/* Step 4: Review Migration Plan */}
      {step === 4 && (
        <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-6 space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-base font-semibold text-zinc-100">Review Migration Plan</h2>
              <p className="text-xs text-zinc-400 mt-0.5">
                Live pre-flight inspection from <span className="font-mono text-zinc-200">{uploadedFile?.file_name}</span>
              </p>
            </div>
            <div className="text-xs font-mono text-zinc-300 bg-[#161a22] border border-[#272d3a] px-2.5 py-1 rounded">
              {catalog}.{schemaName} ({scope})
            </div>
          </div>

          {inspecting && (
            <div className="flex items-center gap-2 text-xs text-zinc-300 py-8 justify-center">
              <Loader2 className="h-4 w-4 animate-spin text-orange-400" />
              Inspecting PBIX archive, DataModel, and Report/Layout...
            </div>
          )}

          {inspectError && (
            <div className="rounded-md border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-300">
              {inspectError}
            </div>
          )}

          {inspection && (
            <div className="space-y-4">
              {!inspection.has_datamodel && (
                <div className="rounded-md border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-300 flex items-center gap-2">
                  <AlertTriangle className="h-4 w-4 shrink-0" />
                  This PBIX has no embedded VertiPaq DataModel (thin report / live connection). Data extraction &amp; table transfer stages will be skipped.
                </div>
              )}

              {inspection.report_format === 'pbir' && (
                <div className="rounded-md border border-sky-500/30 bg-sky-500/10 p-3 text-xs text-sky-300 flex items-center gap-2">
                  <CheckCircle2 className="h-4 w-4 shrink-0" />
                  Detected PBIR report format — supported via PBIR parser for Lakeview dashboard conversion.
                </div>
              )}

              <div className="grid grid-cols-2 sm:grid-cols-5 gap-3 text-xs">
                <div className="rounded-md border border-[#272d3a] bg-[#0b0d10] p-3">
                  <div className="text-zinc-500">Tables</div>
                  <div className="text-lg font-semibold text-zinc-100 mt-1">{inspection.tables.length}</div>
                </div>
                <div className="rounded-md border border-[#272d3a] bg-[#0b0d10] p-3">
                  <div className="text-zinc-500">Total Rows</div>
                  <div className="text-lg font-semibold text-zinc-100 mt-1">{inspection.total_rows.toLocaleString()}</div>
                </div>
                <div className="rounded-md border border-[#272d3a] bg-[#0b0d10] p-3">
                  <div className="text-zinc-500">Relationships</div>
                  <div className="text-lg font-semibold text-zinc-100 mt-1">{inspection.relationships.length}</div>
                </div>
                <div className="rounded-md border border-[#272d3a] bg-[#0b0d10] p-3">
                  <div className="text-zinc-500">DAX Measures</div>
                  <div className="text-lg font-semibold text-zinc-100 mt-1">{inspection.measures.length}</div>
                </div>
                <div className="rounded-md border border-[#272d3a] bg-[#0b0d10] p-3">
                  <div className="text-zinc-500">Report Pages</div>
                  <div className="text-lg font-semibold text-zinc-100 mt-1">{inspection.report_pages.length}</div>
                </div>
              </div>

              {inspection.tables.length > 0 && (
                <div className="rounded-md border border-[#272d3a] overflow-hidden">
                  <div className="px-3 py-2 bg-[#161a22] text-xs font-semibold text-zinc-200 flex items-center justify-between">
                    <span className="flex items-center gap-2">
                      <Database className="h-3.5 w-3.5 text-orange-400" />
                      Select Tables to Migrate ({selectedTables.length} / {inspection.tables.length})
                    </span>
                    <div className="flex gap-2 text-[11px] font-normal">
                      <button
                        type="button"
                        onClick={() => setSelectedTables(inspection.tables.map((t) => t.original_name))}
                        className="text-orange-400 hover:underline"
                      >
                        Select All
                      </button>
                      <button
                        type="button"
                        onClick={() => setSelectedTables([])}
                        className="text-zinc-400 hover:underline"
                      >
                        Clear
                      </button>
                    </div>
                  </div>
                  <div className="max-h-52 overflow-y-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="bg-[#0b0d10] text-zinc-400 border-b border-[#272d3a]">
                        <tr>
                          <th className="px-3 py-2 w-8"></th>
                          <th className="px-3 py-2">Power BI Table</th>
                          <th className="px-3 py-2">Databricks Table</th>
                          <th className="px-3 py-2">Columns</th>
                          <th className="px-3 py-2">Rows</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[#272d3a]/60">
                        {inspection.tables.map((t) => {
                          const checked = selectedTables.includes(t.original_name);
                          return (
                            <tr key={t.original_name} className={checked ? '' : 'opacity-50'}>
                              <td className="px-3 py-2">
                                <input
                                  type="checkbox"
                                  checked={checked}
                                  onChange={() =>
                                    setSelectedTables((prev) =>
                                      checked
                                        ? prev.filter((n) => n !== t.original_name)
                                        : [...prev, t.original_name]
                                    )
                                  }
                                />
                              </td>
                              <td className="px-3 py-2 text-zinc-200">{t.original_name}</td>
                              <td className="px-3 py-2 font-mono text-orange-300">{t.sanitized_name}</td>
                              <td className="px-3 py-2 text-zinc-400">{t.column_count}</td>
                              <td className="px-3 py-2 text-zinc-300">{t.rows.toLocaleString()}</td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              <div className="rounded-md border border-[#272d3a] bg-[#0b0d10] p-3 text-xs space-y-1.5">
                <div className="font-semibold text-zinc-200">Estimated Migration Tasks</div>
                <ul className="list-disc list-inside text-zinc-400 space-y-0.5">
                  <li>Extract &amp; sanitize {inspection.tables.length} table(s) and {inspection.relationships.length} relationship(s)</li>
                  {(scope === 'full' || scope === 'data_only') && inspection.has_datamodel && (
                    <li>
                      Create Unity Catalog schema <span className="font-mono text-zinc-200">{catalog}.{schemaName}</span> and load{' '}
                      {inspection.total_rows.toLocaleString()} row(s)
                    </li>
                  )}
                  {(scope === 'full' || scope === 'dashboard_only') && (inspection.report_format === 'classic_layout' || inspection.report_format === 'pbir') && (
                    <li>
                      Convert {inspection.supported_visuals_count} supported visual(s) across {inspection.report_pages.length} page(s) to Lakeview
                      {publishDashboard ? ' and publish' : ' (draft only)'}
                    </li>
                  )}
                </ul>
              </div>

              {inspection.power_query_m && inspection.power_query_m.length > 0 && (
                <div className="rounded-md border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-200 space-y-1">
                  <div className="font-semibold">
                    Power Query (M) Transforms Detected ({inspection.power_query_m.length} table/partition)
                  </div>
                  <div className="text-[11px] text-amber-300/90">
                    {inspection.power_query_m.map((m) => `${m.table}: ${m.transforms}`).join(' · ')}
                  </div>
                </div>
              )}

              <div className="rounded-md border border-[#272d3a] bg-[#0b0d10] p-3 text-xs flex flex-wrap items-center justify-between gap-3">
                <div>
                  <div className="font-semibold text-zinc-200">Governance Plan Lock (SHA-256)</div>
                  <div className="font-mono text-[11px] text-zinc-400 mt-0.5">
                    {planLock ? `Locked: ${planLock.manifest_sha256.slice(0, 24)}... (${planLock.approver})` : 'Optional: freeze canonical plan snapshot before execution'}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={async () => {
                    const res = await api.lockPlan({
                      file: uploadedFile?.file_name,
                      catalog,
                      schemaName,
                      scope,
                      selectedTables,
                      tablesCount: inspection.tables.length,
                    });
                    setPlanLock(res);
                  }}
                  className="px-3 py-1.5 rounded border border-[#272d3a] bg-[#161a22] text-xs font-medium text-emerald-300 hover:bg-[#1c212b]"
                >
                  {planLock ? 'Re-Lock SHA-256' : 'Lock & Approve Plan'}
                </button>
              </div>

              {inspection.unsupported_visuals.length > 0 && (
                <div className="rounded-md border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-200">
                  <div className="font-semibold mb-1">
                    Unsupported Visuals ({inspection.unsupported_visuals.length}) — will be skipped
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {inspection.unsupported_visuals.map((v, i) => (
                      <span key={i} className="px-2 py-0.5 rounded bg-black/30 font-mono text-[11px]">
                        {v.page}: {v.visualType}
                      </span>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}

          {startError && (
            <div className="rounded-md border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-300">
              {startError}
            </div>
          )}

          <div className="flex justify-between pt-2">
            <button
              type="button"
              onClick={() => setStep(3)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-[#272d3a] bg-[#161a22] text-xs text-zinc-300"
            >
              <ArrowLeft className="h-3.5 w-3.5" /> Back
            </button>
            <button
              type="button"
              onClick={handleStartMigration}
              disabled={starting || inspecting || !inspection}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-md bg-orange-500 text-xs font-semibold text-zinc-950 hover:bg-orange-400 disabled:opacity-50"
            >
              {starting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
              {starting ? 'Starting Pipeline...' : 'Start Migration'}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
