import { Link } from 'react-router-dom';
import { ArrowRight, CheckCircle2, AlertCircle, RefreshCw, Clock } from 'lucide-react';

export const PLATFORM_LABELS = {
  fabric: 'Microsoft Fabric',
  pbix: 'Power BI Desktop (.pbix)',
  snowflake: 'Snowflake',
  databricks: 'Databricks Unity Catalog',
};

export default function AdvisorSetupStep({
  options,
  loadingOptions,
  schemas,
  loadingSchemas,
  sourceSchemas,
  loadingSourceSchemas,
  form,
  onChange,
  onRefreshOptions,
  onScan,
  scanning,
  scanProgress,
  recentAssessments,
  onOpenAssessment,
}) {
  const fabric = options?.fabric || {};
  const snowflake = options?.snowflake || {};
  const databricks = options?.databricks || {};
  const workspaces = fabric.workspaces || [];
  const databases = snowflake.databases || [];
  const warehouses = snowflake.warehouses || [];

  const srcPlat = form.source_platform;
  const tgtPlat = form.target_platform;

  const srcStatus = !srcPlat
    ? null
    : srcPlat === 'fabric'
      ? { ok: fabric.connected, err: fabric.error }
      : srcPlat === 'snowflake'
        ? { ok: snowflake.connected, err: snowflake.error }
        : srcPlat === 'databricks'
          ? { ok: databricks.connected, err: databricks.connected ? null : 'Configure Databricks in Settings → Connections' }
          : { ok: true, err: null };

  const tgtStatus = !tgtPlat
    ? null
    : tgtPlat === 'snowflake'
      ? { ok: snowflake.connected, err: snowflake.error }
      : tgtPlat === 'databricks'
        ? { ok: databricks.connected, err: databricks.connected ? null : 'Configure Databricks in Settings → Connections' }
        : tgtPlat === 'fabric'
          ? { ok: fabric.connected, err: fabric.error }
          : { ok: false, err: null };

  const srcReady = Boolean(
    srcPlat && (
      (srcPlat === 'fabric' && form.workspace_id?.trim()) ||
      (srcPlat === 'pbix' && form.workspace_id?.trim()) ||
      (srcPlat === 'snowflake' && form.source_database?.trim() && form.source_schema?.trim()) ||
      (srcPlat === 'databricks' && form.source_database?.trim() && form.source_schema?.trim())
    ),
  );

  const tgtReady = Boolean(
    tgtPlat && (
      (tgtPlat === 'snowflake' && form.target_database?.trim() && form.target_schema?.trim()) ||
      (tgtPlat === 'databricks' && form.target_database?.trim() && form.target_schema?.trim()) ||
      (tgtPlat === 'fabric' && form.target_database?.trim())
    ),
  );

  const canScan = srcReady && tgtReady;

  const srcSummary = !srcPlat
    ? 'Select a Source Platform'
    : srcPlat === 'fabric'
      ? `${PLATFORM_LABELS.fabric} · ${workspaces.find((w) => w.id === form.workspace_id)?.name || form.workspace_name || form.workspace_id || 'Select workspace'}`
      : srcPlat === 'pbix'
        ? `${PLATFORM_LABELS.pbix} · ${form.workspace_id || 'Select folder path'}`
        : `${PLATFORM_LABELS[srcPlat] || srcPlat} · ${(form.source_database || 'DB').toUpperCase()}.${(form.source_schema || 'SCHEMA').toUpperCase()}`;

  const tgtSummary = !tgtPlat
    ? 'Select a Target Platform'
    : tgtPlat === 'fabric'
      ? `${PLATFORM_LABELS.fabric} · ${workspaces.find((w) => w.id === form.target_database)?.name || form.target_schema || form.target_database || 'Select workspace'}`
      : `${PLATFORM_LABELS[tgtPlat] || tgtPlat} · ${(form.target_database || 'DB').toUpperCase()}.${(form.target_schema || 'SCHEMA').toUpperCase()}`;

  const inputStyle = {
    width: '100%',
    padding: '9px 12px',
    borderRadius: 8,
    background: 'var(--bg-app)',
    border: '1px solid var(--border-main)',
    color: 'var(--text-primary)',
    fontSize: 13,
    outline: 'none',
  };

  const cardStyle = {
    background: 'var(--bg-surface)',
    border: '1px solid var(--border-main)',
    borderRadius: 16,
    padding: 20,
  };

  return (
    <div className="space-y-5">
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        {/* CARD 1: SOURCE */}
        <div style={cardStyle} className="space-y-4">
          <div className="flex items-center justify-between pb-3" style={{ borderBottom: '1px solid var(--border-main)' }}>
            <div className="flex items-center gap-3">
              <span
                className="w-7 h-7 rounded-full flex items-center justify-center font-bold text-xs"
                style={{ background: 'var(--color-accent-faint)', color: 'var(--accent-blue)' }}
              >
                1
              </span>
              <div>
                <h2 className="text-sm font-semibold" style={{ color: 'var(--text-primary)' }}>
                  Select Source
                </h2>
                <p className="text-xs" style={{ color: 'var(--text-secondary)' }}>
                  Choose any source platform and workspace/schema to analyze
                </p>
              </div>
            </div>
            {srcStatus && (
              <span
                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium"
                style={{
                  background: srcStatus.ok ? 'var(--color-success-bg)' : 'var(--color-warning-bg)',
                  color: srcStatus.ok ? 'var(--color-success)' : 'var(--color-warning)',
                }}
              >
                {srcStatus.ok ? <CheckCircle2 size={13} /> : <AlertCircle size={13} />}
                {loadingOptions ? 'Checking…' : srcStatus.ok ? 'Connected' : 'Not Connected'}
              </span>
            )}
          </div>

          <div className="space-y-3.5 text-xs">
            <div className="space-y-1.5">
              <div className="flex items-center justify-between">
                <label className="block font-medium" style={{ color: 'var(--text-primary)' }}>
                  Source Platform
                </label>
                <button
                  type="button"
                  onClick={onRefreshOptions}
                  className="inline-flex items-center gap-1 text-[11px] hover:underline"
                  style={{ color: 'var(--accent-blue)' }}
                >
                  <RefreshCw size={11} className={loadingOptions ? 'animate-spin' : ''} /> Refresh Connections
                </button>
              </div>
              <select
                style={inputStyle}
                value={srcPlat}
                onChange={(e) => onChange({
                  source_platform: e.target.value,
                  workspace_id: '',
                  workspace_name: '',
                  source_database: '',
                  source_schema: '',
                })}
              >
                <option value="">-- Select Source Platform --</option>
                <option value="fabric">Microsoft Fabric (Power BI Service)</option>
                <option value="pbix">Power BI Desktop (.pbix folder)</option>
                <option value="snowflake">Snowflake (Semantic Views)</option>
                <option value="databricks">Databricks Unity Catalog</option>
              </select>
            </div>

            {srcPlat === 'fabric' && (
              <>
                <div className="space-y-1.5">
                  <label className="block font-medium" style={{ color: 'var(--text-primary)' }}>
                    Fabric Workspace
                  </label>
                  {workspaces.length > 0 ? (
                    <select
                      style={inputStyle}
                      value={form.workspace_id}
                      onChange={(e) => {
                        const ws = workspaces.find((w) => w.id === e.target.value);
                        onChange({ workspace_id: e.target.value, workspace_name: ws?.name || e.target.value });
                      }}
                    >
                      <option value="">-- Select a Fabric Workspace --</option>
                      {workspaces.map((w) => (
                        <option key={w.id} value={w.id}>{w.name}</option>
                      ))}
                    </select>
                  ) : (
                    <input
                      type="text"
                      style={inputStyle}
                      placeholder="Enter Fabric Workspace ID (or connect Fabric in Settings)"
                      value={form.workspace_id}
                      onChange={(e) => onChange({ workspace_id: e.target.value, workspace_name: e.target.value })}
                    />
                  )}
                </div>

                <div className="space-y-1.5">
                  <label className="block font-medium" style={{ color: 'var(--text-primary)' }}>
                    Usage Ranking Window
                  </label>
                  <select
                    style={inputStyle}
                    value={form.usage_window_days}
                    onChange={(e) => onChange({ usage_window_days: Number(e.target.value) })}
                  >
                    <option value={90}>Last 90 Days (Recommended)</option>
                    <option value={30}>Last 30 Days</option>
                    <option value={180}>Last 180 Days</option>
                  </select>
                </div>
              </>
            )}

            {srcPlat === 'pbix' && (
              <div className="space-y-1.5">
                <label className="block font-medium" style={{ color: 'var(--text-primary)' }}>
                  Local Folder or .pbix File Path
                </label>
                <input
                  type="text"
                  style={{ ...inputStyle, fontFamily: 'monospace' }}
                  placeholder="e.g. Examples/powerbi or /path/to/reports"
                  value={form.workspace_id}
                  onChange={(e) => onChange({ workspace_id: e.target.value, workspace_name: e.target.value })}
                />
              </div>
            )}

            {srcPlat === 'snowflake' && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="space-y-1.5">
                  <label className="block font-medium" style={{ color: 'var(--text-primary)' }}>Source Database</label>
                  {databases.length > 0 ? (
                    <select
                      style={{ ...inputStyle, fontFamily: 'monospace' }}
                      value={form.source_database}
                      onChange={(e) => onChange({ source_database: e.target.value, source_schema: '' })}
                    >
                      <option value="">-- Select Database --</option>
                      {databases.map((db) => <option key={db} value={db}>{db}</option>)}
                    </select>
                  ) : (
                    <input
                      type="text"
                      style={{ ...inputStyle, fontFamily: 'monospace' }}
                      placeholder="Database name"
                      value={form.source_database}
                      onChange={(e) => onChange({ source_database: e.target.value })}
                    />
                  )}
                </div>
                <div className="space-y-1.5">
                  <label className="block font-medium" style={{ color: 'var(--text-primary)' }}>
                    Source Schema {loadingSourceSchemas ? '(loading…)' : ''}
                  </label>
                  {sourceSchemas.length > 0 ? (
                    <select
                      style={{ ...inputStyle, fontFamily: 'monospace' }}
                      value={form.source_schema}
                      onChange={(e) => onChange({ source_schema: e.target.value })}
                    >
                      <option value="">-- Select Schema --</option>
                      {sourceSchemas.map((sc) => <option key={sc} value={sc}>{sc}</option>)}
                    </select>
                  ) : (
                    <input
                      type="text"
                      style={{ ...inputStyle, fontFamily: 'monospace' }}
                      placeholder="Schema name"
                      value={form.source_schema}
                      onChange={(e) => onChange({ source_schema: e.target.value })}
                    />
                  )}
                </div>
              </div>
            )}

            {srcPlat === 'databricks' && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="space-y-1.5">
                  <label className="block font-medium" style={{ color: 'var(--text-primary)' }}>Source Catalog</label>
                  <input
                    type="text"
                    style={{ ...inputStyle, fontFamily: 'monospace' }}
                    placeholder="e.g. main"
                    value={form.source_database}
                    onChange={(e) => onChange({ source_database: e.target.value })}
                  />
                </div>
                <div className="space-y-1.5">
                  <label className="block font-medium" style={{ color: 'var(--text-primary)' }}>Source Schema</label>
                  <input
                    type="text"
                    style={{ ...inputStyle, fontFamily: 'monospace' }}
                    placeholder="e.g. analytics"
                    value={form.source_schema}
                    onChange={(e) => onChange({ source_schema: e.target.value })}
                  />
                </div>
              </div>
            )}

            {srcStatus && !srcStatus.ok && srcStatus.err && (
              <div className="text-[11px] flex items-center justify-between gap-2" style={{ color: 'var(--color-warning)' }}>
                <span className="truncate">{srcStatus.err}</span>
                <Link to="/settings" className="underline shrink-0" style={{ color: 'var(--accent-blue)' }}>
                  Connect in Settings
                </Link>
              </div>
            )}
          </div>
        </div>

        {/* CARD 2: TARGET */}
        <div style={cardStyle} className="space-y-4">
          <div className="flex items-center justify-between pb-3" style={{ borderBottom: '1px solid var(--border-main)' }}>
            <div className="flex items-center gap-3">
              <span
                className="w-7 h-7 rounded-full flex items-center justify-center font-bold text-xs"
                style={{ background: 'var(--color-accent-faint)', color: 'var(--accent-blue)' }}
              >
                2
              </span>
              <div>
                <h2 className="text-sm font-semibold" style={{ color: 'var(--text-primary)' }}>
                  Select Target
                </h2>
                <p className="text-xs" style={{ color: 'var(--text-secondary)' }}>
                  Checks existing tables, columns, and deployed views on this target
                </p>
              </div>
            </div>
            {tgtStatus && (
              <span
                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium"
                style={{
                  background: tgtStatus.ok ? 'var(--color-success-bg)' : 'var(--color-warning-bg)',
                  color: tgtStatus.ok ? 'var(--color-success)' : 'var(--color-warning)',
                }}
              >
                {tgtStatus.ok ? <CheckCircle2 size={13} /> : <AlertCircle size={13} />}
                {loadingOptions ? 'Checking…' : tgtStatus.ok ? 'Connected' : 'Not Connected'}
              </span>
            )}
          </div>

          <div className="space-y-3.5 text-xs">
            <div className="space-y-1.5">
              <label className="block font-medium" style={{ color: 'var(--text-primary)' }}>
                Target Platform
              </label>
              <select
                style={inputStyle}
                value={tgtPlat}
                onChange={(e) => onChange({
                  target_platform: e.target.value,
                  target_database: '',
                  target_schema: '',
                  target_warehouse: '',
                })}
              >
                <option value="">-- Select Target Platform --</option>
                <option value="snowflake">Snowflake (Cortex Semantic Views)</option>
                <option value="databricks">Databricks Unity Catalog (Metric Views)</option>
                <option value="fabric">Microsoft Fabric (Power BI Service)</option>
              </select>
            </div>

            {tgtPlat === 'snowflake' && (
              <>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div className="space-y-1.5">
                    <label className="block font-medium" style={{ color: 'var(--text-primary)' }}>Target Database</label>
                    {databases.length > 0 ? (
                      <select
                        style={{ ...inputStyle, fontFamily: 'monospace' }}
                        value={form.target_database}
                        onChange={(e) => onChange({ target_database: e.target.value, target_schema: '' })}
                      >
                        <option value="">-- Select Database --</option>
                        {databases.map((db) => <option key={db} value={db}>{db}</option>)}
                      </select>
                    ) : (
                      <input
                        type="text"
                        style={{ ...inputStyle, fontFamily: 'monospace' }}
                        placeholder="e.g. SEMABRIDGE"
                        value={form.target_database}
                        onChange={(e) => onChange({ target_database: e.target.value })}
                      />
                    )}
                  </div>
                  <div className="space-y-1.5">
                    <label className="block font-medium" style={{ color: 'var(--text-primary)' }}>
                      Target Schema {loadingSchemas ? '(loading…)' : ''}
                    </label>
                    {schemas.length > 0 ? (
                      <select
                        style={{ ...inputStyle, fontFamily: 'monospace' }}
                        value={form.target_schema}
                        onChange={(e) => onChange({ target_schema: e.target.value })}
                      >
                        <option value="">-- Select Schema --</option>
                        {schemas.map((sc) => <option key={sc} value={sc}>{sc}</option>)}
                      </select>
                    ) : (
                      <input
                        type="text"
                        style={{ ...inputStyle, fontFamily: 'monospace' }}
                        placeholder="e.g. SEMABRIDGE_WORKSPACE"
                        value={form.target_schema}
                        onChange={(e) => onChange({ target_schema: e.target.value })}
                      />
                    )}
                  </div>
                </div>

                <div className="space-y-1.5">
                  <label className="block font-medium" style={{ color: 'var(--text-primary)' }}>
                    Warehouse (Optional — metadata scan runs warehouse-free)
                  </label>
                  {warehouses.length > 0 ? (
                    <select
                      style={{ ...inputStyle, fontFamily: 'monospace' }}
                      value={form.target_warehouse}
                      onChange={(e) => onChange({ target_warehouse: e.target.value })}
                    >
                      <option value="">Auto / Warehouse-Free SHOW COLUMNS</option>
                      {warehouses.map((wh) => <option key={wh} value={wh}>{wh}</option>)}
                    </select>
                  ) : (
                    <input
                      type="text"
                      style={{ ...inputStyle, fontFamily: 'monospace' }}
                      placeholder="Optional warehouse name"
                      value={form.target_warehouse}
                      onChange={(e) => onChange({ target_warehouse: e.target.value })}
                    />
                  )}
                </div>
              </>
            )}

            {tgtPlat === 'databricks' && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="space-y-1.5">
                  <label className="block font-medium" style={{ color: 'var(--text-primary)' }}>Target Catalog</label>
                  <input
                    type="text"
                    style={{ ...inputStyle, fontFamily: 'monospace' }}
                    placeholder="e.g. main"
                    value={form.target_database}
                    onChange={(e) => onChange({ target_database: e.target.value })}
                  />
                </div>
                <div className="space-y-1.5">
                  <label className="block font-medium" style={{ color: 'var(--text-primary)' }}>Target Schema</label>
                  <input
                    type="text"
                    style={{ ...inputStyle, fontFamily: 'monospace' }}
                    placeholder="e.g. semantic_layer"
                    value={form.target_schema}
                    onChange={(e) => onChange({ target_schema: e.target.value })}
                  />
                </div>
              </div>
            )}

            {tgtPlat === 'fabric' && (
              <div className="space-y-1.5">
                <label className="block font-medium" style={{ color: 'var(--text-primary)' }}>Target Fabric Workspace</label>
                {workspaces.length > 0 ? (
                  <select
                    style={inputStyle}
                    value={form.target_database}
                    onChange={(e) => {
                      const ws = workspaces.find((w) => w.id === e.target.value);
                      onChange({ target_database: e.target.value, target_schema: ws?.name || e.target.value });
                    }}
                  >
                    <option value="">-- Select Target Workspace --</option>
                    {workspaces.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
                  </select>
                ) : (
                  <input
                    type="text"
                    style={inputStyle}
                    placeholder="Enter Target Fabric Workspace ID"
                    value={form.target_database}
                    onChange={(e) => onChange({ target_database: e.target.value, target_schema: e.target.value })}
                  />
                )}
              </div>
            )}

            {tgtStatus && !tgtStatus.ok && tgtStatus.err && (
              <div className="text-[11px] flex items-center justify-between gap-2" style={{ color: 'var(--color-warning)' }}>
                <span className="truncate">{tgtStatus.err}</span>
                <Link to="/settings" className="underline shrink-0" style={{ color: 'var(--accent-blue)' }}>
                  Configure in Settings
                </Link>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* SUMMARY & SCAN CTA BAR */}
      <div
        className="rounded-2xl p-4 space-y-3 text-xs"
        style={{ background: 'var(--bg-surface)', border: '1px solid var(--border-focus)' }}
      >
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="space-y-1">
            <div className="font-semibold flex flex-wrap items-center gap-2" style={{ color: 'var(--text-primary)' }}>
              <span>{srcSummary}</span>
              <ArrowRight size={14} style={{ color: 'var(--accent-blue)' }} />
              <span className="font-mono">{tgtSummary}</span>
            </div>
            <div style={{ color: 'var(--text-secondary)' }}>
              Metadata-only scan · Ranks models by priority, checks target tables &amp; columns, lists every measure, and flags target conflicts.
            </div>
          </div>

          <button
            type="button"
            disabled={!canScan || scanning}
            onClick={onScan}
            className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl font-semibold text-xs transition-opacity"
            style={{
              background: canScan && !scanning ? 'var(--accent-blue)' : 'var(--bg-button)',
              color: canScan && !scanning ? '#ffffff' : 'var(--text-tertiary)',
              cursor: canScan && !scanning ? 'pointer' : 'not-allowed',
            }}
          >
            {scanning ? <RefreshCw size={14} className="animate-spin" /> : null}
            {scanning ? 'Scanning Workspace…' : 'Scan & Build Plan →'}
          </button>
        </div>

        {scanning && scanProgress && (
          <div
            className="rounded-xl p-3 space-y-2"
            style={{ background: 'var(--bg-app)', border: '1px solid var(--border-main)' }}
          >
            <div className="flex items-center justify-between gap-2 text-[11px]">
              <span className="font-medium" style={{ color: 'var(--text-primary)' }}>
                {scanProgress.message || 'Scanning workspace…'}
              </span>
              <span className="font-mono font-semibold" style={{ color: 'var(--accent-blue)' }}>
                {scanProgress.progress_pct ?? 0}%
              </span>
            </div>
            <div className="w-full h-1.5 rounded-full overflow-hidden" style={{ background: 'var(--border-main)' }}>
              <div
                className="h-full transition-all duration-300"
                style={{
                  width: `${Math.max(5, Math.min(100, scanProgress.progress_pct ?? 5))}%`,
                  background: 'var(--accent-blue)',
                }}
              />
            </div>
          </div>
        )}
      </div>

      {/* RECENT SAVED SCANS */}
      {recentAssessments?.length > 0 && (
        <div style={cardStyle} className="space-y-3 text-xs">
          <div className="flex items-center gap-2 font-semibold" style={{ color: 'var(--text-primary)' }}>
            <Clock size={14} style={{ color: 'var(--text-secondary)' }} />
            Recent Workspace Scans
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2.5">
            {recentAssessments.slice(0, 6).map((item) => (
              <button
                key={item.assessment_id}
                type="button"
                onClick={() => onOpenAssessment(item)}
                className="text-left p-3 rounded-xl transition-colors"
                style={{ background: 'var(--bg-app)', border: '1px solid var(--border-main)' }}
              >
                <div className="font-semibold truncate" style={{ color: 'var(--text-primary)' }}>
                  {PLATFORM_LABELS[item.source_platform] || item.source_platform} · {item.workspace_name}
                </div>
                <div className="font-mono text-[11px] truncate mt-0.5" style={{ color: 'var(--text-secondary)' }}>
                  → {PLATFORM_LABELS[item.target_platform] || item.target_platform} · {item.target_database}{item.target_schema ? `.${item.target_schema}` : ''}
                </div>
                <div className="flex items-center justify-between mt-2 text-[11px]" style={{ color: 'var(--text-tertiary)' }}>
                  <span>{item.summary?.all_total ?? 0} models · {item.summary?.suggested_pct ?? 0}% priority synced</span>
                  <span style={{ color: 'var(--accent-blue)' }}>Open →</span>
                </div>
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
