import React, { useState, useEffect, useMemo, useCallback } from 'react';
import {
  Play, RefreshCw, ChevronDown, ChevronRight, Sliders, CheckCircle2,
  XCircle, AlertCircle, Eye, Layers, Database, Search, ArrowRight,
  Shield, Check, Clock, Table, Calendar, ShieldCheck, Lock, FileSpreadsheet
} from 'lucide-react';
import PageHeader from '../components/common/PageHeader';
import { useProjects } from '../hooks/useProjects';
import { useDeployedViews } from '../hooks/useDeployedViews';
import { useMetricComparison } from '../hooks/useMetricComparison';
import { authFetch } from '../utils/api';
import { extractViewName, extractMetricName, SELECT_STYLE, INPUT_STYLE, LABEL_STYLE, BTN_SECONDARY } from '../components/comparator/comparatorUtils';

import DeploymentContextCard from '../components/comparator/DeploymentContextCard';
import MetricParityTab from '../components/comparator/MetricParityTab';
import SliceParityTab from '../components/comparator/SliceParityTab';
import GoldenDatasetTab from '../components/comparator/GoldenDatasetTab';
import TimeWindowParityTab from '../components/comparator/TimeWindowParityTab';
import QualityLinterTab from '../components/comparator/QualityLinterTab';
import AccessPolicyTab from '../components/comparator/AccessPolicyTab';
import EvidenceActionBar from '../components/comparator/EvidenceActionBar';

