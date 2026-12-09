import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams, useNavigate } from 'react-router-dom';
import { authFetch } from '../utils/api';
import { useProjects } from '../hooks/useProjects';
import Modal from '../components/common/Modal';
import { ImpactReport } from '../components/ontology/GovernancePanels';
import DeployedViewSelector from '../components/common/DeployedViewSelector';
import WarehouseFilter from '../components/common/WarehouseFilter';
import EmptyState from '../components/common/EmptyState';
import DriftSchedules from '../components/drift/DriftSchedules';
import {
  Play, Check, X, RefreshCw, Clock, Layers, ShieldCheck, ArrowLeftRight,
  Trash2, CheckCircle2, AlertTriangle, Code, Sparkles, HelpCircle,
  Plus, Upload, FileText, Download, Zap, Radio, Target, Database,
} from 'lucide-react';

const CARD = {
  background: 'var(--bg-surface)',
  border: '1px solid var(--border-main)',
  borderRadius: 12,
  padding: 16,
  display: 'flex',
  flexDirection: 'column',
  gap: 12,
};
const INPUT = {
  padding: '7px 10px',
  borderRadius: 8,
  background: 'var(--bg-input)',
  border: '1px solid var(--border-main)',
  color: 'var(--text-primary)',
  fontSize: 12.5,
  outline: 'none',
};
const BTN = {
  display: 'inline-flex',
  alignItems: 'center',
  gap: 6,
  padding: '6px 12px',
  borderRadius: 8,
  border: '1px solid var(--border-main)',
  background: 'var(--bg-surface-raised)',
  color: 'var(--text-primary)',
  fontSize: 12,
  fontWeight: 600,
  cursor: 'pointer',
};
const BTN_PRIMARY = {
  ...BTN,
  borderColor: 'var(--accent-blue)',
  background: 'var(--accent-blue)',
  color: '#fff',
};

export function DriftView({ projectId = '' }) {
  const navigate = useNavigate();

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {/* ── DEDICATED DRIFT MONITORING SUITE BANNER ── */}
      <div
        style={{
          ...CARD,
          padding: 20,
          background: 'linear-gradient(135deg, var(--bg-surface) 0%, rgba(59, 130, 246, 0.06) 100%)',
          border: '1px solid var(--border-main)',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 14 }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <ShieldCheck size={18} style={{ color: 'var(--accent-blue, #3b82f6)' }} />
              <strong style={{ fontSize: 15, color: 'var(--text-primary)' }}>
                Dedicated Drift Monitoring Suite
              </strong>
            </div>
            <div style={{ fontSize: 12.5, color: 'var(--text-secondary)', marginTop: 4, maxWidth: 650 }}>
              Inspect live warehouse views, compare semantic formulas, review grouped additions/deletions, and manage sync approvals.
            </div>
          </div>

          <button
            type="button"
            onClick={() => navigate(`/drift${projectId ? `?project=${encodeURIComponent(projectId)}` : ''}`)}
            style={{
              ...BTN_PRIMARY,
              padding: '8px 16px',
              fontSize: 13,
            }}
          >
            Open Full Drift Suite <ArrowLeftRight size={14} />
          </button>
        </div>
      </div>

      {/* ── AUTOMATED DRIFT SCHEDULES ── */}
      <DriftSchedules projectId={projectId} />
    </div>
  );
}

