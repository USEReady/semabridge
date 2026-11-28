import React, { useState, useEffect, useMemo, useCallback } from 'react';
import {
  Play, RefreshCw, ChevronDown, ChevronRight, Sliders, CheckCircle2,
  XCircle, AlertCircle, Eye, Layers, Database, Search, ArrowRight,
  Shield, Check, Clock
} from 'lucide-react';
import PageHeader from '../components/common/PageHeader';
import { useProjects } from '../hooks/useProjects';
import { useDeployedViews } from '../hooks/useDeployedViews';
import { useMetricComparison } from '../hooks/useMetricComparison';
import MetricComparisonResults from '../components/bitruth/comparison/MetricComparisonResults';
import OntologyDomainManager from '../components/OntologyDomainManager';
import { authFetch } from '../utils/api';

const SELECT_STYLE = {
  padding: '6px 10px',
  borderRadius: 6,
  background: 'var(--bg-surface)',
  border: '1px solid var(--border-main)',
  color: 'var(--text-primary)',
  fontSize: 12,
  outline: 'none',
  width: '100%',
};

const INPUT_STYLE = {
  ...SELECT_STYLE,
};

const LABEL_STYLE = {
  display: 'block',
  fontSize: 11,
  fontWeight: 700,
  textTransform: 'uppercase',
  letterSpacing: '0.04em',
  color: 'var(--text-tertiary)',
  marginBottom: 4,
};

// Helper to determine warehouse type for a project / model
function getProjectWarehouse(p) {
  const t = String(p?.target_type || p?.platform || '').toUpperCase();
  if (t.includes('DATABRICKS')) return 'DATABRICKS';
  if (t.includes('SNOWFLAKE')) return 'SNOWFLAKE';
  return 'OTHER';
}

function extractViewName(v) {
  if (!v) return '';
  if (typeof v === 'string') {
    const trimmed = v.trim();
    return (trimmed === '[object Object]' || trimmed === 'undefined' || trimmed === 'null') ? '' : trimmed;
  }
  if (typeof v === 'object' && v !== null) {
    const candidate = v.semantic_view || v.view || v.view_name || v.name || v.target_view || v.target_table_or_view;
    if (typeof candidate === 'string') {
      const trimmed = candidate.trim();
      return (trimmed === '[object Object]' || trimmed === 'undefined' || trimmed === 'null') ? '' : trimmed;
    }
    if (typeof candidate === 'object' && candidate !== null) {
      return extractViewName(candidate);
    }
    if (v.database && v.schema && (v.view || v.table)) {
      return `${v.database}.${v.schema}.${v.view || v.table}`;
    }
  }
  return '';
}

function extractMetricName(m) {
  if (!m) return '';
  if (typeof m === 'string') {
    const trimmed = m.trim();
    return trimmed === '[object Object]' ? '' : trimmed;
  }
  if (typeof m === 'object' && m !== null) {
    const candidate = m.name || m.logical_name || m.metric_name || m.measure_name || m.id;
    if (typeof candidate === 'string') {
      const trimmed = candidate.trim();
      return trimmed === '[object Object]' ? '' : trimmed;
    }
    if (typeof candidate === 'object' && candidate !== null) {
      return extractMetricName(candidate);
    }
  }
  return '';
}