// Helper to determine warehouse type for a project / model
function getProjectWarehouse(p, dep) {
  const t = String(p?.target_type || p?.platform || dep?.target_type || dep?.platform || '').toUpperCase();
  if (t.includes('DATABRICKS')) return 'DATABRICKS';
  if (t.includes('SNOWFLAKE')) return 'SNOWFLAKE';
  return 'OTHER';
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
  const [deployedOnly, setDeployedOnly] = useState(true);
  const [deployedMap, setDeployedMap] = useState({});
  const [readiness, setReadiness] = useState(null);
  const [readinessLoading, setReadinessLoading] = useState(false);

  // Active Tab State: 6 Golden Parity & Comparator Tabs
  // 'metric_parity' | 'slice_parity' | 'golden_dataset' | 'time_window' | 'quality_linter' | 'access_policy'
  const [activeTab, setActiveTab] = useState('metric_parity');
  const [showHistoryModal, setShowHistoryModal] = useState(false);
  const [historyWarehouseFilter, setHistoryWarehouseFilter] = useState('ALL');

  // ─── Configuration Form State ────────────────────────────────────────
  const [selectedMetric, setSelectedMetric] = useState('');
  const [sourcePlatform, setSourcePlatform] = useState('fabric'); // 'fabric' | 'power_bi'
  const [targetPlatform, setTargetPlatform] = useState('SNOWFLAKE'); // 'SNOWFLAKE' | 'DATABRICKS'
  const [targetView, setTargetView] = useState('');
  const [tolerancePct, setTolerancePct] = useState('0.01');
  const [nullPolicy, setNullPolicy] = useState('STRICT_NULL'); // 'STRICT_NULL' | 'NULL_EQUALS_ZERO'
  const [timeoutSeconds, setTimeoutSeconds] = useState(60);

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
      const pid = String(p.id || p.project_id || '').trim();
      const dep = deployedMap[pid];
      const w = getProjectWarehouse(p, dep);
      if (w === 'SNOWFLAKE') sf++;
      else if (w === 'DATABRICKS') db++;
    });
    return { ALL: projects.length, SNOWFLAKE: sf, DATABRICKS: db };
  }, [projects, deployedMap]);

  // Filter projects/models based on active warehouse filter & deployedOnly toggle
  const filteredProjects = useMemo(() => {
    let list = projects;
    if (warehouseFilter !== 'ALL') {
      list = list.filter((p) => {
        const pid = String(p.id || p.project_id || '').trim();
        const dep = deployedMap[pid];
        return getProjectWarehouse(p, dep) === warehouseFilter;
      });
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

  // Active project ID: only active if explicitly selected or if there is exactly 1 valid candidate in filtered list
  const activeProjectId = useMemo(() => {
    if (!selectedProjectId) {
      if (filteredProjects.length === 1) {
        return filteredProjects[0]?.id || filteredProjects[0]?.project_id || '';
      }
      return '';
    }
    const exists = filteredProjects.some((p) => (p.id || p.project_id || p.name) === selectedProjectId);
    if (!exists) {
      if (filteredProjects.length === 1) {
        return filteredProjects[0]?.id || filteredProjects[0]?.project_id || '';
      }
      return '';
    }
    return selectedProjectId;
  }, [selectedProjectId, filteredProjects]);

  // Handle warehouse filter change and auto-align selected project and target platform
  const handleWarehouseFilterChange = (w) => {
    setWarehouseFilter(w);
    setTargetPlatform(w === 'ALL' ? 'SNOWFLAKE' : w);

    // Filter projects for the new warehouse
    const nextList = projects.filter((p) => {
      const pid = String(p.id || p.project_id || '').trim();
      const dep = deployedMap[pid];
      const matchWh = (w === 'ALL') || getProjectWarehouse(p, dep) === w;
      if (!matchWh) return false;
      if (deployedOnly && Object.keys(deployedMap).length > 0) {
        const d = deployedMap[pid];
        return d ? Boolean(d.target_deployed || d.fully_deployed) : true;
      }
      return true;
    });

    // Check if currently selected model is valid in nextList
    const isCurrentValid = selectedProjectId && nextList.some((p) => (p.id || p.project_id || p.name) === selectedProjectId);

    if (isCurrentValid) {
      // Keep selection
    } else if (nextList.length === 1) {
      // Auto-select only when there is exactly one valid candidate
      setSelectedProjectId?.(nextList[0].id || nextList[0].project_id || nextList[0].name);
    } else {
      // Clear incompatible selection and require explicit selection
      setSelectedProjectId?.('');
    }
  };

  // ─── Project Views & Metrics ─────────────────────────────────────────
  const { views = [], selectedView = '', loading: viewsLoading } = useDeployedViews(activeProjectId);
  const [projectMetrics, setProjectMetrics] = useState([]);
  const [projectDimensions, setProjectDimensions] = useState([]);
  const [metricsLoading, setMetricsLoading] = useState(false);
  const [metricSearch, setMetricSearch] = useState('');

  const fetchProjectMetrics = useCallback(async (projId, platform) => {
    if (!projId) return;
    setMetricsLoading(true);
    setReadinessLoading(true);
    try {
      const platQuery = platform ? `&platform=${encodeURIComponent(platform)}` : '';
      let res = await authFetch(`/api/bi-truth/metric-comparison/metrics?project_id=${encodeURIComponent(projId)}${platQuery}`);
      if (!res.ok) {
        res = await authFetch(`/api/reconciliation/project-metrics?project_id=${encodeURIComponent(projId)}`);
      }
      if (res.ok) {
        const data = await res.json();
        setProjectMetrics(data.metrics || []);
        setProjectDimensions(data.dimensions || []);
        if (data.readiness) {
          setReadiness(data.readiness);
        }
        const resolvedV = data.target_view || data.readiness?.target?.semantic_view;
        if (resolvedV) {
          const autoV = extractViewName(resolvedV);
          if (autoV) {
            setTargetView(autoV);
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
      fetchProjectMetrics(activeProjectId, targetPlatform);
    }
  }, [activeProjectId, targetPlatform, fetchProjectMetrics]);

  // ─── Comparison Hook ─────────────────────────────────────────────────
  const {
    history = [],
    loading: historyLoading,
    running,
    currentResult,
    setCurrentResult,
    error,
    config,
    runComparison,
  } = useMetricComparison(activeProjectId);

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
      await runComparison({
        metric_name: selectedMetric,
        source_platform: sourcePlatform,
        target_platform: targetPlatform,
        target_view: extractViewName(targetView) || undefined,
        tolerance_pct: parseFloat(tolerancePct) || 0.01,
        null_policy: nullPolicy,
        timeout_seconds: timeoutSeconds || 60,
      });
    } catch {
      // Handled in useMetricComparison
    }
  };

  const handleSelectHistoryRun = (run) => {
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
    setActiveTab('metric_parity');
    setShowHistoryModal(false);
  };

  const tabItems = [
    { id: 'metric_parity', label: '1. Metric Parity', icon: Play, desc: 'Overall metric value comparison' },
    { id: 'slice_parity', label: '2. Slice-by-Slice Parity', icon: Layers, desc: 'Multi-dimensional slicing & filters' },
    { id: 'golden_dataset', label: '3. Golden Dataset', icon: FileSpreadsheet, desc: 'CSV exports & raw row comparison' },
    { id: 'time_window', label: '4. Time-Window Parity', icon: Calendar, desc: 'Daily, monthly, quarterly intervals' },
    { id: 'quality_linter', label: '5. Quality Linter', icon: Shield, desc: 'Semantic governance & definitions' },
    { id: 'access_policy', label: '6. Access Policy', icon: Lock, desc: 'Power BI TMDL vs Warehouse RLS' },
  ];

  // ─── Section 10: Restored Validation Checklist Status Capabilities ──
  const parityStatus = useMemo(() => {
    if (running) return 'RUNNING';
    if (currentResult?.verdict === 'PASS') return 'PASSED';
    if (currentResult?.verdict === 'FAIL') return 'FAILED';
    if (currentResult?.verdict === 'NOT_COMPARABLE') return 'NOT_COMPARABLE';
    if (history.length > 0) {
      const last = history[0];
      if (last.verdict === 'PASS') return 'PASSED';
      if (last.verdict === 'FAIL') return 'FAILED';
      if (last.verdict === 'NOT_COMPARABLE') return 'NOT_COMPARABLE';
    }
    return 'NOT_CHECKED';
  }, [running, currentResult, history]);

  const parityDetails = useMemo(() => {
    const res = currentResult || history[0];
    if (!res) {
      return {
        title: 'Parity not checked yet',
        detail: 'Real-time comparison: Fabric / Power BI DAX vs Snowflake / Databricks SQL measure with tolerance checks.',
        lastRunTime: null,
        modelPair: null,
      };
    }
    const isPass = (res.verdict === 'PASS');
    const variance = res.variance_pct !== undefined ? `${Number(res.variance_pct).toFixed(4)}%` : '0.00%';
    const metric = res.metric_name || selectedMetric || 'Metric';
    const timeStr = res.timestamp || res.created_at ? new Date(res.timestamp || res.created_at).toLocaleTimeString() : 'Recent';
    return {
      title: isPass ? `Parity verified (${metric})` : `Parity variance detected (${metric})`,
      detail: `Variance: ${variance} · Absolute Δ: ${res.absolute_difference ?? 0} · Tolerance: ${res.tolerance_pct ?? tolerancePct}%`,
      lastRunTime: timeStr,
      modelPair: `${sourcePlatform.toUpperCase()} ↔ ${targetPlatform.toUpperCase()}`,
      diagnostics: res.reason || (isPass ? 'Execution values match within configured tolerance bounds.' : 'Values exceed tolerance threshold.'),
      verdict: res.verdict,
    };
  }, [currentResult, history, selectedMetric, sourcePlatform, targetPlatform, tolerancePct]);

  const [accessValidationResult, setAccessValidationResult] = useState(null);

  const accessStatus = useMemo(() => {
    if (accessValidationResult?.verification_status === 'PASSED' || accessValidationResult?.status === 'translated') {
      return 'PASSED';
    }
    if (accessValidationResult?.status === 'not translated') {
      return 'FAILED';
    }
    return 'NOT_CHECKED';
  }, [accessValidationResult]);

  const accessDetails = useMemo(() => {
    if (accessValidationResult) {
      const isPass = accessValidationResult.status === 'translated';
      const role = accessValidationResult.verification?.policy_comparison?.source_role || 'TMDL Role';
      return {
        title: isPass ? `Row-level security verified (${role})` : `Row-level security rejected (${role})`,
        detail: isPass
          ? `Compiled and verified into Snowflake ROW ACCESS POLICY with ${accessValidationResult.verification?.identity_context || 'CURRENT_USER()'}`
          : accessValidationResult.reason || 'Translation failed.',
      };
    }
    return {
      title: 'Row-level security not checked yet',
      detail: `Compile a Power BI role filter into a ${targetPlatform === 'DATABRICKS' ? 'Databricks row filter' : 'Snowflake row access policy'} to keep both in sync.`,
    };
  }, [accessValidationResult, targetPlatform]);

  return (
    <div style={{
      display: 'flex',
      flexDirection: 'column',
      minHeight: '100%',
      padding: '20px 24px',
      background: 'var(--bg-app)',
      gap: 16,
    }}>
      {/* ── 1. STANDARDIZED PAGE HEADER ───────────────────────────────── */}
      <PageHeader
        title="Metric Comparator"
        description="Golden Parity Reconciliation & Cross-Platform Semantic Metric Verification."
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
                  minWidth: 260,
                  fontSize: 12,
                  fontWeight: 600,
                  border: !activeProjectId ? '1px solid #eab308' : undefined,
                }}
              >
                <option value="">-- Choose Semantic Model ({filteredProjects.length} available) --</option>
                {filteredProjects.map((p) => {
                  const pid = p.id || p.project_id || p.name;
                  const dep = deployedMap[pid];
                  const wh = getProjectWarehouse(p, dep);
                  const tag = wh === 'SNOWFLAKE' ? '❄️ Snowflake' : wh === 'DATABRICKS' ? '🧱 Databricks' : wh;
                  const depStatus = dep?.fully_deployed ? 'Live Ready' : dep?.target_deployed ? 'Deployed' : 'Extracted Only';
                  const targetObj = dep?.target_view ? ` · View: ${extractViewName(dep.target_view)}` : '';
                  return (
                    <option key={pid} value={pid}>
                      {p.name || pid} [{tag} · {depStatus}{targetObj}]
                    </option>
                  );
                })}
              </select>
            </div>
          </div>
        }
      />

      {/* ── 2. DEPLOYMENT & MODEL CONTEXT CARD ───────────────────────────── */}
      {!activeProjectId && (
        <div style={{
          padding: '12px 16px',
          borderRadius: 8,
          background: 'rgba(234, 179, 8, 0.12)',
          border: '1px solid rgba(234, 179, 8, 0.35)',
          color: '#eab308',
          fontSize: 12.5,
          fontWeight: 600,
          display: 'flex',
          alignItems: 'center',
          gap: 10,
        }}>
          <AlertCircle size={16} />
          <span>
            Please select a semantic model from the <strong>Model</strong> dropdown above to inspect metadata and run cross-platform parity checks.
          </span>
        </div>
      )}

      <DeploymentContextCard
        readiness={readiness}
        loading={readinessLoading}
        activeProjectId={activeProjectId}
        targetView={targetView}
        targetPlatform={targetPlatform}
        onRefresh={() => fetchProjectMetrics(activeProjectId)}
        parityStatus={parityStatus}
        parityDetails={parityDetails}
        onCheckParity={handleRun}
        parityRunning={running}
        accessStatus={accessStatus}
        accessDetails={accessDetails}
        onOpenAccessPolicy={() => setActiveTab('access_policy')}
      />

      {/* ── 3. 6 RESTORED GOLDEN PARITY NAVIGATION TABS ─────────────────── */}
      <div style={{
        display: 'flex',
        alignItems: 'center',
        gap: 6,
        borderBottom: '1px solid var(--border-main)',
        paddingBottom: 2,
        overflowX: 'auto',
      }}>
        {tabItems.map((tab) => {
          const IconComponent = tab.icon;
          const isActive = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              onClick={() => setActiveTab(tab.id)}
              style={{
                padding: '9px 14px',
                background: isActive ? 'var(--bg-surface)' : 'transparent',
                border: '1px solid',
                borderColor: isActive ? 'var(--border-main)' : 'transparent',
                borderBottom: isActive ? '2px solid var(--accent-blue)' : '2px solid transparent',
                borderRadius: '6px 6px 0 0',
                color: isActive ? 'var(--text-primary)' : 'var(--text-secondary)',
                fontWeight: isActive ? 700 : 500,
                fontSize: 12.5,
                cursor: 'pointer',
                display: 'flex',
                alignItems: 'center',
                gap: 7,
                whiteSpace: 'nowrap',
                transition: 'all 0.15s ease',
              }}
              title={tab.desc}
            >
              <IconComponent size={14} style={{ color: isActive ? 'var(--accent-blue)' : 'var(--text-tertiary)' }} />
              <span>{tab.label}</span>
            </button>
          );
        })}
      </div>

      {/* ── 4. ACTIVE TAB WORKBENCH BODY ─────────────────────────────────── */}
      <div style={{ width: '100%' }}>
        {activeTab === 'metric_parity' && (
          <MetricParityTab
            projectMetrics={projectMetrics}
            filteredMetrics={filteredMetrics}
            metricSearch={metricSearch}
            setMetricSearch={setMetricSearch}
            selectedMetric={selectedMetric}
            setSelectedMetric={setSelectedMetric}
            sourcePlatform={sourcePlatform}
            setSourcePlatform={setSourcePlatform}
            targetPlatform={targetPlatform}
            setTargetPlatform={setTargetPlatform}
            targetView={targetView}
            setTargetView={setTargetView}
            views={views}
            tolerancePct={tolerancePct}
            setTolerancePct={setTolerancePct}
            nullPolicy={nullPolicy}
            setNullPolicy={setNullPolicy}
            timeoutSeconds={timeoutSeconds}
            setTimeoutSeconds={setTimeoutSeconds}
            running={running}
            onRun={handleRun}
            currentResult={currentResult}
            readiness={readiness}
            error={error}
          />
        )}

        {activeTab === 'slice_parity' && (
          <SliceParityTab
            projectId={activeProjectId}
            projectMetrics={projectMetrics}
            projectDimensions={projectDimensions}
            views={views}
            targetPlatform={targetPlatform}
            readiness={readiness}
          />
        )}

        {activeTab === 'golden_dataset' && (
          <GoldenDatasetTab
            projectId={activeProjectId}
            selectedMetric={selectedMetric}
            targetView={targetView}
            targetPlatform={targetPlatform}
            readiness={readiness}
          />
        )}

        {activeTab === 'time_window' && (
          <TimeWindowParityTab
            projectId={activeProjectId}
            projectMetrics={projectMetrics}
            projectDimensions={projectDimensions}
            targetView={targetView}
            targetPlatform={targetPlatform}
            readiness={readiness}
          />
        )}

        {activeTab === 'quality_linter' && (
          <QualityLinterTab projectId={activeProjectId} />
        )}

        {activeTab === 'access_policy' && (
          <AccessPolicyTab
            projectId={activeProjectId}
            targetPlatform={targetPlatform}
            readiness={readiness}
            projectMetrics={projectMetrics}
            onVerifySuccess={(data) => setAccessValidationResult(data)}
          />
        )}
      </div>

      {/* ── 5. EVIDENCE PACK & CERTIFICATION ACTION BAR ─────────────────── */}
      <div style={{ width: '100%', flexShrink: 0, marginTop: 8 }}>
        <EvidenceActionBar
          projectId={activeProjectId}
          selectedMetric={selectedMetric}
          currentResult={currentResult}
          historyCount={history.length}
          onOpenHistory={() => setShowHistoryModal(true)}
        />
      </div>

      {/* ── 6. COMPARISON HISTORY MODAL / DRAWER ────────────────────────── */}
      {showHistoryModal && (
        <div style={{
          position: 'fixed',
          top: 0,
          left: 0,
          right: 0,
          bottom: 0,
          backgroundColor: 'rgba(0,0,0,0.65)',
          backdropFilter: 'blur(3px)',
          zIndex: 9999,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          padding: 20,
        }}>
          <div style={{
            background: 'var(--bg-surface)',
            border: '1px solid var(--border-main)',
            borderRadius: 10,
            width: '100%',
            maxWidth: 1000,
            maxHeight: '85vh',
            display: 'flex',
            flexDirection: 'column',
            boxShadow: '0 10px 30px rgba(0,0,0,0.5)',
            overflow: 'hidden',
          }}>
            {/* Modal Header */}
            <div style={{
              padding: '14px 18px',
              borderBottom: '1px solid var(--border-main)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              background: 'var(--bg-surface-raised)',
            }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <Clock size={16} style={{ color: 'var(--accent-blue)' }} />
                <span style={{ fontSize: 13, fontWeight: 700, color: 'var(--text-primary)' }}>
                  Metric Comparison Run History ({history.length})
                </span>
              </div>
              <button
                type="button"
                onClick={() => setShowHistoryModal(false)}
                style={{
                  background: 'transparent',
                  border: 'none',
                  color: 'var(--text-tertiary)',
                  fontSize: 16,
                  cursor: 'pointer',
                  padding: '4px 8px',
                }}
              >
                ✕
              </button>
            </div>

            {/* Modal Body */}
            <div style={{ padding: 18, overflowY: 'auto', flex: 1, display: 'flex', flexDirection: 'column', gap: 12 }}>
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
              </div>

              {history.length === 0 ? (
                <div style={{ padding: 48, textAlign: 'center', color: 'var(--text-tertiary)', fontSize: 12 }}>
                  No comparison runs recorded yet.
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
          </div>
        </div>
      )}
    </div>
  );
}