export function ReverseSyncView({ projectId = '' }) {
  const [sfAccounts, setSfAccounts] = useState([]);
  const [biAccounts, setBiAccounts] = useState([]);
  const [sfAccountId, setSfAccountId] = useState('');
  const [biAccountId, setBiAccountId] = useState('');
  const [biWorkspaces, setBiWorkspaces] = useState([]);
  const [biWorkspaceId, setBiWorkspaceId] = useState('');
  const [biModels, setBiModels] = useState([]);
  const [biModelId, setBiModelId] = useState('');
  const [semanticViews, setSemanticViews] = useState([]);
  const [loadingViews, setLoadingViews] = useState(false);
  const [viewsStatus, setViewsStatus] = useState('');
  const [semanticView, setSemanticView] = useState('');
  const [pbipPath, setPbipPath] = useState('');
  const [preview, setPreview] = useState(null);
  const [selected, setSelected] = useState({});
  const [showTmsl, setShowTmsl] = useState(false);
  const [msg, setMsg] = useState('');

  useEffect(() => {
    authFetch('/api/accounts')
      .then((r) => (r.ok ? r.json() : []))
      .then((list) => {
        const rows = Array.isArray(list) ? list : (list?.accounts || []);
        const sf = rows.filter((a) => String(a.connector_type || '').toUpperCase() === 'SNOWFLAKE');
        const bi = rows.filter((a) => ['FABRIC', 'POWERBI', 'POWER_BI'].includes(String(a.connector_type || '').toUpperCase()));
        setSfAccounts(sf);
        setBiAccounts(bi);
        if (sf.length && !sfAccountId) {
          const def = sf.find((a) => a.is_default) || sf[0];
          setSfAccountId(def.id);
        }
        if (bi.length && !biAccountId) {
          const defBi = bi.find((a) => a.is_default) || bi[0];
          setBiAccountId(defBi.id);
        }
      })
      .catch(() => { });
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const loadSemanticViews = useCallback(async (acctId) => {
    if (!acctId && !projectId) return;
    setLoadingViews(true);
    setViewsStatus('');
    try {
      const params = new URLSearchParams();
      if (acctId) params.set('account_id', acctId);
      if (projectId) params.set('project_id', projectId);
      const res = await authFetch(`/api/reverse-sync/semantic-views?${params.toString()}`);
      const data = await res.json();
      const views = data?.views || [];
      setSemanticViews(views);
      if (views.length) {
        setSemanticView((prev) => (views.some((v) => v.fqn === prev) ? prev : views[0].fqn));
        setViewsStatus(`${views.length} semantic model(s) loaded`);
      } else {
        setViewsStatus(data?.error || 'No semantic views found in this warehouse account');
      }
    } catch (err) {
      setViewsStatus(String(err));
    } finally {
      setLoadingViews(false);
    }
  }, [projectId]);

  useEffect(() => {
    if (sfAccountId) loadSemanticViews(sfAccountId);
  }, [sfAccountId, loadSemanticViews]);

  useEffect(() => {
    setBiWorkspaces([]);
    setBiWorkspaceId('');
    setBiModels([]);
    setBiModelId('');
    if (!biAccountId) return;
    authFetch(`/api/connections/fabric/workspaces?account_id=${encodeURIComponent(biAccountId)}`)
      .then((r) => (r.ok ? r.json() : {}))
      .then((data) => {
        const ws = data?.workspaces || (Array.isArray(data) ? data : []);
        setBiWorkspaces(ws);
        if (ws.length) setBiWorkspaceId(ws[0].id || ws[0].workspace_id || '');
      })
      .catch(() => { });
  }, [biAccountId]);

  useEffect(() => {
    setBiModels([]);
    setBiModelId('');
    if (!biWorkspaceId) return;
    const q = biAccountId ? `?account_id=${encodeURIComponent(biAccountId)}` : '';
    authFetch(`/api/discovery/fabric/workspaces/${encodeURIComponent(biWorkspaceId)}/models${q}`)
      .then((r) => (r.ok ? r.json() : {}))
      .then((data) => {
        const models = data?.models || data?.items || (Array.isArray(data) ? data : []);
        setBiModels(models);
        if (models.length) setBiModelId(models[0].id || models[0].model_id || models[0].name || '');
      })
      .catch(() => { });
  }, [biWorkspaceId, biAccountId]);

  const runPreview = async () => {
    setMsg('');
    const res = await authFetch('/api/reverse-sync/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_id: projectId || undefined,
        account_id: sfAccountId || undefined,
        semantic_view: semanticView.trim() || undefined,
        pbip_path: pbipPath.trim() || undefined,
      }),
    });
    if (res.ok) {
      const data = await res.json();
      setPreview(data);
      const sel = {};
      (data.upgrades || []).forEach((_, idx) => { sel[idx] = true; });
      setSelected(sel);
    }
  };

  const selectedUpgrades = (preview?.upgrades || []).filter((_, idx) => selected[idx]);

  const applyAll = async () => {
    if (!pbipPath.trim() || !selectedUpgrades.length) return;
    const res = await authFetch('/api/reverse-sync/apply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pbip_path: pbipPath.trim(), upgrades: selectedUpgrades }),
    });
    const data = await res.json();
    setMsg(res.ok ? `Applied ${data.applied_count} additive upgrade(s) to ${data.target_file}` : (data.detail || 'Apply failed.'));
  };

  return (
    <div style={CARD}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 11.5, color: 'var(--text-secondary)' }}>
          Connected Snowflake Account
          <select style={INPUT} value={sfAccountId} onChange={(e) => setSfAccountId(e.target.value)}>
            <option value="">{sfAccounts.length ? 'Select Snowflake account…' : 'No Snowflake accounts connected'}</option>
            {sfAccounts.map((a) => (
              <option key={a.id} value={a.id}>{a.tag || a.identity_email || a.id}</option>
            ))}
          </select>
        </label>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 11.5, color: 'var(--text-secondary)' }}>
          Snowflake Semantic Model
          <div style={{ display: 'flex', gap: 6 }}>
            <select style={{ ...INPUT, flex: 1 }} value={semanticView} onChange={(e) => setSemanticView(e.target.value)}>
              <option value="">{loadingViews ? 'Loading semantic views…' : 'All / auto-discover'}</option>
              {semanticViews.map((v) => (
                <option key={v.fqn} value={v.fqn}>{v.fqn}</option>
              ))}
            </select>
            <button type="button" style={BTN} disabled={loadingViews} onClick={() => loadSemanticViews(sfAccountId)} title="Refresh Semantic Views">
              <RefreshCw size={12} />
            </button>
          </div>
        </label>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 11.5, color: 'var(--text-secondary)' }}>
          Target BI Account (Power BI / Fabric)
          <select style={INPUT} value={biAccountId} onChange={(e) => setBiAccountId(e.target.value)}>
            <option value="">{biAccounts.length ? 'Select Power BI account…' : 'Local PBIP/TMDL or TMSL script'}</option>
            {biAccounts.map((a) => (
              <option key={a.id} value={a.id}>{a.tag || a.identity_email || a.id}</option>
            ))}
          </select>
        </label>

        {biAccountId && (
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 11.5, color: 'var(--text-secondary)' }}>
            Power BI Workspace
            <select style={INPUT} value={biWorkspaceId} onChange={(e) => setBiWorkspaceId(e.target.value)}>
              <option value="">{biWorkspaces.length ? 'Select workspace…' : 'No workspaces found'}</option>
              {biWorkspaces.map((w) => (
                <option key={w.id || w.workspace_id} value={w.id || w.workspace_id}>{w.name || w.displayName || w.id}</option>
              ))}
            </select>
          </label>
        )}

        {biAccountId && (
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 11.5, color: 'var(--text-secondary)' }}>
            Power BI Semantic Model to Update
            <select style={INPUT} value={biModelId} onChange={(e) => setBiModelId(e.target.value)}>
              <option value="">{biModels.length ? 'Select semantic model…' : 'No models in workspace'}</option>
              {biModels.map((m) => (
                <option key={m.id || m.model_id || m.name} value={m.id || m.model_id || m.name}>{m.name || m.displayName || m.id}</option>
              ))}
            </select>
          </label>
        )}
      </div>

      {viewsStatus && <div style={{ fontSize: 11.5, color: 'var(--text-tertiary)' }}>{viewsStatus}</div>}

      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        <input style={{ ...INPUT, flex: 1, minWidth: 240 }} placeholder="Power BI PBIP/TMDL folder path (optional, for direct file patch)" value={pbipPath} onChange={(e) => setPbipPath(e.target.value)} />
        <button type="button" style={BTN_PRIMARY} onClick={runPreview}><ArrowLeftRight size={13} /> Preview Snowflake → BI Upgrades</button>
        {selectedUpgrades.length > 0 && pbipPath.trim() && (
          <button type="button" style={BTN} onClick={applyAll}><Check size={13} /> Insert Selected ({selectedUpgrades.length})</button>
        )}
        {preview?.tmsl_script && (
          <button type="button" style={BTN} onClick={() => setShowTmsl((v) => !v)}>{showTmsl ? 'Hide TMSL' : 'View TMSL Script'}</button>
        )}
      </div>
      {msg && <div style={{ fontSize: 12, color: 'var(--color-success)' }}>{msg}</div>}
      {preview && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <span style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
            {preview.snowflake_connected ? 'Connected to Snowflake' : `Using governed ontology (${preview.snowflake_error || 'Snowflake offline'})`} · {preview.upgrade_count} additive upgrade(s) found · {preview.existing_bi_measures} existing Power BI measure(s) preserved.
          </span>
          {(preview.upgrades || []).map((u, i) => (
            <label key={i} style={{ padding: 10, borderRadius: 8, background: 'var(--bg-app)', border: '1px solid var(--border-main)', fontSize: 12, display: 'flex', gap: 10, alignItems: 'flex-start', cursor: 'pointer' }}>
              <input type="checkbox" checked={Boolean(selected[i])} onChange={(e) => setSelected((prev) => ({ ...prev, [i]: e.target.checked }))} style={{ marginTop: 2 }} />
              <div style={{ flex: 1, minWidth: 0 }}>
                <strong style={{ color: 'var(--accent-blue)' }}>{u.action}</strong> · <b>{u.metric_name}</b> <span style={{ color: 'var(--text-tertiary)' }}>({u.source_view})</span>
                {u.dax_expression && <div style={{ fontSize: 11.5, color: 'var(--text-primary)', marginTop: 3 }}>DAX: <code>{u.dax_expression}</code></div>}
                {u.description && <div style={{ fontSize: 11, color: 'var(--text-secondary)', marginTop: 2 }}>{u.description}</div>}
              </div>
            </label>
          ))}
          {showTmsl && preview.tmsl_script && (
            <pre style={{ margin: 0, fontSize: 11, maxHeight: 260, overflow: 'auto', background: 'var(--bg-app)', padding: 10, borderRadius: 8 }}>{preview.tmsl_script}</pre>
          )}
        </div>
      )}
    </div>
  );
}

export function BiTruthView({ projectId = '' }) {
  const navigate = useNavigate();

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div
        style={{
          ...CARD,
          padding: 20,
          background: 'linear-gradient(135deg, var(--bg-surface) 0%, rgba(59, 130, 246, 0.06) 100%)',
          border: '1px solid var(--border-main)',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 14 }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <Target size={18} style={{ color: 'var(--accent-blue, #3b82f6)' }} />
              <strong style={{ fontSize: 15, color: 'var(--text-primary)' }}>
                Target-Aware BI Truth Suite
              </strong>
            </div>
            <div style={{ fontSize: 12.5, color: 'var(--text-secondary)', marginTop: 4, maxWidth: 650 }}>
              Verify warehouse queries, evaluate slice windows, manage critical deploy gates, and benchmark metric accuracy.
            </div>
          </div>

          <button
            type="button"
            onClick={() => navigate(`/bi-truth${projectId ? `?project=${encodeURIComponent(projectId)}` : ''}`)}
            style={{
              ...BTN_PRIMARY,
              padding: '8px 16px',
              fontSize: 13,
            }}
          >
            Open Full BI Truth Suite <ArrowLeftRight size={14} />
          </button>
        </div>
      </div>
    </div>
  );
}