export default function MetricComparatorPage() {
  const {
    projects = [],
    selectedProjectId,
    setSelectedProjectId,
    loading: projectsLoading,
  } = useProjects();

  // ─── Warehouse-wise Model Filtering State ─────────────────────────────
  const [warehouseFilter, setWarehouseFilter] = useState('ALL'); // 'ALL' | 'SNOWFLAKE' | 'DATABRICKS'
  const [historyWarehouseFilter, setHistoryWarehouseFilter] = useState('ALL');
  const [deployedOnly, setDeployedOnly] = useState(true);
  const [deployedMap, setDeployedMap] = useState({});
  const [readiness, setReadiness] = useState(null);
  const [readinessLoading, setReadinessLoading] = useState(false);

  // Fetch deployed status of all models
  useEffect(() => {
    let mounted = true;
    authFetch('/api/bi-truth/metric-comparison/models?deployed_only=false')
      .then((res) => (res.ok ? res.json() : []))
      .then((data) => {
        if (mounted && Array.isArray(data)) {
          const map = {};
          data.forEach((m) => {
            const k1 = String(m.id || '').trim();
            const k2 = String(m.project_id || '').trim();
            if (k1) map[k1] = m;
            if (k2) map[k2] = m;
          });
          setDeployedMap(map);
        }
      })
      .catch(() => {});
    return () => {
      mounted = false;
    };
  }, []);

  // Compute counts per warehouse
  const warehouseCounts = useMemo(() => {
    let sf = 0;
    let db = 0;
    projects.forEach((p) => {
      const w = getProjectWarehouse(p);
      if (w === 'SNOWFLAKE') sf++;
      else if (w === 'DATABRICKS') db++;
    });
    return { ALL: projects.length, SNOWFLAKE: sf, DATABRICKS: db };
  }, [projects]);

  // Filter projects/models based on active warehouse filter & deployedOnly toggle
  const filteredProjects = useMemo(() => {
    let list = projects;
    if (warehouseFilter !== 'ALL') {
      list = list.filter((p) => getProjectWarehouse(p) === warehouseFilter);
    }
    if (deployedOnly && Object.keys(deployedMap).length > 0) {
      const deployed = list.filter((p) => {
        const pid = String(p.id || p.project_id || p.name || '').trim();
        const d = deployedMap[pid];
        return d ? Boolean(d.target_deployed || d.fully_deployed) : true;
      });
      if (deployed.length > 0) return deployed;
    }
    return list;
  }, [projects, warehouseFilter, deployedOnly, deployedMap]);

  const activeProjectId = selectedProjectId || (filteredProjects[0]?.id || filteredProjects[0]?.project_id || projects[0]?.id || projects[0]?.project_id || '');

  // Handle warehouse filter change and auto-align selected project and target platform
  const handleWarehouseFilterChange = (w) => {
    setWarehouseFilter(w);
    if (w === 'ALL') return;

    const currentProj = projects.find((p) => (p.id || p.project_id) === activeProjectId);
    const currentW = getProjectWarehouse(currentProj);

    if (currentW !== w) {
      const firstMatching = projects.find((p) => getProjectWarehouse(p) === w);
      if (firstMatching) {
        setSelectedProjectId?.(firstMatching.id || firstMatching.project_id || firstMatching.name);
      }
    }
    setTargetPlatform(w);
  };

  // ─── Project Views & Metrics ─────────────────────────────────────────
  const { views = [], selectedView = '', loading: viewsLoading } = useDeployedViews(activeProjectId);
  const [projectMetrics, setProjectMetrics] = useState([]);
  const [metricsLoading, setMetricsLoading] = useState(false);
  const [metricSearch, setMetricSearch] = useState('');

  const fetchProjectMetrics = useCallback(async (projId) => {
    if (!projId) return;
    setMetricsLoading(true);
    setReadinessLoading(true);
    try {
      let res = await authFetch(`/api/bi-truth/metric-comparison/metrics?project_id=${encodeURIComponent(projId)}`);
      if (!res.ok) {
        res = await authFetch(`/api/reconciliation/project-metrics?project_id=${encodeURIComponent(projId)}`);
      }
      if (res.ok) {
        const data = await res.json();
        setProjectMetrics(data.metrics || []);
        if (data.readiness) {
          setReadiness(data.readiness);
        }
        if (data.target_view) {
          const autoV = extractViewName(data.target_view);
          if (autoV) {
            setTargetView((prev) => (!prev || prev === '[object Object]' ? autoV : prev));
          }
        }
      }
    } catch (e) {
      console.warn('Could not load project metrics', e);
    } finally {
      setMetricsLoading(false);
      setReadinessLoading(false);
    }
  }, []);

  useEffect(() => {
    if (activeProjectId) {
      setTargetView('');
      setSelectedMetric('');
      fetchProjectMetrics(activeProjectId);
    }
  }, [activeProjectId, fetchProjectMetrics]);

  // ─── Comparison Hook ─────────────────────────────────────────────────
  const {
    history,
    loading: historyLoading,
    running,
    currentResult,
    setCurrentResult,
    error,
    config,
    runComparison,
  } = useMetricComparison(activeProjectId);

  // ─── Configuration Form State ────────────────────────────────────────
  const [selectedMetric, setSelectedMetric] = useState('');
  const [sourcePlatform, setSourcePlatform] = useState('fabric'); // 'fabric' | 'power_bi'
  const [targetPlatform, setTargetPlatform] = useState('SNOWFLAKE'); // 'SNOWFLAKE' | 'DATABRICKS'
  const [targetView, setTargetView] = useState('');
  const [tolerancePct, setTolerancePct] = useState('0.01');
  const [nullPolicy, setNullPolicy] = useState('STRICT_NULL'); // 'STRICT_NULL' | 'NULL_EQUALS_ZERO'
  const [activeTab, setActiveTab] = useState('results'); // 'results' | 'history'
  const [comparatorMode, setComparatorMode] = useState('realtime'); // 'realtime' | 'golden_parity'

  // Advanced settings (collapsible)
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [mockMode, setMockMode] = useState(false);
  const [timeoutSeconds, setTimeoutSeconds] = useState(60);

  // Auto-select first metric when loaded
  useEffect(() => {
    if (projectMetrics.length > 0 && !selectedMetric) {
      const first = projectMetrics[0];
      const mName = extractMetricName(first);
      if (mName) setSelectedMetric(mName);
    }
  }, [projectMetrics, selectedMetric]);

  // Auto-detect target platform from active project metadata
  useEffect(() => {
    const curProj = projects.find((p) => (p.id || p.project_id) === activeProjectId);
    if (curProj?.target_type) {
      const tt = String(curProj.target_type).toUpperCase();
      if (tt.includes('DATABRICKS')) {
        setTargetPlatform('DATABRICKS');
      } else if (tt.includes('SNOWFLAKE')) {
        setTargetPlatform('SNOWFLAKE');
      }
    }
  }, [activeProjectId, projects]);

  // Sync project comparison configuration defaults (tolerance, null policy)
  useEffect(() => {
    if (config?.tolerance_pct !== undefined) {
      setTolerancePct(String(config.tolerance_pct));
    }
    if (config?.null_policy) {
      setNullPolicy(config.null_policy);
    }
  }, [config]);

  // Auto-select view when loaded (prioritizing selectedView, metric's target view, or first deployed view)
  useEffect(() => {
    if (selectedView && (!targetView || targetView === '[object Object]')) {
      const clean = extractViewName(selectedView);
      if (clean) setTargetView(clean);
    } else if (views.length > 0 && (!targetView || targetView === '[object Object]')) {
      const firstView = extractViewName(views[0]);
      if (firstView) setTargetView(firstView);
    }
  }, [selectedView, views, targetView]);

  // Auto-sync targetView from metric metadata if targetView is empty
  useEffect(() => {
    if (!selectedMetric || !projectMetrics || projectMetrics.length === 0) return;
    const mObj = projectMetrics.find(
      (m) => (m.name || m.logical_name) === selectedMetric
    );
    if (mObj) {
      const autoV = extractViewName(mObj.target_table_or_view || mObj.semantic_view);
      if (autoV && (!targetView || targetView === '[object Object]')) {
        setTargetView(autoV);
      }
    }
  }, [selectedMetric, projectMetrics, targetView]);

  // Filtered metrics list for selection
  const filteredMetrics = useMemo(() => {
    if (!metricSearch.trim()) return projectMetrics;
    const q = metricSearch.toLowerCase();
    return projectMetrics.filter((m) => {
      const name = String(m.name || m.logical_name || '').toLowerCase();
      const concept = String(m.concept || '').toLowerCase();
      return name.includes(q) || concept.includes(q);
    });
  }, [projectMetrics, metricSearch]);

  const handleRun = async (e) => {
    e?.preventDefault();
    if (!selectedMetric) return;

    try {
      setActiveTab('results');
      await runComparison({
        metric_name: selectedMetric,
        source_platform: sourcePlatform,
        target_platform: targetPlatform,
        target_view: extractViewName(targetView) || undefined,
        tolerance_pct: parseFloat(tolerancePct) || 0.01,
        null_policy: nullPolicy,
        mock_mode: mockMode,
        timeout_seconds: timeoutSeconds || 60,
      });
    } catch {
      // Handled in useMetricComparison
    }
  };

  const handleSelectHistoryRun = (run) => {
    // Formats a historical run record so it renders in the detailed results view
    const formatted = {
      run_id: run.id,
      metric_name: run.metric_name,
      verdict: run.verdict,
      passed: run.verdict === 'PASS',
      variance_pct: run.variance_pct,
      absolute_difference: run.absolute_difference,
      tolerance_pct: run.tolerance_pct,
      null_policy: run.null_policy || 'STRICT_NULL',
      reason: run.reason,
      mock_mode: run.mock_mode,
      execution_ms: run.execution_ms,
      source: {
        platform: run.source_platform,
        raw_value: run.source_value,
        normalized_value: run.source_value !== null ? run.source_value : null,
        query: run.source_query,
        execution_ms: run.execution_ms ? Math.floor(run.execution_ms / 2) : 0,
        success: run.source_value !== null,
      },
      target: {
        platform: run.target_platform,
        raw_value: run.target_value,
        normalized_value: run.target_value !== null ? run.target_value : null,
        query: run.target_query,
        execution_ms: run.execution_ms ? Math.ceil(run.execution_ms / 2) : 0,
        success: run.target_value !== null,
      },
    };
    if (setCurrentResult) {
      setCurrentResult(formatted);
    }
    setActiveTab('results');
  };

  return (
    <div style={{
      display: 'flex',
      flexDirection: 'column',
      height: '100%',
      minHeight: 0,
      padding: '20px 24px',
      overflowY: 'auto',
      background: 'var(--bg-app)',
    }}>
      {/* ── 1. STANDARDIZED PAGE HEADER ───────────────────────────────── */}
      <PageHeader
        title="Metric Comparator"
        description="Real-time source-to-target semantic metric reconciliation and parity verification."
        action={
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
            {/* Warehouse Filter Control */}
            <div style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 2,
              background: 'var(--bg-surface)',
              padding: '3px 4px',
              borderRadius: 6,
              border: '1px solid var(--border-main)',
            }}>
              <span style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-tertiary)', padding: '0 6px', textTransform: 'uppercase' }}>
                Warehouse:
              </span>
              {[
                { id: 'ALL', label: 'All', count: warehouseCounts.ALL, color: 'var(--accent-blue)' },
                { id: 'SNOWFLAKE', label: 'Snowflake', count: warehouseCounts.SNOWFLAKE, color: '#29B5E8' },
                { id: 'DATABRICKS', label: 'Databricks', count: warehouseCounts.DATABRICKS, color: '#FF3621' },
              ].map((tab) => {
                const isActive = warehouseFilter === tab.id;
                return (
                  <button
                    key={tab.id}
                    type="button"
                    onClick={() => handleWarehouseFilterChange(tab.id)}
                    style={{
                      padding: '4px 9px',
                      fontSize: 11.5,
                      fontWeight: isActive ? 700 : 500,
                      borderRadius: 4,
                      border: 'none',
                      background: isActive ? tab.color : 'transparent',
                      color: isActive ? '#fff' : 'var(--text-secondary)',
                      cursor: 'pointer',
                      display: 'inline-flex',
                      alignItems: 'center',
                      gap: 5,
                      transition: 'all 0.15s ease',
                    }}
                  >
                    {tab.id !== 'ALL' && (
                      <span style={{
                        width: 6,
                        height: 6,
                        borderRadius: '50%',
                        background: isActive ? '#fff' : tab.color,
                      }} />
                    )}
                    {tab.label}
                    <span style={{
                      fontSize: 10,
                      opacity: isActive ? 0.95 : 0.65,
                      background: isActive ? 'rgba(0,0,0,0.25)' : 'var(--bg-surface-raised)',
                      padding: '1px 5px',
                      borderRadius: 10,
                    }}>
                      {tab.count}
                    </span>
                  </button>
                );
              })}
            </div>

            {/* Deployed Only Filter Toggle */}
            <button
              type="button"
              onClick={() => setDeployedOnly(!deployedOnly)}
              style={{
                padding: '4px 10px',
                fontSize: 11.5,
                fontWeight: 600,
                borderRadius: 6,
                border: `1px solid ${deployedOnly ? 'var(--accent-blue)' : 'var(--border-main)'}`,
                background: deployedOnly ? 'rgba(99, 102, 241, 0.15)' : 'var(--bg-surface)',
                color: deployedOnly ? 'var(--accent-blue)' : 'var(--text-secondary)',
                cursor: 'pointer',
                display: 'inline-flex',
                alignItems: 'center',
                gap: 5,
                transition: 'all 0.15s ease',
              }}
              title="Filter models to only those deployed to Snowflake or Databricks"
            >
              <Shield size={12} />
              Deployed Only
              {deployedOnly && <Check size={11} />}
            </button>

            {/* Model / Project Selector Filtered by Warehouse */}
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <span style={{ fontSize: 12, color: 'var(--text-tertiary)', fontWeight: 600 }}>Model:</span>
              <select
                value={activeProjectId}
                onChange={(e) => setSelectedProjectId?.(e.target.value)}
                style={{
                  ...SELECT_STYLE,
                  width: 'auto',
                  minWidth: 240,
                  fontSize: 12,
                  fontWeight: 600,
                }}
              >
                {filteredProjects.map((p) => {
                  const pid = p.id || p.project_id || p.name;
                  const wh = getProjectWarehouse(p);
                  const tag = wh === 'SNOWFLAKE' ? '❄️ Snowflake' : wh === 'DATABRICKS' ? '🧱 Databricks' : wh;
                  const dep = deployedMap[pid];
                  const statusIcon = dep?.fully_deployed ? '⚡' : dep?.target_deployed ? '✅' : '📦';
                  return (
                    <option key={pid} value={pid}>
                      {statusIcon} {p.name || pid} ({tag})
                    </option>
                  );
                })}
              </select>
            </div>
          </div>
        }
      />

      {/* ── MODE TABS: REAL-TIME CROSS-PLATFORM VS GOLDEN PARITY RECONCILIATION ── */}
      <div style={{
        display: 'flex',
        gap: 6,
        marginBottom: 16,
        borderBottom: '1px solid var(--border-main)',
      }}>
        <button
          type="button"
          onClick={() => setComparatorMode('realtime')}
          style={{
            padding: '8px 16px',
            background: 'transparent',
            border: 'none',
            borderBottom: `2px solid ${comparatorMode === 'realtime' ? 'var(--accent-blue)' : 'transparent'}`,
            color: comparatorMode === 'realtime' ? 'var(--text-primary)' : 'var(--text-secondary)',
            fontWeight: comparatorMode === 'realtime' ? 700 : 500,
            fontSize: 12.5,
            cursor: 'pointer',
            display: 'flex',
            alignItems: 'center',
            gap: 6,
          }}
        >
          <Play size={13} style={{ color: comparatorMode === 'realtime' ? 'var(--accent-blue)' : 'var(--text-tertiary)' }} />
          Real-Time Cross-Platform Execution (DAX vs SQL)
        </button>

        <button
          type="button"
          onClick={() => setComparatorMode('golden_parity')}
          style={{
            padding: '8px 16px',
            background: 'transparent',
            border: 'none',
            borderBottom: `2px solid ${comparatorMode === 'golden_parity' ? 'var(--accent-blue)' : 'transparent'}`,
            color: comparatorMode === 'golden_parity' ? 'var(--text-primary)' : 'var(--text-secondary)',
            fontWeight: comparatorMode === 'golden_parity' ? 700 : 500,
            fontSize: 12.5,
            cursor: 'pointer',
            display: 'flex',
            alignItems: 'center',
            gap: 6,
          }}
        >
          <Layers size={13} style={{ color: comparatorMode === 'golden_parity' ? 'var(--accent-blue)' : 'var(--text-tertiary)' }} />
          Slice-by-Slice Golden Parity &amp; Evidence Pack
        </button>
      </div>

      {comparatorMode === 'golden_parity' ? (
        <div style={{ flex: 1, minHeight: 0 }}>
          <OntologyDomainManager projectId={activeProjectId} mode="comparator" />
        </div>
      ) : (
        /* ── 2. WORKBENCH CONTAINER (2-COLUMN ENTERPRISE LAYOUT) ────────── */
        <div style={{
          display: 'grid',
          gridTemplateColumns: 'minmax(340px, 390px) 1fr',
          gap: 18,
          alignItems: 'start',
        }}>
        {/* ── LEFT: COMPARISON CONFIGURATION PANEL ─────────────────────── */}
        <div style={{
          background: 'var(--bg-surface)',
          borderRadius: 8,
          border: '1px solid var(--border-main)',
          padding: 18,
          display: 'flex',
          flexDirection: 'column',
          gap: 16,
        }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', borderBottom: '1px solid var(--border-main)', paddingBottom: 10 }}>
            <span style={{ fontSize: 13, fontWeight: 700, color: 'var(--text-primary)' }}>
              Comparison Configuration
            </span>
            <span style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>
              Auto-resolving connection
            </span>
          </div>

          {/* Deployment & Execution Verification Card */}
          <div style={{
            padding: '10px 12px',
            borderRadius: 6,
            background: 'var(--bg-surface-raised)',
            border: '1px solid var(--border-main)',
            display: 'flex',
            flexDirection: 'column',
            gap: 8,
          }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
              <span style={{ fontSize: 10.5, fontWeight: 700, color: 'var(--text-tertiary)', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                Deployment Verification
              </span>
              <span style={{
                fontSize: 10,
                fontWeight: 700,
                padding: '2px 6px',
                borderRadius: 4,
                background: readiness?.can_run_live ? 'rgba(34, 197, 94, 0.15)' : 'rgba(234, 179, 8, 0.15)',
                color: readiness?.can_run_live ? '#22c55e' : '#eab308',
              }}>
                {readiness?.can_run_live ? '⚡ LIVE READY' : '🔒 DEPLOYMENT GATE'}
              </span>
            </div>

            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, fontSize: 11 }}>
              {/* Source Side */}
              <div style={{
                padding: 8,
                borderRadius: 4,
                background: 'var(--bg-surface)',
                border: `1px solid ${readiness?.source?.is_deployed ? 'rgba(34, 197, 94, 0.4)' : 'var(--border-main)'}`,
              }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 4 }}>
                  <span style={{ fontWeight: 600, color: 'var(--text-secondary)' }}>Source Model</span>
                  <span style={{
                    fontSize: 9,
                    fontWeight: 700,
                    padding: '1px 4px',
                    borderRadius: 3,
                    background: readiness?.source?.is_deployed ? 'rgba(34, 197, 94, 0.15)' : 'var(--bg-surface-raised)',
                    color: readiness?.source?.is_deployed ? '#22c55e' : '#94a3b8',
                  }}>
                    {readiness?.source?.is_deployed ? 'DEPLOYED' : 'EXTRACTED'}
                  </span>
                </div>
                <div style={{ color: 'var(--text-primary)', fontWeight: 600, fontSize: 11, textOverflow: 'ellipsis', overflow: 'hidden', whiteSpace: 'nowrap' }} title={readiness?.source?.model_name || 'Extracted PBIX'}>
                  {readiness?.source?.model_name || 'Extracted PBIX'}
                </div>
                <div style={{ fontSize: 9.5, color: 'var(--text-tertiary)', marginTop: 2, textOverflow: 'ellipsis', overflow: 'hidden', whiteSpace: 'nowrap' }}>
                  {readiness?.source?.is_deployed
                    ? `Workspace: ${String(readiness.source.workspace_id).slice(0, 8)}…`
                    : 'PBIX Extracted Metadata'}
                </div>
              </div>

              {/* Target Side */}
              <div style={{
                padding: 8,
                borderRadius: 4,
                background: 'var(--bg-surface)',
                border: `1px solid ${readiness?.target?.is_deployed ? 'rgba(34, 197, 94, 0.4)' : 'var(--border-main)'}`,
              }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 4 }}>
                  <span style={{ fontWeight: 600, color: 'var(--text-secondary)' }}>Target View</span>
                  <span style={{
                    fontSize: 9,
                    fontWeight: 700,
                    padding: '1px 4px',
                    borderRadius: 3,
                    background: readiness?.target?.is_deployed ? 'rgba(34, 197, 94, 0.15)' : 'rgba(239, 68, 68, 0.15)',
                    color: readiness?.target?.is_deployed ? '#22c55e' : '#ef4444',
                  }}>
                    {readiness?.target?.is_deployed ? 'DEPLOYED' : 'NOT DEPLOYED'}
                  </span>
                </div>
                <div style={{ color: 'var(--text-primary)', fontWeight: 600, fontSize: 11, textOverflow: 'ellipsis', overflow: 'hidden', whiteSpace: 'nowrap' }} title={targetView || readiness?.target?.semantic_view || 'None'}>
                  {extractViewName(targetView) || readiness?.target?.semantic_view || 'Not Deployed'}
                </div>
                <div style={{ fontSize: 9.5, color: 'var(--text-tertiary)', marginTop: 2, textOverflow: 'ellipsis', overflow: 'hidden', whiteSpace: 'nowrap' }}>
                  {targetPlatform} {readiness?.target?.database ? `(${readiness.target.database})` : ''}
                </div>
              </div>
            </div>
          </div>

          <form onSubmit={handleRun} style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            {/* A. Metric / Measure Selection */}
            <div>
              <label style={LABEL_STYLE}>
                Metric / Measure
              </label>
              {projectMetrics.length > 0 ? (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <select
                    value={selectedMetric}
                    onChange={(e) => setSelectedMetric(e.target.value)}
                    style={{ ...SELECT_STYLE, fontFamily: 'monospace' }}
                  >
                    <option value="">-- Choose Measure ({projectMetrics.length} available) --</option>
                    {filteredMetrics.map((m, idx) => {
                      const mName = extractMetricName(m);
                      if (!mName) return null;
                      const desc = m.concept ? ` [${m.concept}]` : '';
                      return (
                        <option key={idx} value={mName}>
                          {mName}{desc}
                        </option>
                      );
                    })}
                  </select>
                  {projectMetrics.length > 8 && (
                    <div style={{ position: 'relative' }}>
                      <input
                        type="text"
                        placeholder="Filter measures by name or concept…"
                        value={metricSearch}
                        onChange={(e) => setMetricSearch(e.target.value)}
                        style={{ ...INPUT_STYLE, fontSize: 11, padding: '4px 8px' }}
                      />
                    </div>
                  )}
                </div>
              ) : (
                <input
                  type="text"
                  placeholder="e.g. Total Sales, CLE"
                  value={selectedMetric}
                  onChange={(e) => setSelectedMetric(e.target.value)}
                  style={{ ...INPUT_STYLE, fontFamily: 'monospace' }}
                />
              )}
            </div>

            {/* B & C. Source Platform & Target Platform (Side-by-Side Segmented) */}
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
              {/* Source Platform */}
              <div>
                <label style={LABEL_STYLE}>Source Platform</label>
                <div style={{ display: 'flex', borderRadius: 6, overflow: 'hidden', border: '1px solid var(--border-main)' }}>
                  <button
                    type="button"
                    onClick={() => setSourcePlatform('fabric')}
                    style={{
                      flex: 1,
                      padding: '6px 4px',
                      fontSize: 11.5,
                      fontWeight: 600,
                      background: sourcePlatform === 'fabric' ? 'var(--accent-blue)' : 'var(--bg-surface-raised)',
                      color: sourcePlatform === 'fabric' ? '#fff' : 'var(--text-secondary)',
                      border: 'none',
                      cursor: 'pointer',
                      textAlign: 'center',
                    }}
                  >
                    Fabric
                  </button>
                  <button
                    type="button"
                    onClick={() => setSourcePlatform('power_bi')}
                    style={{
                      flex: 1,
                      padding: '6px 4px',
                      fontSize: 11.5,
                      fontWeight: 600,
                      background: sourcePlatform === 'power_bi' ? 'var(--accent-blue)' : 'var(--bg-surface-raised)',
                      color: sourcePlatform === 'power_bi' ? '#fff' : 'var(--text-secondary)',
                      border: 'none',
                      cursor: 'pointer',
                      textAlign: 'center',
                    }}
                  >
                    Power BI
                  </button>
                </div>
                <div style={{ fontSize: 10, color: 'var(--text-tertiary)', marginTop: 4 }}>
                  {sourcePlatform === 'fabric' ? 'Fabric REST / XMLA' : 'Desktop port / Service REST'}
                </div>
              </div>

              {/* Target Platform */}
              <div>
                <label style={LABEL_STYLE}>Target Warehouse</label>
                <div style={{ display: 'flex', borderRadius: 6, overflow: 'hidden', border: '1px solid var(--border-main)' }}>
                  <button
                    type="button"
                    onClick={() => setTargetPlatform('SNOWFLAKE')}
                    style={{
                      flex: 1,
                      padding: '6px 4px',
                      fontSize: 11.5,
                      fontWeight: 600,
                      background: targetPlatform === 'SNOWFLAKE' ? 'var(--accent-blue)' : 'var(--bg-surface-raised)',
                      color: targetPlatform === 'SNOWFLAKE' ? '#fff' : 'var(--text-secondary)',
                      border: 'none',
                      cursor: 'pointer',
                      textAlign: 'center',
                    }}
                  >
                    Snowflake
                  </button>
                  <button
                    type="button"
                    onClick={() => setTargetPlatform('DATABRICKS')}
                    style={{
                      flex: 1,
                      padding: '6px 4px',
                      fontSize: 11.5,
                      fontWeight: 600,
                      background: targetPlatform === 'DATABRICKS' ? 'var(--accent-blue)' : 'var(--bg-surface-raised)',
                      color: targetPlatform === 'DATABRICKS' ? '#fff' : 'var(--text-secondary)',
                      border: 'none',
                      cursor: 'pointer',
                      textAlign: 'center',
                    }}
                  >
                    Databricks
                  </button>
                </div>
                <div style={{ fontSize: 10, color: 'var(--text-tertiary)', marginTop: 4 }}>
                  {targetPlatform === 'SNOWFLAKE' ? 'Semantic View query' : 'Metric View query'}
                </div>
              </div>
            </div>

            {/* D. Target Semantic View / Metric View */}
            <div>
              <label style={LABEL_STYLE}>Target View / Metric View</label>
              {views.length > 0 ? (
                <select
                  value={extractViewName(targetView)}
                  onChange={(e) => setTargetView(extractViewName(e.target.value))}
                  style={{ ...SELECT_STYLE, fontFamily: 'monospace' }}
                >
                  <option value="">-- Choose Target View ({views.length} found) --</option>
                  {views.map((v, idx) => {
                    const vName = extractViewName(v);
                    if (!vName) return null;
                    return (
                      <option key={idx} value={vName}>
                        {vName}
                      </option>
                    );
                  })}
                </select>
              ) : (
                <input
                  type="text"
                  placeholder="e.g. DB.SCHEMA.VIEW or catalog.schema.metric_view"
                  value={extractViewName(targetView)}
                  onChange={(e) => setTargetView(extractViewName(e.target.value))}
                  style={{ ...INPUT_STYLE, fontFamily: 'monospace' }}
                />
              )}
            </div>

            {/* E. Tolerance Configuration */}
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <label style={LABEL_STYLE}>Acceptable Tolerance (%)</label>
              </div>
              <div style={{ display: 'flex', gap: 6, marginBottom: 6 }}>
                {[
                  { label: '0.00% Exact', val: '0.00' },
                  { label: '0.01% Standard', val: '0.01' },
                  { label: '0.10% Relaxed', val: '0.10' },
                ].map((item) => (
                  <button
                    key={item.val}
                    type="button"
                    onClick={() => setTolerancePct(item.val)}
                    style={{
                      flex: 1,
                      padding: '4px 6px',
                      borderRadius: 4,
                      fontSize: 11,
                      fontWeight: 600,
                      border: tolerancePct === item.val ? '1px solid var(--accent-blue)' : '1px solid var(--border-main)',
                      background: tolerancePct === item.val ? 'rgba(99, 102, 241, 0.15)' : 'var(--bg-surface-raised)',
                      color: tolerancePct === item.val ? 'var(--accent-blue)' : 'var(--text-secondary)',
                      cursor: 'pointer',
                    }}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
              <input
                type="number"
                step="0.001"
                min="0"
                value={tolerancePct}
                onChange={(e) => setTolerancePct(e.target.value)}
                placeholder="Custom tolerance % (e.g. 0.01)"
                style={INPUT_STYLE}
              />
            </div>

            {/* F. NULL Handling Policy */}
            <div>
              <label style={LABEL_STYLE}>NULL Handling Policy</label>
              <div style={{ display: 'flex', borderRadius: 6, overflow: 'hidden', border: '1px solid var(--border-main)' }}>
                <button
                  type="button"
                  onClick={() => setNullPolicy('STRICT_NULL')}
                  style={{
                    flex: 1,
                    padding: '6px 8px',
                    fontSize: 11.5,
                    fontWeight: 600,
                    background: nullPolicy === 'STRICT_NULL' ? 'var(--accent-blue)' : 'var(--bg-surface-raised)',
                    color: nullPolicy === 'STRICT_NULL' ? '#fff' : 'var(--text-secondary)',
                    border: 'none',
                    cursor: 'pointer',
                    textAlign: 'center',
                  }}
                >
                  STRICT_NULL
                </button>
                <button
                  type="button"
                  onClick={() => setNullPolicy('NULL_EQUALS_ZERO')}
                  style={{
                    flex: 1,
                    padding: '6px 8px',
                    fontSize: 11.5,
                    fontWeight: 600,
                    background: nullPolicy === 'NULL_EQUALS_ZERO' ? 'var(--accent-blue)' : 'var(--bg-surface-raised)',
                    color: nullPolicy === 'NULL_EQUALS_ZERO' ? '#fff' : 'var(--text-secondary)',
                    border: 'none',
                    cursor: 'pointer',
                    textAlign: 'center',
                  }}
                >
                  NULL = 0
                </button>
              </div>
              <div style={{ fontSize: 10.5, color: 'var(--text-tertiary)', marginTop: 4 }}>
                {nullPolicy === 'STRICT_NULL'
                  ? 'Strict matching: NULL is preserved; failure if one side is numeric and the other NULL.'
                  : 'Coalesce matching: NULLs are converted to 0 via COALESCE(val, 0).'}
              </div>
            </div>

            {/* Collapsible: Advanced Settings */}
            <div style={{ borderTop: '1px solid var(--border-main)', paddingTop: 10 }}>
              <button
                type="button"
                onClick={() => setShowAdvanced(!showAdvanced)}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  width: '100%',
                  background: 'transparent',
                  border: 'none',
                  color: 'var(--text-secondary)',
                  fontSize: 11.5,
                  fontWeight: 600,
                  cursor: 'pointer',
                  padding: '4px 0',
                }}
              >
                <span style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                  <Sliders size={13} /> Advanced Settings
                </span>
                {showAdvanced ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
              </button>

              {showAdvanced && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 12, marginTop: 10, padding: 10, borderRadius: 6, background: 'var(--bg-surface-raised)' }}>
                  {/* Mock Mode */}
                  <label style={{ display: 'flex', alignItems: 'flex-start', gap: 8, cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={mockMode}
                      onChange={(e) => setMockMode(e.target.checked)}
                      style={{ marginTop: 2 }}
                    />
                    <div>
                      <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--text-primary)' }}>
                        Mock Mode (Persisted Snapshot Fixtures)
                      </div>
                      <div style={{ fontSize: 10.5, color: 'var(--text-tertiary)', marginTop: 2 }}>
                        Replays baseline fixtures from <code>baseline_snapshots.json</code> without live warehouse credentials. Never fabricates values.
                      </div>
                    </div>
                  </label>

                  {/* Execution Timeout */}
                  <div>
                    <label style={{ fontSize: 11, fontWeight: 600, color: 'var(--text-secondary)', display: 'block', marginBottom: 4 }}>
                      Execution Timeout (seconds)
                    </label>
                    <input
                      type="number"
                      min="5"
                      max="300"
                      value={timeoutSeconds}
                      onChange={(e) => setTimeoutSeconds(parseInt(e.target.value, 10) || 60)}
                      style={{ ...INPUT_STYLE, padding: '4px 8px', fontSize: 11.5 }}
                    />
                  </div>
                </div>
              )}
            </div>

            {/* Informational Banner if live execution is blocked by undeployed source/target */}
            {!mockMode && !readiness?.can_run_live && (
              <div style={{
                padding: '9px 12px',
                borderRadius: 6,
                background: 'rgba(234, 179, 8, 0.08)',
                border: '1px solid rgba(234, 179, 8, 0.25)',
                fontSize: 11,
                color: '#d97706',
                display: 'flex',
                flexDirection: 'column',
                gap: 6,
              }}>
                <div style={{ display: 'flex', alignItems: 'flex-start', gap: 6, color: '#f59e0b', fontWeight: 600 }}>
                  <AlertCircle size={14} style={{ flexShrink: 0, marginTop: 1 }} />
                  <span>
                    {!readiness?.source?.is_deployed
                      ? 'Source model is extracted from PBIX but not published to a live Fabric/Power BI workspace.'
                      : !readiness?.target?.is_deployed
                      ? 'Target model has not been deployed to the warehouse.'
                      : 'Warehouse connection credentials not configured.'}
                  </span>
                </div>
                <div style={{ fontSize: 10.5, color: 'var(--text-secondary)' }}>
                  Live DAX vs SQL execution requires deployed endpoints on both sides. You can switch to Mock Mode to verify baseline parity immediately.
                </div>
                <button
                  type="button"
                  onClick={() => setMockMode(true)}
                  style={{
                    alignSelf: 'flex-start',
                    padding: '3px 9px',
                    fontSize: 11,
                    fontWeight: 700,
                    borderRadius: 4,
                    background: '#f59e0b',
                    color: '#000',
                    border: 'none',
                    cursor: 'pointer',
                    marginTop: 2,
                  }}
                >
                  Switch to Mock Mode (Baseline Parity)
                </button>
              </div>
            )}

            {/* Run Button with Deployment Gate */}
            <button
              type="submit"
              disabled={running || !selectedMetric || (!mockMode && !readiness?.can_run_live)}
              title={
                !mockMode && !readiness?.can_run_live
                  ? 'Both source and target must be deployed for live execution, or switch to Mock Mode'
                  : 'Run comparison'
              }
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                gap: 8,
                padding: '10px 16px',
                borderRadius: 6,
                background: (!mockMode && !readiness?.can_run_live) ? 'var(--bg-surface-raised)' : 'var(--accent-blue)',
                color: (!mockMode && !readiness?.can_run_live) ? 'var(--text-tertiary)' : '#fff',
                border: (!mockMode && !readiness?.can_run_live) ? '1px solid var(--border-main)' : 'none',
                fontSize: 12.5,
                fontWeight: 700,
                cursor: running || !selectedMetric || (!mockMode && !readiness?.can_run_live) ? 'not-allowed' : 'pointer',
                opacity: running ? 0.6 : 1,
                marginTop: 4,
                transition: 'all 0.15s ease',
              }}
            >
              {running ? (
                <>
                  <RefreshCw size={14} className="animate-spin" />
                  Running Concurrent Comparison…
                </>
              ) : !mockMode && !readiness?.can_run_live ? (
                <>
                  <Shield size={14} />
                  Deployment Required for Live Execution
                </>
              ) : mockMode ? (
                <>
                  <Play size={14} />
                  Run Comparison (Mock Mode)
                </>
              ) : (
                <>
                  <Play size={14} />
                  Run Comparison (Live DAX vs SQL)
                </>
              )}
            </button>
          </form>
        </div>

        {/* ── RIGHT: RESULTS & HISTORY WORKSPACE ───────────────────────── */}
        <div style={{
          background: 'var(--bg-surface)',
          borderRadius: 8,
          border: '1px solid var(--border-main)',
          minHeight: 480,
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden',
        }}>
          {/* Top Tab Bar */}
          <div style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            borderBottom: '1px solid var(--border-main)',
            padding: '0 16px',
            background: 'var(--bg-surface-raised)',
          }}>
            <div style={{ display: 'flex', gap: 20 }}>
              <button
                type="button"
                onClick={() => setActiveTab('results')}
                style={{
                  padding: '12px 0',
                  background: 'transparent',
                  border: 'none',
                  borderBottom: `2px solid ${activeTab === 'results' ? 'var(--accent-blue)' : 'transparent'}`,
                  color: activeTab === 'results' ? 'var(--text-primary)' : 'var(--text-secondary)',
                  fontSize: 12.5,
                  fontWeight: activeTab === 'results' ? 700 : 500,
                  cursor: 'pointer',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 6,
                }}
              >
                Comparison Results
                {currentResult?.verdict && (
                  <span style={{
                    fontSize: 10,
                    fontWeight: 700,
                    padding: '1px 6px',
                    borderRadius: 4,
                    background: currentResult.passed ? 'rgba(16, 185, 129, 0.15)' : 'rgba(239, 68, 68, 0.15)',
                    color: currentResult.passed ? '#10B981' : '#EF4444',
                  }}>
                    {currentResult.verdict}
                  </span>
                )}
              </button>

              <button
                type="button"
                onClick={() => setActiveTab('history')}
                style={{
                  padding: '12px 0',
                  background: 'transparent',
                  border: 'none',
                  borderBottom: `2px solid ${activeTab === 'history' ? 'var(--accent-blue)' : 'transparent'}`,
                  color: activeTab === 'history' ? 'var(--text-primary)' : 'var(--text-secondary)',
                  fontSize: 12.5,
                  fontWeight: activeTab === 'history' ? 700 : 500,
                  cursor: 'pointer',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 6,
                }}
              >
                Comparison History
                <span style={{
                  fontSize: 10.5,
                  padding: '1px 6px',
                  borderRadius: 10,
                  background: 'var(--bg-surface)',
                  color: 'var(--text-tertiary)',
                  fontWeight: 600,
                }}>
                  {history.length}
                </span>
              </button>
            </div>

            <div style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>
              {activeTab === 'results' && currentResult?.executed_at && (
                <span>Executed: {new Date(currentResult.executed_at).toLocaleTimeString()}</span>
              )}
            </div>
          </div>

          {/* Tab Content Area */}
          <div style={{ padding: 18, flex: 1 }}>
            {activeTab === 'results' ? (
              <MetricComparisonResults
                result={currentResult}
                running={running}
                error={error}
                projectId={activeProjectId}
              />
            ) : (
              /* History Data Table */
              <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                {/* History Filter Bar */}
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', paddingBottom: 6 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                    <span style={{ fontSize: 11, color: 'var(--text-tertiary)', fontWeight: 700, textTransform: 'uppercase' }}>
                      Warehouse:
                    </span>
                    {['ALL', 'SNOWFLAKE', 'DATABRICKS'].map((wh) => (
                      <button
                        key={wh}
                        type="button"
                        onClick={() => setHistoryWarehouseFilter(wh)}
                        style={{
                          padding: '3px 8px',
                          fontSize: 11,
                          fontWeight: 600,
                          borderRadius: 4,
                          border: historyWarehouseFilter === wh ? '1px solid var(--accent-blue)' : '1px solid var(--border-main)',
                          background: historyWarehouseFilter === wh ? 'rgba(99, 102, 241, 0.15)' : 'var(--bg-surface-raised)',
                          color: historyWarehouseFilter === wh ? 'var(--accent-blue)' : 'var(--text-secondary)',
                          cursor: 'pointer',
                        }}
                      >
                        {wh === 'ALL' ? 'All' : wh === 'SNOWFLAKE' ? '❄️ Snowflake' : '🧱 Databricks'}
                      </button>
                    ))}
                  </div>
                  <span style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>
                    Showing {history.filter(h => historyWarehouseFilter === 'ALL' || String(h.target_platform || '').toUpperCase() === historyWarehouseFilter).length} of {history.length} runs
                  </span>
                </div>

                {history.length === 0 ? (
                  <div style={{ padding: '64px 24px', textAlign: 'center', color: 'var(--text-tertiary)', fontSize: 12 }}>
                    No comparison runs recorded yet for this project.
                  </div>
                ) : (
                  <div style={{ overflowX: 'auto' }}>
                    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
                      <thead>
                        <tr style={{
                          background: 'var(--bg-surface-raised)',
                          borderBottom: '1px solid var(--border-main)',
                          textAlign: 'left',
                          color: 'var(--text-tertiary)',
                          fontSize: 11,
                        }}>
                          <th style={{ padding: '8px 12px' }}>Metric</th>
                          <th style={{ padding: '8px 12px' }}>Source Platform</th>
                          <th style={{ padding: '8px 12px' }}>Target Platform</th>
                          <th style={{ padding: '8px 12px' }}>Source Val</th>
                          <th style={{ padding: '8px 12px' }}>Target Val</th>
                          <th style={{ padding: '8px 12px' }}>Variance</th>
                          <th style={{ padding: '8px 12px' }}>Verdict</th>
                          <th style={{ padding: '8px 12px' }}>Timestamp</th>
                          <th style={{ padding: '8px 12px', textAlign: 'right' }}>Action</th>
                        </tr>
                      </thead>
                      <tbody>
                        {history
                          .filter(h => historyWarehouseFilter === 'ALL' || String(h.target_platform || '').toUpperCase() === historyWarehouseFilter)
                          .map((run) => {
                            const isPass = run.verdict === 'PASS';
                            const isFail = run.verdict === 'FAIL';
                            return (
                              <tr key={run.id} style={{ borderBottom: '1px solid var(--border-main)' }}>
                                <td style={{ padding: '10px 12px', fontWeight: 600, color: 'var(--text-primary)', fontFamily: 'monospace' }}>
                                  {run.metric_name}
                                </td>
                                <td style={{ padding: '10px 12px', color: 'var(--text-secondary)' }}>
                                  {run.source_platform}
                                </td>
                                <td style={{ padding: '10px 12px', color: 'var(--text-secondary)' }}>
                                  {run.target_platform}
                                </td>
                                <td style={{ padding: '10px 12px', color: 'var(--text-primary)', fontFamily: 'monospace' }}>
                                  {run.source_value !== null && run.source_value !== undefined ? run.source_value : 'NULL'}
                                </td>
                                <td style={{ padding: '10px 12px', color: 'var(--text-primary)', fontFamily: 'monospace' }}>
                                  {run.target_value !== null && run.target_value !== undefined ? run.target_value : 'NULL'}
                                </td>
                                <td style={{
                                  padding: '10px 12px',
                                  fontFamily: 'monospace',
                                  color: isPass ? '#10B981' : isFail ? '#EF4444' : '#F59E0B',
                                }}>
                                  {run.variance_pct !== null && run.variance_pct !== undefined ? `${Number(run.variance_pct).toFixed(4)}%` : 'N/A'}
                                </td>
                                <td style={{ padding: '10px 12px' }}>
                                  <span style={{
                                    fontSize: 10.5,
                                    fontWeight: 700,
                                    padding: '2px 7px',
                                    borderRadius: 4,
                                    background: isPass ? 'rgba(16, 185, 129, 0.12)' : isFail ? 'rgba(239, 68, 68, 0.12)' : 'rgba(245, 158, 11, 0.12)',
                                    color: isPass ? '#10B981' : isFail ? '#EF4444' : '#F59E0B',
                                  }}>
                                    {run.verdict}
                                  </span>
                                </td>
                                <td style={{ padding: '10px 12px', color: 'var(--text-tertiary)', fontSize: 11 }}>
                                  {run.executed_at ? new Date(run.executed_at).toLocaleTimeString() : '—'}
                                </td>
                                <td style={{ padding: '10px 12px', textAlign: 'right' }}>
                                  <button
                                    type="button"
                                    onClick={() => handleSelectHistoryRun(run)}
                                    style={{
                                      display: 'inline-flex',
                                      alignItems: 'center',
                                      gap: 4,
                                      padding: '4px 8px',
                                      borderRadius: 4,
                                      fontSize: 11,
                                      fontWeight: 600,
                                      background: 'var(--bg-surface-raised)',
                                      color: 'var(--text-secondary)',
                                      border: '1px solid var(--border-main)',
                                      cursor: 'pointer',
                                    }}
                                  >
                                    <Eye size={12} /> Inspect
                                  </button>
                                </td>
                              </tr>
                            );
                          })}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </div>
    )}
  </div>
);
}
