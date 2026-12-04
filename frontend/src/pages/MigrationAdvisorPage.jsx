import { useState, useEffect, useCallback, useRef } from 'react';
import { Link } from 'react-router-dom';
import { Play, X, CheckCircle2, AlertCircle } from 'lucide-react';
import { advisorApi } from '../utils/advisorApi';
import AdvisorSetupStep from '../components/advisor/AdvisorSetupStep';
import AdvisorSummaryStrip from '../components/advisor/AdvisorSummaryStrip';
import AdvisorModelInspector from '../components/advisor/AdvisorModelInspector';

export default function MigrationAdvisorPage() {
  const [step, setStep] = useState(1);
  const [options, setOptions] = useState(null);
  const [loadingOptions, setLoadingOptions] = useState(true);
  const [schemas, setSchemas] = useState([]);
  const [loadingSchemas, setLoadingSchemas] = useState(false);
  const [sourceSchemas, setSourceSchemas] = useState([]);
  const [loadingSourceSchemas, setLoadingSourceSchemas] = useState(false);

  const [form, setForm] = useState({
    source_platform: '',
    workspace_id: '',
    workspace_name: '',
    source_database: '',
    source_schema: '',
    target_platform: '',
    target_database: '',
    target_schema: '',
    target_warehouse: '',
    usage_window_days: 90,
  });

  const [assessment, setAssessment] = useState(null);
  const [recentAssessments, setRecentAssessments] = useState([]);
  const [scanning, setScanning] = useState(false);
  const [scanProgress, setScanProgress] = useState(null);
  const [scanError, setScanError] = useState('');
  const scanRunIdRef = useRef(0);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      scanRunIdRef.current += 1;
    };
  }, []);

  const [activeFilter, setActiveFilter] = useState('suggested');
  const [searchQuery, setSearchQuery] = useState('');
  const [selectedModelId, setSelectedModelId] = useState(null);
  const [checkedIds, setCheckedIds] = useState([]);

  const [syncing, setSyncing] = useState(false);
  const [batchResult, setBatchResult] = useState(null);

  const loadOptions = useCallback(async () => {
    setLoadingOptions(true);
    try {
      const [opt, saved] = await Promise.all([
        advisorApi.getOptions(),
        advisorApi.listAssessments(8).catch(() => []),
      ]);
      setOptions(opt);
      setRecentAssessments(Array.isArray(saved) ? saved : []);
    } catch (err) {
      setScanError(err.message || 'Could not load connection options.');
    } finally {
      setLoadingOptions(false);
    }
  }, []);

  useEffect(() => {
    loadOptions();
  }, [loadOptions]);

  useEffect(() => {
    const db = form.target_database?.trim();
    if (form.target_platform !== 'snowflake' || !db || !options?.snowflake?.connected) {
      setSchemas([]);
      return;
    }
    let cancelled = false;
    setLoadingSchemas(true);
    advisorApi
      .getSnowflakeSchemas(db)
      .then((res) => {
        if (cancelled) return;
        setSchemas(res?.schemas || []);
      })
      .catch(() => {
        if (!cancelled) setSchemas([]);
      })
      .finally(() => {
        if (!cancelled) setLoadingSchemas(false);
      });
    return () => {
      cancelled = true;
    };
  }, [form.target_platform, form.target_database, options?.snowflake?.connected]);

  useEffect(() => {
    const db = form.source_database?.trim();
    if (form.source_platform !== 'snowflake' || !db || !options?.snowflake?.connected) {
      setSourceSchemas([]);
      return;
    }
    let cancelled = false;
    setLoadingSourceSchemas(true);
    advisorApi
      .getSnowflakeSchemas(db)
      .then((res) => {
        if (cancelled) return;
        setSourceSchemas(res?.schemas || []);
      })
      .catch(() => {
        if (!cancelled) setSourceSchemas([]);
      })
      .finally(() => {
        if (!cancelled) setLoadingSourceSchemas(false);
      });
    return () => {
      cancelled = true;
    };
  }, [form.source_platform, form.source_database, options?.snowflake?.connected]);

  const applyScanResult = useCallback((result) => {
    setAssessment(result);
    setSelectedModelId(result.models?.[0]?.id || null);
    setCheckedIds([]);
    setActiveFilter(result.models?.some((m) => m.suggested) ? 'suggested' : 'all');
    setStep(2);
    setRecentAssessments((prev) => [result, ...prev.filter((x) => x.assessment_id !== result.assessment_id)].slice(0, 8));
  }, []);

  const handleScan = async () => {
    if (!form.source_platform || !form.target_platform) {
      setScanError('Please select both a Source Platform and a Target Platform before scanning.');
      return;
    }

    const runToken = ++scanRunIdRef.current;
    setScanning(true);
    setScanError('');
    setBatchResult(null);
    setScanProgress({
      stage: 'connecting',
      message: 'Starting workspace scan…',
      completed: 0,
      total: 0,
      progress_pct: 5,
    });

    const payload = {
      source_platform: form.source_platform,
      workspace_id: form.workspace_id.trim(),
      workspace_name: form.workspace_name || form.workspace_id.trim(),
      source_database: form.source_database?.trim() || null,
      source_schema: form.source_schema?.trim() || null,
      target_platform: form.target_platform,
      target_database: form.target_database.trim(),
      target_schema: form.target_schema.trim(),
      target_warehouse: form.target_warehouse?.trim() || null,
      usage_window_days: form.usage_window_days,
    };

    try {
      let result = null;
      try {
        let job = await advisorApi.startScan(payload);
        while (job && job.status === 'running') {
          if (!mountedRef.current || scanRunIdRef.current !== runToken) return;
          setScanProgress({
            stage: job.stage || 'running',
            message: job.message || 'Scanning workspace…',
            completed: job.completed || 0,
            total: job.total || 0,
            progress_pct: job.progress_pct ?? 10,
          });
          await new Promise((resolve) => window.setTimeout(resolve, 1000));
          if (!mountedRef.current || scanRunIdRef.current !== runToken) return;
          job = await advisorApi.getScanJob(job.job_id);
        }
        if (job?.status === 'failed') {
          throw new Error(job.error || job.message || 'Workspace scan failed.');
        }
        result = job?.assessment || null;
      } catch (startErr) {
        if (/HTTP 404|not found/i.test(String(startErr?.message || ''))) {
          result = await advisorApi.scanWorkspace(payload);
        } else {
          throw startErr;
        }
      }

      if (!mountedRef.current || scanRunIdRef.current !== runToken) return;
      if (!result) {
        throw new Error('Scan completed without returning an assessment.');
      }
      applyScanResult(result);
    } catch (err) {
      if (!mountedRef.current || scanRunIdRef.current !== runToken) return;
      setScanError(err.message || 'Workspace scan failed.');
    } finally {
      if (mountedRef.current && scanRunIdRef.current === runToken) {
        setScanning(false);
        setScanProgress(null);
      }
    }
  };

  const openSavedAssessment = (item) => {
    setScanError('');
    setAssessment(item);
    setForm((prev) => ({
      ...prev,
      source_platform: item.source_platform || prev.source_platform || '',
      workspace_id: item.workspace_id || '',
      workspace_name: item.workspace_name || '',
      source_database: item.source_platform === 'snowflake' || item.source_platform === 'databricks'
        ? (item.workspace_id?.split('.')[0] || prev.source_database || '')
        : '',
      source_schema: item.source_platform === 'snowflake' || item.source_platform === 'databricks'
        ? (item.workspace_id?.split('.')[1] || prev.source_schema || '')
        : '',
      target_platform: item.target_platform || prev.target_platform || '',
      target_database: item.target_database || '',
      target_schema: item.target_schema || '',
      target_warehouse: item.target_warehouse || '',
      usage_window_days: item.usage_window_days || 90,
    }));
    setSelectedModelId(item.models?.[0]?.id || null);
    setCheckedIds([]);
    setActiveFilter(item.models?.some((m) => m.suggested) ? 'suggested' : 'all');
    setStep(2);
  };

  const models = assessment?.models || [];
  const filteredModels = models.filter((m) => {
    const q = searchQuery.trim().toLowerCase();
    if (q && !m.name.toLowerCase().includes(q)) return false;
    if (activeFilter === 'suggested') return m.suggested;
    if (activeFilter === 'synced') return m.sync_pct > 0 || m.target_exists;
    if (activeFilter === 'pending') return m.sync_pct < 100;
    if (activeFilter === 'missing') return !m.ready_to_sync;
    if (activeFilter === 'conflicts') return (m.conflicts || []).length > 0;
    return true;
  });

  const activeModel =
    filteredModels.find((m) => m.id === selectedModelId)
    || models.find((m) => m.id === selectedModelId)
    || filteredModels[0]
    || null;

  const toggleCheck = (id, checked) => {
    setCheckedIds((prev) => (checked ? Array.from(new Set([...prev, id])) : prev.filter((x) => x !== id)));
  };

  const selectReadyPriority = () => {
    const ready = models
      .filter((m) => m.suggested && m.ready_to_sync && m.sync_pct < 100)
      .map((m) => m.id);
    setCheckedIds(ready);
  };

  const handleToggleConflict = async (conflictId, resolved) => {
    if (!assessment) return;
    try {
      const updated = await advisorApi.decideConflict(assessment.assessment_id, conflictId, resolved);
      setAssessment(updated);
    } catch (err) {
      setScanError(err.message || 'Could not save conflict decision.');
    }
  };

  const runBatchSync = async (ids) => {
    if (!assessment || !ids.length) return;
    setSyncing(true);
    try {
      const res = await advisorApi.batchSync(assessment.assessment_id, ids, false);
      setBatchResult(res);
      setCheckedIds([]);
    } catch (err) {
      setScanError(err.message || 'Batch sync failed.');
    } finally {
      setSyncing(false);
    }
  };

  const filterTabs = [
    ['suggested', `Suggested First (${models.filter((m) => m.suggested).length})`],
    ['all', `All Models (${models.length})`],
    ['synced', `Synced (${models.filter((m) => m.sync_pct > 0 || m.target_exists).length})`],
    ['pending', `Pending (${models.filter((m) => m.sync_pct < 100).length})`],
    ['missing', `Missing Data (${models.filter((m) => !m.ready_to_sync).length})`],
    ['conflicts', `Conflicts (${models.filter((m) => (m.conflicts || []).length > 0).length})`],
  ];

  return (
    <div className="p-6 pb-24 max-w-7xl mx-auto space-y-5">
      {/* Header + Clear 2-Step Switcher */}
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight" style={{ color: 'var(--text-primary)' }}>
            Enterprise Migration Advisor
          </h1>
          <p className="text-xs mt-0.5" style={{ color: 'var(--text-secondary)' }}>
            Connect your BI workspace and data target to rank priority models, check missing tables &amp; columns, and batch-sync cleanly.
          </p>
        </div>

        <div
          className="inline-flex items-center p-1 rounded-xl text-xs gap-1"
          style={{ background: 'var(--bg-surface)', border: '1px solid var(--border-main)' }}
        >
          <button
            type="button"
            onClick={() => setStep(1)}
            className="px-3.5 py-1.5 rounded-lg font-semibold transition-colors"
            style={{
              background: step === 1 ? 'var(--accent-blue)' : 'transparent',
              color: step === 1 ? '#ffffff' : 'var(--text-secondary)',
            }}
          >
            1 · Select Source &amp; Target
          </button>
          <span style={{ color: 'var(--text-tertiary)' }}>→</span>
          <button
            type="button"
            disabled={!assessment}
            onClick={() => assessment && setStep(2)}
            className="px-3.5 py-1.5 rounded-lg font-semibold transition-colors"
            style={{
              background: step === 2 ? 'var(--accent-blue)' : 'transparent',
              color: step === 2 ? '#ffffff' : assessment ? 'var(--text-secondary)' : 'var(--text-tertiary)',
              cursor: assessment ? 'pointer' : 'not-allowed',
            }}
          >
            2 · Workspace Plan &amp; Readiness
          </button>
        </div>
      </header>

      {scanError && (
        <div
          className="rounded-xl p-3.5 text-xs flex items-start justify-between gap-2.5"
          style={{ background: 'var(--color-error-bg)', border: '1px solid var(--color-error)', color: 'var(--color-error)' }}
        >
          <div className="flex items-start gap-2.5">
            <AlertCircle size={15} className="shrink-0 mt-0.5" />
            <div>{scanError}</div>
          </div>
          <button type="button" onClick={() => setScanError('')} style={{ color: 'var(--color-error)' }}>
            <X size={14} />
          </button>
        </div>
      )}

      {/* STEP 1 */}
      {step === 1 && (
        <AdvisorSetupStep
          options={options}
          loadingOptions={loadingOptions}
          schemas={schemas}
          loadingSchemas={loadingSchemas}
          sourceSchemas={sourceSchemas}
          loadingSourceSchemas={loadingSourceSchemas}
          form={form}
          onChange={(patch) => setForm((prev) => ({ ...prev, ...patch }))}
          onRefreshOptions={loadOptions}
          onScan={handleScan}
          scanning={scanning}
          scanProgress={scanProgress}
          recentAssessments={recentAssessments}
          onOpenAssessment={openSavedAssessment}
        />
      )}

      {/* STEP 2 */}
      {step === 2 && assessment && (
        <div className="space-y-5">
          <AdvisorSummaryStrip
            assessment={assessment}
            onChangeScope={() => setStep(1)}
            onRescan={handleScan}
            scanning={scanning}
            onSelectReadyPriority={selectReadyPriority}
            onSetFilter={setActiveFilter}
            selectedCount={checkedIds.length}
            readyCount={models.filter((m) => m.ready_to_sync).length}
            syncing={syncing}
            onSyncSelected={() => runBatchSync(checkedIds)}
          />

          {assessment.warnings?.length > 0 && (
            <div
              className="rounded-xl p-3 text-xs space-y-1"
              style={{ background: 'var(--color-warning-bg)', border: '1px solid var(--color-warning)', color: 'var(--text-primary)' }}
            >
              {assessment.warnings.map((w, idx) => (
                <div key={idx} className="flex items-start gap-2">
                  <AlertCircle size={13} className="shrink-0 mt-0.5" style={{ color: 'var(--color-warning)' }} />
                  <span>{w}</span>
                </div>
              ))}
            </div>
          )}

          {/* Batch Sync Result Drawer */}
          {batchResult && (
            <div
              className="rounded-xl p-4 space-y-3 text-xs"
              style={{ background: 'var(--bg-surface)', border: '1px solid var(--color-success)' }}
            >
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2 font-semibold" style={{ color: 'var(--text-primary)' }}>
                  <CheckCircle2 size={15} style={{ color: 'var(--color-success)' }} />
                  Multi-Model Batch Sync — {batchResult.queued_count} queued, {batchResult.failed_count} failed
                </div>
                <div className="flex items-center gap-3">
                  <Link to="/runs" className="underline font-medium" style={{ color: 'var(--accent-blue)' }}>
                    View Live Runs →
                  </Link>
                  <button type="button" onClick={() => setBatchResult(null)} style={{ color: 'var(--text-secondary)' }}>
                    <X size={14} />
                  </button>
                </div>
              </div>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                {(batchResult.items || []).map((it) => (
                  <div
                    key={it.model_id}
                    className="p-2.5 rounded-lg flex items-center justify-between gap-2"
                    style={{ background: 'var(--bg-app)', border: '1px solid var(--border-main)' }}
                  >
                    <div className="min-w-0">
                      <div className="font-semibold truncate" style={{ color: 'var(--text-primary)' }}>{it.model_name}</div>
                      <div className="text-[11px] truncate" style={{ color: 'var(--text-tertiary)' }}>{it.message}</div>
                    </div>
                    <span
                      className="px-2 py-0.5 rounded-full text-[11px] font-mono font-semibold shrink-0"
                      style={{
                        background: it.status === 'queued' ? 'var(--color-success-bg)' : 'var(--color-error-bg)',
                        color: it.status === 'queued' ? 'var(--color-success)' : 'var(--color-error)',
                      }}
                    >
                      {it.status}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Filter Pills + Search */}
          <div className="flex flex-wrap items-center justify-between gap-3 text-xs">
            <div className="flex flex-wrap gap-1.5">
              {filterTabs.map(([id, lbl]) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => setActiveFilter(id)}
                  className="px-3 py-1.5 rounded-lg transition-colors"
                  style={{
                    background: activeFilter === id ? 'var(--color-accent-faint)' : 'var(--bg-surface)',
                    color: activeFilter === id ? 'var(--accent-blue)' : 'var(--text-secondary)',
                    border: `1px solid ${activeFilter === id ? 'var(--border-focus)' : 'var(--border-main)'}`,
                    fontWeight: activeFilter === id ? 600 : 400,
                  }}
                >
                  {lbl}
                </button>
              ))}
            </div>
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search models…"
              className="rounded-lg px-3 py-1.5 text-xs w-56"
              style={{
                background: 'var(--bg-surface)',
                border: '1px solid var(--border-main)',
                color: 'var(--text-primary)',
                outline: 'none',
              }}
            />
          </div>

          {/* Master-Detail Split */}
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
            {/* LEFT: Clean 2-Line Model List */}
            <div
              className="lg:col-span-5 rounded-xl overflow-hidden"
              style={{ background: 'var(--bg-surface)', border: '1px solid var(--border-main)' }}
            >
              <div
                className="px-4 py-3 flex items-center justify-between text-xs"
                style={{ borderBottom: '1px solid var(--border-main)' }}
              >
                <span className="font-semibold" style={{ color: 'var(--text-primary)' }}>Models by Priority</span>
                <span className="font-mono" style={{ color: 'var(--text-tertiary)' }}>{filteredModels.length} shown</span>
              </div>

              <div className="max-h-[560px] overflow-y-auto divide-y" style={{ borderColor: 'var(--border-main)' }}>
                {filteredModels.length === 0 ? (
                  <div className="p-6 text-center text-xs" style={{ color: 'var(--text-secondary)' }}>
                    No models match this filter.
                  </div>
                ) : (
                  filteredModels.map((m) => {
                    const isActive = activeModel?.id === m.id;
                    const isChecked = checkedIds.includes(m.id);
                    const openConf = (m.conflicts || []).filter((c) => !c.resolved).length;
                    const pill = m.sync_pct === 100
                      ? { text: 'Synced 100%', bg: 'var(--color-success-bg)', fg: 'var(--color-success)' }
                      : m.sync_pct > 0
                        ? { text: `${m.sync_pct}% Synced`, bg: 'var(--color-warning-bg)', fg: 'var(--color-warning)' }
                        : !m.ready_to_sync
                          ? { text: 'Missing Data', bg: 'var(--color-error-bg)', fg: 'var(--color-error)' }
                          : m.suggested
                            ? { text: 'Ready', bg: 'var(--color-accent-faint)', fg: 'var(--accent-blue)' }
                            : { text: 'Low Usage', bg: 'var(--bg-app)', fg: 'var(--text-tertiary)' };

                    return (
                      <div
                        key={m.id}
                        onClick={() => setSelectedModelId(m.id)}
                        className="px-4 py-3.5 cursor-pointer flex items-start gap-3 text-xs transition-colors"
                        style={{
                          background: isActive ? 'var(--color-accent-faint)' : 'transparent',
                          borderLeft: `3px solid ${isActive ? 'var(--accent-blue)' : 'transparent'}`,
                          borderBottom: '1px solid var(--border-main)',
                        }}
                      >
                        <input
                          type="checkbox"
                          disabled={!m.ready_to_sync}
                          checked={isChecked}
                          onClick={(e) => e.stopPropagation()}
                          onChange={(e) => toggleCheck(m.id, e.target.checked)}
                          className="mt-0.5 shrink-0"
                        />
                        <div className="min-w-0 flex-1 space-y-1">
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-semibold truncate" style={{ color: 'var(--text-primary)' }}>
                              {m.suggested ? `#${m.rank} ` : ''}{m.name}
                            </span>
                            <span
                              className="px-2 py-0.5 rounded-full text-[11px] font-medium shrink-0"
                              style={{ background: pill.bg, color: pill.fg }}
                            >
                              {pill.text}
                            </span>
                          </div>
                          <div className="flex items-center justify-between gap-2 text-[11px]" style={{ color: 'var(--text-secondary)' }}>
                            <span>
                              {(m.views_window ?? 0).toLocaleString()} views · {(m.users_window ?? 0).toLocaleString()} users · {m.total_measures} measures
                            </span>
                            <span className="shrink-0">
                              {!m.ready_to_sync
                                ? `${m.missing_tables.length}T · ${m.missing_columns.length}C missing`
                                : openConf > 0
                                  ? `${openConf} conflict${openConf > 1 ? 's' : ''}`
                                  : m.last_viewed !== 'Unknown'
                                    ? `Refreshed ${m.last_viewed}`
                                    : 'Ready'}
                            </span>
                          </div>
                        </div>
                      </div>
                    );
                  })
                )}
              </div>
            </div>

            {/* RIGHT: 3-Tab Model Readiness Inspector */}
            <div className="lg:col-span-7">
              <AdvisorModelInspector
                model={activeModel}
                sourcePlatform={assessment.source_platform}
                targetPlatform={assessment.target_platform}
                usageWindowDays={assessment.usage_window_days || 90}
                onSyncSingle={(id) => runBatchSync([id])}
                onToggleConflict={handleToggleConflict}
                syncing={syncing}
              />
            </div>
          </div>
        </div>
      )}

      {/* FLOATING MULTI-MODEL BATCH SYNC BAR */}
      {step === 2 && checkedIds.length > 0 && (
        <div
          className="fixed bottom-5 left-1/2 -translate-x-1/2 shadow-xl rounded-full px-5 py-2.5 flex items-center gap-4 text-xs z-50"
          style={{ background: 'var(--bg-surface)', border: '1px solid var(--accent-blue)' }}
        >
          <span className="font-semibold" style={{ color: 'var(--text-primary)' }}>
            {checkedIds.length} model{checkedIds.length > 1 ? 's' : ''} selected for sync
          </span>
          <button
            type="button"
            onClick={() => setCheckedIds([])}
            style={{ color: 'var(--text-secondary)' }}
          >
            Clear
          </button>
          <button
            type="button"
            disabled={syncing}
            onClick={() => runBatchSync(checkedIds)}
            className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-full font-semibold"
            style={{ background: 'var(--accent-blue)', color: '#ffffff' }}
          >
            <Play size={12} /> {syncing ? 'Queuing…' : 'Sync Selected Models Now'}
          </button>
        </div>
      )}
    </div>
  );
}