function CrossPlatformView({ projectId }) {
  const versionTag = 'v1.0.0';
  const [preview, setPreview] = useState(null);
  const [loadingPreview, setLoadingPreview] = useState(false);
  const [accounts, setAccounts] = useState([]);
  const [accountIdsByEngine, setAccountIdsByEngine] = useState({});
  const [projectIdsByEngine, setProjectIdsByEngine] = useState({});
  const [viewsByEngine, setViewsByEngine] = useState({});
  const [showOtherModelsByEngine, setShowOtherModelsByEngine] = useState({});
  const [customQueriesByEngine, setCustomQueriesByEngine] = useState({});
  const [compiledQueries, setCompiledQueries] = useState(null);
  const [compileMeta, setCompileMeta] = useState(null);
  const [compiling, setCompiling] = useState(false);
  const [parity, setParity] = useState(null);
  const [checking, setChecking] = useState(false);
  const [history, setHistory] = useState([]);
  const [metrics, setMetrics] = useState([]);
  const [selectedMetric, setSelectedMetric] = useState('');
  const [loadingMetrics, setLoadingMetrics] = useState(false);
  const [parityMode, setParityMode] = useState('live');
  const [tolerancePct, setTolerancePct] = useState('0.01');
  const [validationError, setValidationError] = useState(null);
  const [showOverrides, setShowOverrides] = useState(false);
  const [showCompiledQueries, setShowCompiledQueries] = useState(false);
  const [showAdvancedSettings, setShowAdvancedSettings] = useState(false);
  const [inFlightEngines, setInFlightEngines] = useState(null);
  const [runElapsedSec, setRunElapsedSec] = useState(0);
  const [historyMetricFilter, setHistoryMetricFilter] = useState('');
  const [historyVerdictFilter, setHistoryVerdictFilter] = useState('ALL');
  const [hideMockRuns, setHideMockRuns] = useState(true);
  const [historyPage, setHistoryPage] = useState(0);
  const [activeTab, setActiveTab] = useState('verify');
  const [deletingHistory, setDeletingHistory] = useState(false);
  const activeProjectRef = useRef(projectId);
  const runSeqRef = useRef(0);
  const parityResultRef = useRef(null);

  const parityStorageKey = (pid) => (pid ? `semabridge.cross_platform.last_parity.${pid}` : null);

  useEffect(() => {
    const key = parityStorageKey(projectId);
    if (!key) return;
    try {
      if (parity) {
        window.sessionStorage.setItem(key, JSON.stringify(parity));
      } else {
        window.sessionStorage.removeItem(key);
      }
    } catch {
      // ignore storage quota/private mode errors
    }
  }, [parity, projectId]);

  useEffect(() => {
    if (!checking) return undefined;
    const id = setInterval(() => setRunElapsedSec((s) => s + 1), 1000);
    return () => clearInterval(id);
  }, [checking]);

  useEffect(() => {
    authFetch('/api/accounts')
      .then((r) => (r.ok ? r.json() : []))
      .then((list) => {
        const rows = Array.isArray(list) ? list : (list?.accounts || []);
        setAccounts(rows);
        const defaults = {};
        rows.forEach((a) => {
          const eng = String(a.connector_type || '').toLowerCase();
          if (eng && !defaults[eng]) defaults[eng] = a.id;
        });
        setAccountIdsByEngine(defaults);
      })
      .catch(() => { });
  }, []);

  const loadHistory = useCallback(async (pid) => {
    if (!pid) {
      setHistory([]);
      return;
    }
    try {
      const res = await authFetch(`/api/cross-platform/history?project_id=${encodeURIComponent(pid)}&limit=100`);
      if (res.ok && activeProjectRef.current === pid) {
        const data = await res.json();
        setHistory(data.runs || []);
      }
    } catch {
      // ignore
    }
  }, []);

  const deleteAllHistory = async () => {
    if (!projectId || deletingHistory) return;
    if (!window.confirm('Delete all cross-platform parity history for this project permanently? This cannot be undone.')) {
      return;
    }
    setDeletingHistory(true);
    try {
      const res = await authFetch(`/api/cross-platform/history?project_id=${encodeURIComponent(projectId)}`, {
        method: 'DELETE',
      });
      if (res.ok) {
        setHistory([]);
        setHistoryPage(0);
        setParity(null);
      }
    } catch {
      // ignore
    } finally {
      setDeletingHistory(false);
    }
  };

  const deleteSingleHistory = async (runId) => {
    if (!runId || deletingHistory) return;
    if (!window.confirm('Delete this parity run permanently?')) return;
    setDeletingHistory(true);
    try {
      const qs = projectId
        ? `project_id=${encodeURIComponent(projectId)}&run_id=${encodeURIComponent(runId)}`
        : `run_id=${encodeURIComponent(runId)}`;
      const res = await authFetch(`/api/cross-platform/history?${qs}`, { method: 'DELETE' });
      if (res.ok) {
        setHistory((prev) => prev.filter((r) => r.run_id !== runId));
        if (parity?.run_id === runId) setParity(null);
      }
    } catch {
      // ignore
    } finally {
      setDeletingHistory(false);
    }
  };

  const compileQueriesFor = useCallback(async (metricName, nextProjectIds = {}, nextViews = {}) => {
    if (!metricName) return;
    const reqProject = projectId;
    setCompiling(true);
    try {
      const cleanPids = Object.fromEntries(
        Object.entries(nextProjectIds || {}).filter(([, v]) => Boolean(v))
      );
      const cleanViews = Object.fromEntries(
        Object.entries(nextViews || {}).filter(([, v]) => Boolean(v))
      );
      const res = await authFetch('/api/cross-platform/compile', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_id: reqProject || undefined,
          project_ids: Object.keys(cleanPids).length > 0 ? cleanPids : undefined,
          views: Object.keys(cleanViews).length > 0 ? cleanViews : undefined,
          metric_name: metricName,
          engines: ['snowflake', 'databricks', 'fabric'],
        }),
      });
      if (res.ok && activeProjectRef.current === reqProject) {
        const data = await res.json();
        setCompiledQueries(data.engines || null);
        setCompileMeta({
          logical_model_id: data.logical_model_id || '',
          logical_model_name: data.logical_model_name || '',
          cross_project: Boolean(data.cross_project),
          cross_model: Boolean(data.cross_model),
          cross_project_note: data.cross_project_note || '',
        });
      }
    } catch {
      // ignore
    } finally {
      if (activeProjectRef.current === reqProject) {
        setCompiling(false);
      }
    }
  }, [projectId]);

  const handleMetricSelect = useCallback(async (metricName) => {
    runSeqRef.current += 1;
    setSelectedMetric(metricName);
    setCustomQueriesByEngine({});
    setShowOverrides(false);
    setCompiledQueries(null);
    setParity(null);
    setValidationError(null);
    if (!metricName) return;
    await compileQueriesFor(metricName, projectIdsByEngine, viewsByEngine);
  }, [compileQueriesFor, projectIdsByEngine, viewsByEngine]);

  const handleEngineProjectChange = useCallback(async (eng, nextPid) => {
    const nextMap = { ...projectIdsByEngine, [eng]: nextPid };
    const nextViews = { ...viewsByEngine, [eng]: '' };
    setProjectIdsByEngine(nextMap);
    setViewsByEngine(nextViews);
    setParity(null);
    if (selectedMetric) {
      await compileQueriesFor(selectedMetric, nextMap, nextViews);
    }
  }, [compileQueriesFor, projectIdsByEngine, viewsByEngine, selectedMetric]);

  const handleEngineViewChange = useCallback(async (eng, nextView) => {
    const nextViews = { ...viewsByEngine, [eng]: nextView };
    setViewsByEngine(nextViews);
    setParity(null);
    if (selectedMetric) {
      await compileQueriesFor(selectedMetric, projectIdsByEngine, nextViews);
    }
  }, [compileQueriesFor, projectIdsByEngine, viewsByEngine, selectedMetric]);

  useEffect(() => {
    activeProjectRef.current = projectId;
    runSeqRef.current += 1;
    // Stage 5: Clear all project-scoped state on project switch
    setMetrics([]);
    setSelectedMetric('');
    setProjectIdsByEngine({});
    setViewsByEngine({});
    setShowOtherModelsByEngine({});
    setCustomQueriesByEngine({});
    setShowOverrides(false);
    setCompiledQueries(null);
    setCompileMeta(null);
    setPreview(null);
    let restoredParity = null;
    if (projectId) {
      try {
        const saved = window.sessionStorage.getItem(`semabridge.cross_platform.last_parity.${projectId}`);
        if (saved) restoredParity = JSON.parse(saved);
      } catch {
        restoredParity = null;
      }
    }
    setParity(restoredParity);
    setHistory([]);
    setValidationError(null);

    if (!projectId) return;

    const reqProject = projectId;
    setLoadingMetrics(true);
    authFetch(`/api/reconciliation/project-metrics?project_id=${encodeURIComponent(reqProject)}`)
      .then((r) => (r.ok ? r.json() : { metrics: [] }))
      .then((data) => {
        if (activeProjectRef.current === reqProject) {
          setMetrics(data.metrics || []);
        }
      })
      .catch(() => { })
      .finally(() => {
        if (activeProjectRef.current === reqProject) {
          setLoadingMetrics(false);
        }
      });
    loadHistory(reqProject);
  }, [projectId, loadHistory]);

  const loadPreview = async () => {
    const reqProject = projectId;
    setLoadingPreview(true);
    try {
      const res = await authFetch('/api/cross-platform/preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_id: reqProject || undefined,
          metric: selectedMetric || undefined,
          version_tag: versionTag,
        }),
      });
      if (res.ok && activeProjectRef.current === reqProject) {
        const data = await res.json();
        setPreview(data);
        if ((!metrics || metrics.length === 0) && data.metrics?.length > 0) {
          setMetrics(data.metrics);
        }
      }
    } finally {
      if (activeProjectRef.current === reqProject) {
        setLoadingPreview(false);
      }
    }
  };

  const runParity = async () => {
    setValidationError(null);
    const trimmedTol = String(tolerancePct ?? '').trim();
    const parsedTol = Number(trimmedTol);
    if (trimmedTol === '' || Number.isNaN(parsedTol) || parsedTol < 0 || parsedTol > 100) {
      setValidationError('Tolerance % must be between 0 and 100.');
      return;
    }

    const activeCustomQueries = Object.fromEntries(
      Object.entries(customQueriesByEngine)
        .map(([k, v]) => [k, String(v || '').trim()])
        .filter(([, v]) => Boolean(v))
    );
    const hasCustomQuery = Object.keys(activeCustomQueries).length > 0;
    if (!selectedMetric && !hasCustomQuery) {
      setValidationError('Please select a metric or enter a custom query before running parity.');
      return;
    }

    const reqProject = projectId;
    const seq = ++runSeqRef.current;
    const activeAccountIds = Object.fromEntries(
      Object.entries(accountIdsByEngine).filter(([, v]) => Boolean(v))
    );
    const activeProjectIds = Object.fromEntries(
      parityEngines
        .map((eng) => [eng, projectIdsByEngine[eng] || ''])
        .filter(([, v]) => Boolean(v))
    );
    const activeViews = Object.fromEntries(
      parityEngines
        .map((eng) => [eng, viewsByEngine[eng] || ''])
        .filter(([, v]) => Boolean(v))
    );
    const initialProgress = {};
    parityEngines.forEach((eng) => {
      const hasCustom = Boolean(String(customQueriesByEngine[eng] || '').trim());
      const isCfg = parityMode === 'mock' || hasCustom || Boolean(compiledQueries?.[eng]?.configured);
      initialProgress[eng] = isCfg ? 'querying' : 'not_configured';
    });
    setRunElapsedSec(0);
    setInFlightEngines(initialProgress);
    setParity(null);
    setChecking(true);
    try {
      const res = await authFetch('/api/cross-platform/parity-check', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        timeoutMs: 180000,
        body: JSON.stringify({
          project_id: reqProject || undefined,
          project_ids: Object.keys(activeProjectIds).length > 0 ? activeProjectIds : undefined,
          views: Object.keys(activeViews).length > 0 ? activeViews : undefined,
          metric_name: selectedMetric || undefined,
          engines: parityEngines,
          mode: parityMode,
          tolerance_pct: parsedTol,
          custom_queries: hasCustomQuery ? activeCustomQueries : undefined,
          account_ids: Object.keys(activeAccountIds).length > 0 ? activeAccountIds : undefined,
        }),
      });
      if (activeProjectRef.current !== reqProject || runSeqRef.current !== seq) return;
      if (res.ok) {
        setParity(await res.json());
        loadHistory(reqProject);
        requestAnimationFrame(() => {
          parityResultRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        });
      } else {
        const err = await res.json().catch(() => ({}));
        const msg = err.detail || 'Parity check request failed';
        setParity({
          parity_passed: false,
          verdict: 'ERROR',
          verdict_label: /timed out/i.test(msg) ? 'REQUEST TIMED OUT' : 'EXECUTION ERROR',
          error: msg,
        });
      }
    } catch (exc) {
      if (activeProjectRef.current === reqProject && runSeqRef.current === seq) {
        const msg = String(exc?.message || exc);
        setParity({
          parity_passed: false,
          verdict: 'ERROR',
          verdict_label: /timed out/i.test(msg) ? 'REQUEST TIMED OUT' : 'EXECUTION ERROR',
          error: msg,
        });
      }
    } finally {
      if (activeProjectRef.current === reqProject && runSeqRef.current === seq) {
        setChecking(false);
        setInFlightEngines(null);
      }
    }
  };

  const parityEngines = compiledQueries && Object.keys(compiledQueries).length > 0
    ? Object.keys(compiledQueries)
    : ['snowflake', 'databricks', 'fabric'];

  const accountsForEngine = (eng) =>
    accounts.filter((a) => String(a.connector_type || '').toLowerCase() === String(eng || '').toLowerCase());

  const engineTargetLabel = (platform) => {
    const p = String(platform || '').toLowerCase();
    const selectedId = accountIdsByEngine[p];
    const acc = accountsForEngine(p).find((a) => a.id === selectedId);
    if (acc) return acc.tag || acc.identity_email || acc.id;
    const label = p ? `${p.charAt(0).toUpperCase()}${p.slice(1)}` : 'Engine';
    return p === 'fabric' ? 'Project Fabric workspace' : `Project ${label} target`;
  };

  const hasAnyCustomQuery = Object.values(customQueriesByEngine).some((v) => Boolean(String(v || '').trim()));
  const allEnginesUnconfigured = Boolean(
    compiledQueries &&
    Object.keys(compiledQueries).length > 0 &&
    Object.values(compiledQueries).every((c) => !c?.configured)
  );
  const runDisabledReason = checking
    ? 'Parity run in flight…'
    : !projectId
      ? 'Select a project to run parity'
      : (!selectedMetric && !hasAnyCustomQuery)
        ? 'Select a metric or enter a custom query override'
        : (parityMode !== 'mock' && allEnginesUnconfigured && !hasAnyCustomQuery)
          ? 'No parity engine configured for this project'
          : '';

  const exportEvidence = (run) => {
    if (!run) return;
    const isMock = run.mode === 'mock';
    const isPartial = Boolean(run.partial);
    const passed = Boolean(run.parity_passed ?? (run.verdict === 'PASS'));
    const payload = {
      run_id: run.run_id || null,
      project_id: run.project_id || projectId || null,
      project_ids: run.project_ids || projectIdsByEngine || null,
      metric_name: run.metric_name || selectedMetric || null,
      verdict: run.verdict || null,
      verdict_label: run.verdict_label || null,
      mode: run.mode || parityMode,
      mock_run: isMock,
      partial_run: isPartial,
      certifiable: !isMock && !isPartial && passed,
      tolerance_pct: run.tolerance_pct ?? null,
      compared_count: run.compared_count ?? 0,
      requested_count: run.requested_count ?? (run.results?.length || 0),
      executed_at: run.executed_at || new Date().toISOString(),
      owner_id: run.owner_id || null,
      diverging_pairs: run.diverging_pairs || [],
      results: (run.results || []).map((r) => ({
        platform: r.platform,
        target: engineTargetLabel(r.platform),
        status: r.status,
        value: r.value ?? null,
        execution_ms: r.execution_ms ?? null,
        query_text: r.query_text || null,
        error: r.error || null,
      })),
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `cross-platform-parity-${(payload.metric_name || 'custom').replace(/[^a-zA-Z0-9_-]/g, '_')}-${payload.run_id || 'evidence'}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const ENGINE_STATUS_STYLE = {
    SUCCESS: { label: 'Succeeded', color: 'var(--color-success, #22c55e)', bg: 'rgba(34, 197, 94, 0.14)' },
    NO_VALUE: { label: 'No usable value', color: 'var(--color-warning, #f59e0b)', bg: 'rgba(245, 158, 11, 0.14)' },
    EXECUTION_FAILED: { label: 'Failed to execute', color: 'var(--color-error, #ef4444)', bg: 'rgba(239, 68, 68, 0.14)' },
    NOT_CONFIGURED: { label: 'Not configured', color: 'var(--text-tertiary, #94a3b8)', bg: 'rgba(148, 163, 184, 0.14)' },
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        {[
          { id: 'verify', label: 'Verify', icon: ArrowLeftRight },
          { id: 'history', label: `History (${history.length})`, icon: Clock },
        ].map((t) => {
          const Icon = t.icon;
          const active = activeTab === t.id;
          return (
            <button
              key={t.id}
              type="button"
              onClick={() => setActiveTab(t.id)}
              style={{
                ...BTN,
                padding: '6px 12px',
                fontSize: 12,
                fontWeight: active ? 700 : 600,
                background: active ? 'var(--accent-blue, #6366f1)' : 'var(--bg-surface)',
                color: active ? '#fff' : 'var(--text-secondary)',
                border: active ? '1px solid var(--accent-blue, #6366f1)' : '1px solid var(--border-main)',
              }}
            >
              <Icon size={13} /> {t.label}
            </button>
          );
        })}
      </div>

      {activeTab === 'verify' && (
      <>
      <div style={CARD}>
        <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12, fontWeight: 600, color: 'var(--text-primary)', flex: '1 1 280px', minWidth: 240 }}>
            Metric to Verify
            <select
              style={{ ...INPUT, fontSize: 13, padding: '8px 10px' }}
              value={selectedMetric}
              onChange={(e) => handleMetricSelect(e.target.value)}
              aria-label="Metric to verify"
            >
              <option value="">{metrics.length ? 'Select metric to verify…' : (loadingMetrics ? 'Loading metrics…' : 'No metrics in project')}</option>
              {metrics.map((m) => (
                <option key={m.name} value={m.name}>
                  {m.label ? `${m.label} (${m.name})` : m.name}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            style={{
              ...BTN_PRIMARY,
              padding: '8px 14px',
              opacity: runDisabledReason ? 0.55 : 1,
              cursor: runDisabledReason ? 'not-allowed' : 'pointer',
            }}
            disabled={Boolean(runDisabledReason)}
            title={runDisabledReason || 'Run Cross-Platform Parity'}
            onClick={runParity}
          >
            <Play size={13} /> {checking ? 'Running Parity…' : 'Run Cross-Platform Parity'}
          </button>
          <button type="button" style={BTN} disabled={loadingPreview} onClick={loadPreview}>
            <Layers size={13} /> {loadingPreview ? 'Compiling…' : 'Preview Definitions'}
          </button>
          {(compiling || compiledQueries) && (
            <button type="button" style={BTN} onClick={() => setShowCompiledQueries((v) => !v)}>
              <Code size={13} /> {showCompiledQueries ? 'Hide Compiled Queries' : 'Show Compiled Queries'}
            </button>
          )}
          <button
            type="button"
            style={BTN}
            onClick={() => setShowOverrides((v) => !v)}
          >
            <Code size={13} /> {showOverrides || hasAnyCustomQuery ? 'Hide Query Overrides' : 'Custom Query Override'}
          </button>
          <button
            type="button"
            style={BTN}
            onClick={() => setShowAdvancedSettings((v) => !v)}
          >
            {showAdvancedSettings ? 'Hide Advanced' : `Advanced (${parityMode}, ${tolerancePct || '0.01'}%)`}
          </button>
        </div>

        {showAdvancedSettings && (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: 10, paddingTop: 4, borderTop: '1px solid var(--border-subtle)' }}>
            {['snowflake', 'databricks'].map((eng) => {
              const engAccounts = accountsForEngine(eng);
              const title = `${eng.charAt(0).toUpperCase()}${eng.slice(1)} Account`;
              const compiledInfo = compiledQueries?.[eng];
              const isEngineUnavailable = Boolean(compiledQueries && compiledInfo && !compiledInfo.configured);
              const unavailReason = compiledInfo?.reason || `No ${eng} deployment for this project`;
              return (
                <label key={eng} style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 11.5, color: 'var(--text-secondary)' }}>
                  {title}
                  <select
                    style={{
                      ...INPUT,
                      opacity: isEngineUnavailable ? 0.55 : 1,
                      cursor: isEngineUnavailable ? 'not-allowed' : 'pointer',
                    }}
                    disabled={isEngineUnavailable}
                    title={isEngineUnavailable ? unavailReason : title}
                    value={accountIdsByEngine[eng] || ''}
                    onChange={(e) => setAccountIdsByEngine((prev) => ({ ...prev, [eng]: e.target.value }))}
                  >
                    <option value="">
                      {isEngineUnavailable
                        ? `Unavailable — no ${eng} deployment`
                        : (engAccounts.length ? `Select ${eng}…` : `No ${eng} connected`)}
                    </option>
                    {engAccounts.map((a) => <option key={a.id} value={a.id}>{a.tag || a.identity_email || a.id}</option>)}
                  </select>
                </label>
              );
            })}
            <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 11.5, color: 'var(--text-secondary)' }}>
              Execution Mode
              <select
                style={INPUT}
                value={parityMode}
                onChange={(e) => {
                  runSeqRef.current += 1;
                  setParityMode(e.target.value);
                  setParity(null);
                }}
              >
                <option value="live">Live Engine</option>
                <option value="mock">Mock / Baseline</option>
              </select>
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 11.5, color: 'var(--text-secondary)' }}>
              Tolerance %
              <input
                style={INPUT}
                type="number"
                min="0"
                max="100"
                step="0.01"
                value={tolerancePct}
                onChange={(e) => setTolerancePct(e.target.value)}
                placeholder="0.01"
              />
            </label>
          </div>
        )}

        {validationError && (
          <div style={{ fontSize: 12, color: 'var(--color-error, #ef4444)', background: 'rgba(239, 68, 68, 0.08)', padding: '6px 10px', borderRadius: 6 }}>
            {validationError}
          </div>
        )}

        {(runDisabledReason || (checking && inFlightEngines)) && (
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            {runDisabledReason && !checking && (
              <span style={{ fontSize: 11.5, color: 'var(--text-tertiary)' }}>
                {runDisabledReason}
              </span>
            )}
            {checking && inFlightEngines && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 11.5 }}>
                <span style={{ color: 'var(--text-secondary)', fontWeight: 600 }}>
                  Running ({runElapsedSec}s):
                </span>
                {parityEngines.map((eng) => {
                  const st = inFlightEngines[eng];
                  const isQ = st === 'querying';
                  return (
                    <span
                      key={eng}
                      style={{
                        fontSize: 10.5,
                        padding: '2px 7px',
                        borderRadius: 4,
                        background: isQ ? 'rgba(99, 102, 241, 0.16)' : 'rgba(148, 163, 184, 0.14)',
                        color: isQ ? 'var(--accent-blue, #818cf8)' : 'var(--text-tertiary)',
                        fontWeight: 600,
                        textTransform: 'capitalize',
                      }}
                    >
                      {eng}: {isQ ? 'Querying…' : 'Skipped (not configured)'}
                    </span>
                  );
                })}
              </div>
            )}
          </div>
        )}

        {/* Logical model banner & per-engine resolved deployment cards */}
        {(compiling || compiledQueries) && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {compileMeta?.logical_model_name && (
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, padding: '6px 10px', borderRadius: 6, background: compileMeta.cross_project ? 'rgba(245, 158, 11, 0.08)' : 'var(--bg-app)', border: `1px solid ${compileMeta.cross_project ? 'rgba(245, 158, 11, 0.35)' : 'var(--border-subtle)'}`, fontSize: 11.5 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <span style={{ color: 'var(--text-tertiary)' }}>Logical Model:</span>
                  <strong style={{ color: 'var(--text-primary)' }}>{compileMeta.logical_model_name}</strong>
                  {compileMeta.logical_model_id && (
                    <span style={{ fontFamily: 'monospace', fontSize: 10.5, color: 'var(--text-tertiary)' }}>
                      ({compileMeta.logical_model_id})
                    </span>
                  )}
                </div>
                {compileMeta.cross_project && (
                  <span style={{ fontSize: 10.5, fontWeight: 700, padding: '2px 7px', borderRadius: 4, background: 'rgba(245, 158, 11, 0.16)', color: '#f59e0b' }} title={compileMeta.cross_project_note}>
                    CROSSES PROJECTS{compileMeta.cross_model ? ' & MODELS' : ''}
                  </span>
                )}
              </div>
            )}
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 10 }}>
              {parityEngines.map((eng) => {
                const info = compiledQueries?.[eng];
                const isOverridden = Boolean(String(customQueriesByEngine[eng] || '').trim());
                const isQuerying = checking && inFlightEngines?.[eng] === 'querying';
                const resolvedPid = info?.project_id || projectIdsByEngine[eng] || projectId || '';
                const hasProjectOverride = Boolean(projectIdsByEngine[eng]);
                const resBadge = info?.resolution_source === 'logical_model'
                  ? 'Resolved from model'
                  : (hasProjectOverride ? 'Override' : 'Active project');
                const sameCands = info?.same_model_candidates || [];
                const otherCands = info?.other_model_candidates || [];
                const showOther = Boolean(showOtherModelsByEngine[eng]) || Boolean(
                  hasProjectOverride && otherCands.some((c) => c.project_id === projectIdsByEngine[eng])
                );
                return (
                  <div key={eng} style={{ padding: 10, borderRadius: 8, background: 'var(--bg-app)', border: `1px solid ${isQuerying ? 'rgba(99, 102, 241, 0.5)' : 'var(--border-main)'}`, display: 'flex', flexDirection: 'column', gap: 6, minWidth: 0 }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 11 }}>
                      <strong style={{ textTransform: 'uppercase' }}>{eng}</strong>
                      <span style={{
                        fontSize: 10,
                        padding: '1px 6px',
                        borderRadius: 4,
                        background: isQuerying ? 'rgba(99, 102, 241, 0.18)' : (isOverridden ? 'rgba(99, 102, 241, 0.16)' : (info?.configured ? 'rgba(34, 197, 94, 0.14)' : 'rgba(148, 163, 184, 0.14)')),
                        color: isQuerying ? 'var(--accent-blue, #818cf8)' : (isOverridden ? 'var(--accent-blue)' : (info?.configured ? '#22c55e' : 'var(--text-tertiary)')),
                      }}>
                        {isQuerying ? 'Querying…' : (isOverridden ? 'Custom override active' : (compiling ? 'Compiling…' : (info?.configured ? 'Configured' : 'Not configured')))}
                      </span>
                    </div>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 2, fontSize: 10.5, color: 'var(--text-secondary)' }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                        <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>Project: <strong style={{ color: 'var(--text-primary)' }}>{resolvedPid || '–'}</strong></span>
                        <span style={{ fontSize: 9.5, color: hasProjectOverride ? '#f59e0b' : 'var(--text-tertiary)', flexShrink: 0 }}>{resBadge}</span>
                      </div>
                      {info?.view && (
                        <div style={{ fontFamily: 'monospace', fontSize: 10, color: 'var(--text-tertiary)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={info.view}>
                          View: {info.view}
                        </div>
                      )}
                    </div>
                    {info && (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 4, minWidth: 0 }}>
                        {sameCands.length === 0 && !showOther ? (
                          <div style={{ fontSize: 10.5, color: 'var(--text-tertiary)', padding: '4px 6px', borderRadius: 4, border: '1px dashed var(--border-subtle)' }}>
                            No project of this model is deployed to {eng}.
                          </div>
                        ) : (
                          <div style={{ display: 'flex', alignItems: 'center', gap: 4, minWidth: 0 }}>
                            <select
                              style={{ ...INPUT, padding: '3px 6px', fontSize: 10.5, flex: 1, minWidth: 0, maxWidth: '100%' }}
                              aria-label={`${eng} project`}
                              value={projectIdsByEngine[eng] || ''}
                              onChange={(e) => handleEngineProjectChange(eng, e.target.value)}
                            >
                              <option value="">Auto (resolve from logical model)</option>
                              {sameCands.map((c) => (
                                <option key={c.project_id} value={c.project_id}>
                                  {c.project_name && c.project_name !== c.project_id ? `${c.project_name} (${c.project_id})` : c.project_id}
                                </option>
                              ))}
                              {showOther && otherCands.length > 0 && (
                                <optgroup label="Different logical model (cross-model)">
                                  {otherCands.map((c) => (
                                    <option key={c.project_id} value={c.project_id}>
                                      {c.project_name && c.project_name !== c.project_id ? `${c.project_name} (${c.project_id})` : c.project_id}
                                    </option>
                                  ))}
                                </optgroup>
                              )}
                            </select>
                            {hasProjectOverride && (
                              <button
                                type="button"
                                onClick={() => handleEngineProjectChange(eng, '')}
                                style={{ background: 'none', border: 'none', color: 'var(--accent-blue)', cursor: 'pointer', fontSize: 10, padding: '0 2px', flexShrink: 0 }}
                                title="Reset to logical model resolution"
                              >
                                Reset
                              </button>
                            )}
                          </div>
                        )}
                        {otherCands.length > 0 && (
                          <button
                            type="button"
                            onClick={() => setShowOtherModelsByEngine((prev) => ({ ...prev, [eng]: !prev[eng] }))}
                            style={{ alignSelf: 'flex-start', background: 'none', border: 'none', color: 'var(--text-tertiary)', cursor: 'pointer', fontSize: 10, padding: 0, textDecoration: 'underline' }}
                          >
                            {showOther ? 'Hide other models' : `Compare a different model (${otherCands.length})…`}
                          </button>
                        )}
                      </div>
                    )}
                    {!info?.configured && info?.reason && (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                        <div style={{ fontSize: 10.5, color: 'var(--text-tertiary)', lineHeight: 1.35 }}>
                          {info.reason}
                        </div>
                        {info?.available_views?.length > 0 && (
                          <select
                            style={{ ...INPUT, padding: '3px 6px', fontSize: 10.5, width: '100%' }}
                            aria-label={`${eng} view`}
                            value={viewsByEngine[eng] || ''}
                            onChange={(e) => handleEngineViewChange(eng, e.target.value)}
                          >
                            <option value="">Select deployment view…</option>
                            {info.available_views.map((v) => (
                              <option key={v} value={v}>{v}</option>
                            ))}
                          </select>
                        )}
                        {info?.available_projects?.length > 0 && (
                          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                            {info.available_projects.map((candPid) => (
                              <button
                                key={candPid}
                                type="button"
                                onClick={() => handleEngineProjectChange(eng, candPid)}
                                style={{
                                  fontSize: 10,
                                  padding: '2px 7px',
                                  borderRadius: 4,
                                  border: '1px solid var(--border-focus, rgba(99, 102, 241, 0.45))',
                                  background: 'rgba(99, 102, 241, 0.12)',
                                  color: 'var(--accent-blue, #818cf8)',
                                  cursor: 'pointer',
                                  fontWeight: 600,
                                }}
                                title={`Use ${candPid} for ${eng}`}
                              >
                                Use {candPid}
                              </button>
                            ))}
                          </div>
                        )}
                      </div>
                    )}
                    {showCompiledQueries && (
                      <pre style={{ margin: 0, fontSize: 10.5, color: 'var(--text-secondary)', whiteSpace: 'pre-wrap', wordBreak: 'break-word', lineHeight: 1.45, paddingTop: 4, borderTop: '1px solid var(--border-subtle)' }}>
                        {info?.query || info?.reason || (compiling ? 'Compiling…' : 'No compiled query')}
                      </pre>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {(showOverrides || hasAnyCustomQuery) && (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 10 }}>
            {parityEngines.map((eng) => {
              const val = customQueriesByEngine[eng] || '';
              const hasVal = Boolean(val.trim());
              const label = `${eng.charAt(0).toUpperCase()}${eng.slice(1)}`;
              return (
                <label key={eng} style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 11.5, color: 'var(--text-secondary)' }}>
                  <span style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <span>{label} Custom Query Override {hasVal ? '(active)' : '(optional)'}</span>
                    {hasVal && (
                      <button
                        type="button"
                        onClick={() => setCustomQueriesByEngine((prev) => ({ ...prev, [eng]: '' }))}
                        style={{ background: 'none', border: 'none', color: 'var(--accent-blue)', cursor: 'pointer', fontSize: 11, padding: 0 }}
                      >
                        Reset to compiled
                      </button>
                    )}
                  </span>
                  <textarea
                    style={{ ...INPUT, height: 64, fontFamily: 'monospace', resize: 'vertical' }}
                    value={val}
                    onChange={(e) => setCustomQueriesByEngine((prev) => ({ ...prev, [eng]: e.target.value }))}
                    placeholder={`Leave blank to run compiled ${label} query`}
                  />
                </label>
              );
            })}
          </div>
        )}

        {parity && (
          <div ref={parityResultRef} style={{ fontSize: 12, padding: 14, borderRadius: 8, background: 'var(--bg-app)', border: `1px solid ${parity.mode === 'mock' ? 'rgba(245, 158, 11, 0.45)' : 'var(--border-main)'}`, display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                {parity.parity_passed ? <CheckCircle2 size={18} color="var(--color-success)" /> : <AlertTriangle size={18} color="var(--color-warning)" />}
                <strong style={{ fontSize: 15, color: parity.parity_passed ? (parity.partial ? '#f59e0b' : 'var(--color-success)') : 'var(--color-warning)' }}>
                  {parity.verdict_label || (parity.parity_passed ? 'PARITY PASSED' : (parity.verdict === 'NOT_COMPARABLE' ? 'NOT COMPARABLE' : 'PARITY MISMATCH'))}
                </strong>
                {parity.mode === 'mock' && (
                  <span style={{ fontSize: 10, padding: '2px 7px', borderRadius: 4, background: 'rgba(245, 158, 11, 0.18)', color: '#f59e0b', fontWeight: 800, border: '1px solid rgba(245, 158, 11, 0.4)' }}>
                    MOCK / BASELINE — NOT CERTIFIABLE
                  </span>
                )}
                {parity.cross_project && (
                  <span style={{ fontSize: 10, padding: '2px 7px', borderRadius: 4, background: 'rgba(245, 158, 11, 0.16)', color: '#f59e0b', fontWeight: 700, border: '1px solid rgba(245, 158, 11, 0.35)' }} title={parity.cross_project_note}>
                    CROSS-PROJECT COMPARISON{parity.cross_model ? ' (DIFFERENT MODELS)' : ''}
                  </span>
                )}
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', fontSize: 11, color: 'var(--text-secondary)' }}>
                <span>
                  {parity.logical_model_name ? `Model: ${parity.logical_model_name} · ` : ''}
                  Tolerance: {parity.tolerance_pct !== undefined && parity.tolerance_pct !== null ? `${parity.tolerance_pct}%` : '–'}
                  {' · '}Mode: {parity.mode || '–'}
                  {' · '}Compared: {parity.compared_count ?? 0} of {parity.requested_count ?? (parity.results?.length || 0)}
                  {' · '}Not configured: {parity.not_configured_count ?? (parity.results || []).filter((r) => r.status === 'NOT_CONFIGURED').length}
                  {' · '}Diverging pairs: {parity.diverging_count ?? (parity.diverging_pairs?.length || 0)}
                </span>
                <button
                  type="button"
                  style={{ ...BTN, padding: '4px 8px', fontSize: 11 }}
                  onClick={() => exportEvidence(parity)}
                >
                  <Download size={12} /> Export Evidence
                </button>
              </div>
            </div>

            {/* Lead with the three engine numbers side-by-side */}
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
              {(parity.results || []).map((r) => {
                const st = ENGINE_STATUS_STYLE[r.status] || ENGINE_STATUS_STYLE.NOT_CONFIGURED;
                const hasVal = r.value !== null && r.value !== undefined;
                return (
                  <div key={r.platform} style={{ padding: 12, borderRadius: 8, background: 'var(--bg-card)', border: '1px solid var(--border-subtle)', display: 'flex', flexDirection: 'column', gap: 6 }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                      <strong style={{ textTransform: 'capitalize', fontSize: 12.5, color: 'var(--text-primary)' }}>{r.platform}</strong>
                      <span style={{ fontSize: 10, fontWeight: 700, padding: '2px 7px', borderRadius: 4, background: st.bg, color: st.color }}>
                        {st.label}
                      </span>
                    </div>
                    <div style={{ fontSize: 24, fontWeight: 700, fontFamily: 'monospace', letterSpacing: '-0.02em', color: hasVal ? 'var(--text-primary)' : 'var(--text-tertiary)', lineHeight: 1.2 }}>
                      {hasVal ? r.value : '–'}
                    </div>
                    <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 10.5, color: 'var(--text-tertiary)' }}>
                      <span>{r.project_id || engineTargetLabel(r.platform)}</span>
                      <span>{typeof r.execution_ms === 'number' ? `${r.execution_ms.toFixed(1)} ms` : '–'}</span>
                    </div>
                    {r.view && (
                      <div style={{ fontSize: 10, fontFamily: 'monospace', color: 'var(--text-tertiary)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={r.view}>
                        {r.view}
                      </div>
                    )}
                    {r.error && (
                      <div style={{ fontSize: 10.5, color: st.color, whiteSpace: 'pre-wrap', wordBreak: 'break-word', lineHeight: 1.35 }}>
                        {r.error}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>

            {parity.diverging_pairs?.length > 0 && (
              <div style={{ fontSize: 11, color: 'var(--color-warning)', background: 'rgba(239, 68, 68, 0.08)', padding: '6px 10px', borderRadius: 6 }}>
                <strong>Diverging Pairs:</strong> {parity.diverging_pairs.join(' · ')}
              </div>
            )}
            {parity.error && !(parity.results || []).some((r) => r.error) && (
              <div style={{ color: 'var(--color-warning)', fontSize: 11.5, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>{parity.error}</div>
            )}
          </div>
        )}
      </div>

      {preview && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 12 }}>
          {Object.entries(preview.previews || {}).map(([platform, info]) => (
            <div key={platform} style={CARD}>
              <strong style={{ textTransform: 'uppercase', fontSize: 12 }}>{platform} ({info.metric_count} metric{info.metric_count === 1 ? '' : 's'})</strong>
              {info.gaps?.length > 0 && <div style={{ fontSize: 11, color: 'var(--color-warning)' }}>{info.gaps.join(' · ')}</div>}
              <pre style={{ margin: 0, fontSize: 11, maxHeight: 260, overflow: 'auto', background: 'var(--bg-app)', padding: 10, borderRadius: 8 }}>{info.definition}</pre>
            </div>
          ))}
        </div>
      )}
      </>
      )}

      {activeTab === 'history' && (history.length === 0 ? (
        <div style={CARD}>
          <EmptyState
            icon={Clock}
            title="No cross-platform parity runs yet"
            description="Run a cross-platform parity check on the Verify tab to record run history for this project."
          />
        </div>
      ) : (() => {
        const filteredHistory = history.filter((h) => {
          if (hideMockRuns && h.mode === 'mock') return false;
          if (historyMetricFilter.trim()) {
            const q = historyMetricFilter.trim().toLowerCase();
            if (!String(h.metric_name || '').toLowerCase().includes(q)) return false;
          }
          if (historyVerdictFilter !== 'ALL') {
            const vLabel = String(h.verdict_label || h.verdict || '').toUpperCase();
            if (historyVerdictFilter === 'PARTIAL') {
              if (!h.partial && !vLabel.includes('PARTIAL')) return false;
            } else if (historyVerdictFilter === 'PASS') {
              if (h.verdict !== 'PASS' || h.partial || vLabel.includes('PARTIAL')) return false;
            } else if (h.verdict !== historyVerdictFilter) {
              return false;
            }
          }
          return true;
        });
        const pageSize = 10;
        const totalPages = Math.max(1, Math.ceil(filteredHistory.length / pageSize));
        const safePage = Math.min(historyPage, totalPages - 1);
        const pageRows = filteredHistory.slice(safePage * pageSize, (safePage + 1) * pageSize);

        return (
          <div style={CARD}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
              <strong style={{ fontSize: 12.5 }}>
                Recent Parity Runs ({filteredHistory.length}{filteredHistory.length !== history.length ? ` of ${history.length}` : ''})
              </strong>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 11.5 }}>
                <input
                  style={{ ...INPUT, width: 160, padding: '4px 8px', fontSize: 11.5 }}
                  placeholder="Filter metric…"
                  aria-label="Filter history by metric"
                  value={historyMetricFilter}
                  onChange={(e) => { setHistoryMetricFilter(e.target.value); setHistoryPage(0); }}
                />
                <select
                  style={{ ...INPUT, width: 150, padding: '4px 8px', fontSize: 11.5 }}
                  aria-label="Filter history by verdict"
                  value={historyVerdictFilter}
                  onChange={(e) => { setHistoryVerdictFilter(e.target.value); setHistoryPage(0); }}
                >
                  <option value="ALL">All verdicts</option>
                  <option value="PASS">PASS (full)</option>
                  <option value="PARTIAL">PARTIAL PASS</option>
                  <option value="FAIL">FAIL</option>
                  <option value="NOT_COMPARABLE">NOT_COMPARABLE</option>
                </select>
                <label style={{ display: 'flex', alignItems: 'center', gap: 4, cursor: 'pointer', color: 'var(--text-secondary)', fontSize: 11.5 }}>
                  <input
                    type="checkbox"
                    checked={hideMockRuns}
                    onChange={(e) => { setHideMockRuns(e.target.checked); setHistoryPage(0); }}
                  />
                  Hide mock runs
                </label>
                {projectId && history.length > 0 && (
                  <button
                    type="button"
                    disabled={deletingHistory}
                    onClick={deleteAllHistory}
                    style={{
                      ...BTN,
                      padding: '4px 9px',
                      fontSize: 11,
                      color: '#ef4444',
                      borderColor: 'rgba(239, 68, 68, 0.35)',
                      background: 'rgba(239, 68, 68, 0.08)',
                      opacity: deletingHistory ? 0.55 : 1,
                    }}
                    title="Delete all cross-platform parity history for this project permanently"
                  >
                    <Trash2 size={11} /> {deletingHistory ? 'Deleting…' : 'Delete History Permanently'}
                  </button>
                )}
              </div>
            </div>
            <div style={{ overflowX: 'auto' }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 11.5 }}>
                <thead>
                  <tr style={{ textAlign: 'left', color: 'var(--text-tertiary)', borderBottom: '1px solid var(--border-main)' }}>
                    <th style={{ padding: '6px 8px' }}>Metric</th>
                    <th style={{ padding: '6px 8px' }}>Verdict</th>
                    <th style={{ padding: '6px 8px', textAlign: 'right' }}>Snowflake</th>
                    <th style={{ padding: '6px 8px', textAlign: 'right' }}>Databricks</th>
                    <th style={{ padding: '6px 8px', textAlign: 'right' }}>Fabric</th>
                    <th style={{ padding: '6px 8px' }}>Compared</th>
                    <th style={{ padding: '6px 8px' }}>Mode</th>
                    <th style={{ padding: '6px 8px' }}>Tolerance</th>
                    <th style={{ padding: '6px 8px' }}>Time</th>
                    <th style={{ padding: '6px 8px' }}>When</th>
                    <th style={{ padding: '6px 8px' }}>Evidence</th>
                  </tr>
                </thead>
                <tbody>
                  {pageRows.length === 0 ? (
                    <tr>
                      <td colSpan={11} style={{ padding: '12px 8px', textAlign: 'center', color: 'var(--text-tertiary)' }}>
                        No parity runs match the current filters.
                      </td>
                    </tr>
                  ) : pageRows.map((h) => {
                    const byPlat = Object.fromEntries((h.results || []).map((r) => [String(r.platform || '').toLowerCase(), r]));
                    const renderEngineCell = (plat) => {
                      const r = byPlat[plat];
                      if (!r) return <span style={{ color: 'var(--text-tertiary)' }}>–</span>;
                      if (r.value !== null && r.value !== undefined) {
                        return <span style={{ fontFamily: 'monospace', fontWeight: 600, color: 'var(--text-primary)' }}>{r.value}</span>;
                      }
                      if (r.status === 'NO_VALUE') {
                        return (
                          <span style={{ fontSize: 10, fontWeight: 700, padding: '1px 5px', borderRadius: 4, background: 'rgba(245, 158, 11, 0.14)', color: '#f59e0b' }} title={r.error || 'No usable value'}>
                            NO_VALUE
                          </span>
                        );
                      }
                      if (r.status === 'EXECUTION_FAILED') {
                        return (
                          <span style={{ fontSize: 10, fontWeight: 700, padding: '1px 5px', borderRadius: 4, background: 'rgba(239, 68, 68, 0.14)', color: '#ef4444' }} title={r.error || 'Execution failed'}>
                            ERR
                          </span>
                        );
                      }
                      return <span style={{ color: 'var(--text-tertiary)' }} title={r.error || r.status}>–</span>;
                    };
                    return (
                      <tr
                        key={h.run_id}
                        style={{ borderBottom: '1px solid var(--border-subtle)', cursor: 'pointer' }}
                        onClick={() => {
                          setParity({ ...h, parity_passed: h.verdict === 'PASS' });
                          setActiveTab('verify');
                          requestAnimationFrame(() => {
                            parityResultRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
                          });
                        }}
                      >
                        <td style={{ padding: '6px 8px', fontFamily: 'monospace' }}>{h.metric_name || '–'}</td>
                        <td style={{ padding: '6px 8px', fontWeight: 600 }}>
                          {h.verdict_label || h.verdict}
                          {h.cross_project && (
                            <span style={{ marginLeft: 6, fontSize: 9.5, fontWeight: 700, padding: '1px 5px', borderRadius: 4, background: 'rgba(245, 158, 11, 0.16)', color: '#f59e0b' }} title={h.cross_project_note || 'Cross-project comparison'}>
                              CROSS-PROJECT
                            </span>
                          )}
                        </td>
                        <td style={{ padding: '6px 8px', textAlign: 'right' }}>{renderEngineCell('snowflake')}</td>
                        <td style={{ padding: '6px 8px', textAlign: 'right' }}>{renderEngineCell('databricks')}</td>
                        <td style={{ padding: '6px 8px', textAlign: 'right' }}>{renderEngineCell('fabric')}</td>
                        <td style={{ padding: '6px 8px' }}>{h.compared_count}/{h.requested_count}</td>
                        <td style={{ padding: '6px 8px' }}>
                          {h.mode === 'mock' ? (
                            <span style={{ fontSize: 10, fontWeight: 700, padding: '1px 6px', borderRadius: 4, background: 'rgba(245, 158, 11, 0.16)', color: '#f59e0b' }}>
                              MOCK (Not certifiable)
                            </span>
                          ) : (h.mode || 'live')}
                        </td>
                        <td style={{ padding: '6px 8px' }}>{h.tolerance_pct !== null && h.tolerance_pct !== undefined ? `${h.tolerance_pct}%` : '–'}</td>
                        <td style={{ padding: '6px 8px' }}>{typeof h.execution_ms === 'number' ? `${h.execution_ms.toFixed(1)} ms` : '–'}</td>
                        <td style={{ padding: '6px 8px', color: 'var(--text-tertiary)' }}>{h.executed_at ? new Date(h.executed_at).toLocaleString() : '–'}</td>
                        <td style={{ padding: '6px 8px', display: 'flex', gap: 6, alignItems: 'center' }}>
                          <button
                            type="button"
                            style={{ ...BTN, padding: '3px 7px', fontSize: 10.5 }}
                            onClick={(e) => {
                              e.stopPropagation();
                              exportEvidence(h);
                            }}
                          >
                            <Download size={11} /> Export
                          </button>
                          <button
                            type="button"
                            disabled={deletingHistory}
                            title="Delete this run permanently"
                            aria-label="Delete run permanently"
                            style={{
                              ...BTN,
                              padding: '3px 6px',
                              fontSize: 10.5,
                              color: '#ef4444',
                              borderColor: 'rgba(239, 68, 68, 0.35)',
                            }}
                            onClick={(e) => {
                              e.stopPropagation();
                              deleteSingleHistory(h.run_id);
                            }}
                          >
                            <Trash2 size={11} />
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            {totalPages > 1 && (
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 11.5, color: 'var(--text-secondary)', paddingTop: 4 }}>
                <span>Page {safePage + 1} of {totalPages}</span>
                <div style={{ display: 'flex', gap: 6 }}>
                  <button type="button" style={{ ...BTN, padding: '3px 8px', fontSize: 11 }} disabled={safePage === 0} onClick={() => setHistoryPage((p) => Math.max(0, p - 1))}>
                    Previous
                  </button>
                  <button type="button" style={{ ...BTN, padding: '3px 8px', fontSize: 11 }} disabled={safePage >= totalPages - 1} onClick={() => setHistoryPage((p) => Math.min(totalPages - 1, p + 1))}>
                    Next
                  </button>
                </div>
              </div>
            )}
          </div>
        );
      })())}
    </div>
  );
}

const TITLES = {
  drift: ['Drift & Schedule', 'Scheduled parity checks, change detection, and approval workflow'],
  'reverse-sync': ['Reverse Sync', 'Check data-layer semantics and insert upgrade-only additions into BI'],
  'bi-truth': ['BI-Truth Suite', 'Generate and run certified Q&A accuracy tests against AI agents'],
  'cross-platform': ['Cross-Platform', 'Compile and verify one metric definition across Snowflake, Databricks, and Fabric'],
};

export default function GovernanceSuitePage({ mode = 'drift' }) {
  const {
    filteredProjects,
    selectedProjectId: projectId,
    setSelectedProjectId: setProjectId,
    availableWarehouses,
    warehouseCounts,
    selectedWarehouse,
    setSelectedWarehouse,
  } = useProjects();
  const [title, subtitle] = TITLES[mode] || TITLES.drift;
  return (
    <div style={{ height: '100%', overflow: 'auto', padding: '24px 28px', background: 'var(--bg-app)' }}>
      <div style={{ maxWidth: 1200, margin: '0 auto', display: 'flex', flexDirection: 'column', gap: 16 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
          <div>
            <h1 style={{ margin: 0, fontSize: 22, fontWeight: 800, color: 'var(--text-primary)' }}>{title}</h1>
            <div style={{ fontSize: 13, color: 'var(--text-secondary)', marginTop: 2 }}>{subtitle}</div>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <WarehouseFilter
              warehouses={availableWarehouses}
              selectedWarehouse={selectedWarehouse}
              onSelectWarehouse={setSelectedWarehouse}
              counts={warehouseCounts}
              compact
            />
            <select style={INPUT} value={projectId} onChange={(e) => setProjectId(e.target.value)} aria-label="Project scope">
              <option value="">All projects ({filteredProjects.length})</option>
              {filteredProjects.map((p) => {
                const pid = p.id || p.project_id || p.name;
                return (
                  <option key={pid} value={pid}>
                    {p.name && p.name !== pid ? `${p.name} (${pid})` : pid} {p.platform ? `[${p.platform}]` : ''}
                  </option>
                );
              })}
            </select>
          </div>
        </div>
        {selectedWarehouse && filteredProjects.length === 0 ? (
          <EmptyState
            icon={Database}
            title={`No projects for ${selectedWarehouse}`}
            description="There are no projects associated with this warehouse platform."
            actionLabel="Clear warehouse filter"
            onAction={() => setSelectedWarehouse('')}
          />
        ) : (
          <>
            {mode === 'drift' && <DriftView projectId={projectId} />}
            {mode === 'reverse-sync' && <ReverseSyncView projectId={projectId} />}
            {mode === 'bi-truth' && <BiTruthView projectId={projectId} />}
            {mode === 'cross-platform' && <CrossPlatformView projectId={projectId} projects={filteredProjects} />}
          </>
        )}
      </div>
    </div>
  );
}

