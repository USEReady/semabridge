import React, { useState, useEffect, useMemo, useCallback, useRef } from 'react';
import {
  Play, RefreshCw, ChevronDown, ChevronRight, Sliders, CheckCircle2,
  XCircle, AlertCircle, Eye, Layers, Database, Search, ArrowRight,
  Shield, Check, Clock, Table, Calendar, ShieldCheck, Lock, FileSpreadsheet
} from 'lucide-react';
import PageHeader from '../components/common/PageHeader';
import { useProjects } from '../hooks/useProjects';
import { useDeployedViews } from '../hooks/useDeployedViews';
import { useMetricComparison } from '../hooks/useMetricComparison';
import { authFetch, safeJson } from '../utils/api';
import {
  extractViewName,
  extractMetricName,
  DEPLOYMENT_GATE_SOURCE_MESSAGE,
  SELECT_STYLE,
  INPUT_STYLE,
  LABEL_STYLE,
  BTN_SECONDARY,
} from '../components/comparator/comparatorUtils';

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
  const [selectedModelId, setSelectedModelId] = useState('');

  // Active Tab State: 6 Golden Parity & Comparator Tabs
  // 'metric_parity' | 'slice_parity' | 'golden_dataset' | 'time_window' | 'quality_linter' | 'access_policy'
  const [activeTab, setActiveTab] = useState('metric_parity');
  const [showHistoryModal, setShowHistoryModal] = useState(false);
  const [historyWarehouseFilter, setHistoryWarehouseFilter] = useState('ALL');

  // ─── Configuration Form State ────────────────────────────────────────
  const [selectedMetric, setSelectedMetric] = useState('');
  const [sourcePlatform, setSourcePlatform] = useState('fabric'); // 'fabric' | 'power_bi' | 'pbi_desktop'
  const [targetPlatform, setTargetPlatform] = useState('SNOWFLAKE'); // 'SNOWFLAKE' | 'DATABRICKS'
  const [targetView, setTargetView] = useState('');
  const [tolerancePct, setTolerancePct] = useState('0.01');
  const [nullPolicy, setNullPolicy] = useState('STRICT_NULL'); // 'STRICT_NULL' | 'NULL_EQUALS_ZERO'
  const [timeoutSeconds, setTimeoutSeconds] = useState(60);

  const effectiveTargetView = extractViewName(targetView) || readiness?.target?.semantic_view || '';

  // Fetch deployed status of all models
  useEffect(() => {
    let mounted = true;
    authFetch('/api/bi-truth/metric-comparison/models?deployed_only=false')
      .then((res) => (res.ok ? safeJson(res, []) : []))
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
      .catch(() => { });
    return () => {
      mounted = false;
    };
  }, []);

  // Compute counts per warehouse across all projects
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

  // Active project ID strictly matches selection or fallback if exactly 1 project available
  const activeProjectId = useMemo(() => {
    if (selectedProjectId) {
      const exists = projects.some((p) => (p.id || p.project_id || p.name) === selectedProjectId);
      if (exists) return selectedProjectId;
    }
    if (projects.length === 1) {
      return projects[0]?.id || projects[0]?.project_id || '';
    }
    return selectedProjectId || '';
  }, [selectedProjectId, projects]);

  const selectedProject = useMemo(() => {
    return projects.find((p) => (p.id || p.project_id) === activeProjectId);
  }, [projects, activeProjectId]);

  // ─── Project Views & Metrics ─────────────────────────────────────────
  const { views = [], selectedView = '', loading: viewsLoading } = useDeployedViews(activeProjectId);
  const [projectMetrics, setProjectMetrics] = useState([]);
  const [projectDimensions, setProjectDimensions] = useState([]);
  const [metricsLoading, setMetricsLoading] = useState(false);
  const [metricSearch, setMetricSearch] = useState('');

  // ─── Project-Aware & Warehouse-Aware Candidate Models ─────────────────
  const projectModels = useMemo(() => {
    if (!activeProjectId) return [];
    const proj = selectedProject;
    const projName = proj?.name || activeProjectId;
    const dep = deployedMap[activeProjectId];
    const baseWh = getProjectWarehouse(proj, dep);

    if (views && views.length > 0) {
      return views.map((v) => {
        const viewName = v.semantic_view || v.view || '';
        const cleanName = extractViewName(viewName);
        const wh = v.platform ? String(v.platform).toUpperCase() : baseWh;
        const isDep = Boolean(v.is_latest || v.deployed_at || dep?.target_deployed);
        return {
          id: viewName || `${activeProjectId}:${cleanName}`,
          name: projName,
          cleanView: cleanName,
          rawView: viewName,
          platform: wh === 'DATABRICKS' ? 'DATABRICKS' : 'SNOWFLAKE',
          deployed: isDep,
          status: isDep ? 'Deployed' : 'Extracted Only',
          label: `${projName} — ${wh === 'DATABRICKS' ? 'Databricks' : 'Snowflake'} — ${isDep ? 'Deployed' : 'Extracted Only'}${cleanName ? ` [${cleanName}]` : ''}`,
        };
      });
    }

    const isDep = Boolean(dep?.target_deployed || dep?.fully_deployed);
    const viewName = dep?.target_view ? extractViewName(dep.target_view) : '';
    return [{
      id: activeProjectId,
      name: projName,
      cleanView: viewName,
      rawView: dep?.target_view || '',
      platform: baseWh === 'DATABRICKS' ? 'DATABRICKS' : 'SNOWFLAKE',
      deployed: isDep,
      status: isDep ? 'Deployed' : 'Extracted Only',
      label: `${projName} — ${baseWh === 'DATABRICKS' ? 'Databricks' : 'Snowflake'} — ${isDep ? 'Deployed' : 'Extracted Only'}${viewName ? ` [${viewName}]` : ''}`,
    }];
  }, [activeProjectId, views, deployedMap, selectedProject]);

  // Filter project models by warehouse and deployedOnly
  const filteredProjectModels = useMemo(() => {
    return projectModels.filter((m) => {
      if (warehouseFilter !== 'ALL' && m.platform !== warehouseFilter) {
        return false;
      }
      if (deployedOnly && !m.deployed) {
        return false;
      }
      return true;
    });
  }, [projectModels, warehouseFilter, deployedOnly]);

  // Selected Model Object for display
  const selectedModelObj = useMemo(() => {
    return filteredProjectModels.find((m) => m.id === selectedModelId) || (filteredProjectModels.length === 1 ? filteredProjectModels[0] : null);
  }, [filteredProjectModels, selectedModelId]);

  // Automatically select model only when there is exactly one valid candidate; otherwise require explicit selection
  useEffect(() => {
    if (filteredProjectModels.length === 1) {
      const single = filteredProjectModels[0];
      setSelectedModelId(single.id);
      if (single.rawView || single.cleanView) {
        setTargetView(single.cleanView || single.rawView);
      }
      if (single.platform) {
        setTargetPlatform(single.platform);
      }
    } else if (filteredProjectModels.length > 1) {
      const exists = filteredProjectModels.some((m) => m.id === selectedModelId);
      if (!exists) {
        setSelectedModelId('');
      }
    } else {
      setSelectedModelId('');
    }
  }, [filteredProjectModels, selectedModelId]);

  const metricsRequestIdRef = useRef(0);

  const handleProjectChange = (newPid) => {
    metricsRequestIdRef.current++;
    setSelectedProjectId?.(newPid);
    setSelectedModelId('');
    setTargetView('');
    setSelectedMetric('');
    setReadiness(null);
    setProjectMetrics([]);
    setProjectDimensions([]);
    setCurrentResult?.(null);
  };

  const handleModelSelect = (mId) => {
    setSelectedModelId(mId);
    const m = filteredProjectModels.find((cand) => cand.id === mId);
    if (m) {
      if (m.cleanView || m.rawView) {
        setTargetView(m.cleanView || m.rawView);
      }
      if (m.platform) {
        setTargetPlatform(m.platform);
      }
    }
  };

  const handleWarehouseFilterChange = (w) => {
    setWarehouseFilter(w);
    if (w !== 'ALL') {
      setTargetPlatform(w);
    }
    if (w !== 'ALL' && selectedModelId) {
      const m = filteredProjectModels.find((cand) => cand.id === selectedModelId);
      if (m && m.platform !== w) {
        setSelectedModelId('');
        setTargetView('');
        setSelectedMetric('');
      }
    }
  };

  const fetchProjectMetrics = useCallback(async (projId, platform) => {
    if (!projId) return;
    const reqId = ++metricsRequestIdRef.current;
    setMetricsLoading(true);
    setReadinessLoading(true);
    try {
      const platQuery = platform ? `&platform=${encodeURIComponent(platform)}` : '';
      let res = await authFetch(`/api/bi-truth/metric-comparison/metrics?project_id=${encodeURIComponent(projId)}${platQuery}`);
      if (!res.ok) {
        res = await authFetch(`/api/reconciliation/project-metrics?project_id=${encodeURIComponent(projId)}`);
      }
      if (metricsRequestIdRef.current !== reqId) return;
      if (res.ok) {
        const data = await safeJson(res, {});
        if (metricsRequestIdRef.current !== reqId) return;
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
      if (metricsRequestIdRef.current === reqId) {
        console.warn('Could not load project metrics', e);
      }
    } finally {
      if (metricsRequestIdRef.current === reqId) {
        setMetricsLoading(false);
        setReadinessLoading(false);
      }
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

  // Require explicit metric selection by the user rather than seeding the first metric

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

    const trimmedTol = String(tolerancePct ?? '').trim();
    const parsedTol = parseFloat(trimmedTol);
    if (trimmedTol === '' || isNaN(parsedTol) || parsedTol < 0 || parsedTol > 100) {
      alert('Tolerance percentage must be a valid number between 0.0 and 100.0%');
      return;
    }

    try {
      const isDesktopSource = sourcePlatform === 'pbi_desktop';
      await runComparison({
        metric_name: selectedMetric,
        source_platform: sourcePlatform,
        ...(isDesktopSource
          ? {
            source_config: {
              backend: 'pbi_desktop',
              ...(readiness?.source?.live_port ? { port: readiness.source.live_port } : {}),
            },
          }
          : {}),
        target_platform: targetPlatform,
        target_view: extractViewName(targetView) || undefined,
        tolerance_pct: parsedTol,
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
        execution_ms: typeof run.source_execution_duration_ms === 'number' && run.source_execution_duration_ms > 0
          ? run.source_execution_duration_ms
          : (run.source?.execution_ms || 0),
        success: run.source_status
          ? (run.source_status === 'SUCCESS' || run.source_status === 'PASS')
          : (run.source_value !== null && run.source_value !== undefined),
        status: run.source_status || (run.source_value !== null ? 'SUCCESS' : 'BLOCKED'),
      },
      target: {
        platform: run.target_platform,
        raw_value: run.target_value,
        normalized_value: run.target_value !== null ? run.target_value : null,
        query: run.target_query,
        execution_ms: typeof run.target_execution_duration_ms === 'number' && run.target_execution_duration_ms > 0
          ? run.target_execution_duration_ms
          : (run.target?.execution_ms || run.execution_ms || 0),
        success: run.target_status
          ? (run.target_status === 'SUCCESS' || run.target_status === 'PASS')
          : (run.target_value !== null && run.target_value !== undefined),
        status: run.target_status || (run.target_value !== null ? 'SUCCESS' : 'FAILED'),
      },
    };
    if (setCurrentResult) {
      setCurrentResult(formatted);
    }
    if (formatted.metric_name) {
      setSelectedMetric(formatted.metric_name);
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
    return 'NOT_CHECKED';
  }, [running, currentResult]);

  const parityDetails = useMemo(() => {
    const res = currentResult;
    if (!res) {
      return {
        title: 'Parity not checked yet',
        detail: 'Real-time comparison: Fabric / Power BI DAX vs Snowflake / Databricks SQL measure with tolerance checks.',
        lastRunTime: null,
        modelPair: null,
      };
    }
    const isPass = (res.verdict === 'PASS');
    const isNotComparable = (res.verdict === 'NOT_COMPARABLE');
    const metric = res.metric_name || selectedMetric || 'Metric';
    const timeStr = res.timestamp || res.created_at ? new Date(res.timestamp || res.created_at).toLocaleTimeString() : 'Recent';

    if (isNotComparable) {
      return {
        title: `Parity comparison blocked (${metric})`,
        detail: `${res.reason || DEPLOYMENT_GATE_SOURCE_MESSAGE} · Variance: N/A · Absolute Δ: N/A`,
        lastRunTime: timeStr,
        modelPair: `${sourcePlatform.toUpperCase()} ↔ ${targetPlatform.toUpperCase()}`,
        diagnostics: res.reason || DEPLOYMENT_GATE_SOURCE_MESSAGE,
        verdict: 'NOT_COMPARABLE',
      };
    }

    const hasValidNumbers = res.variance_pct !== null && res.variance_pct !== undefined &&
      res.absolute_difference !== null && res.absolute_difference !== undefined &&
      res.source?.success !== false && res.target?.success !== false;

    const variance = hasValidNumbers ? `${Number(res.variance_pct).toFixed(4)}%` : 'N/A';
    const absDiff = hasValidNumbers ? `${Number(res.absolute_difference).toFixed(4)}` : 'N/A';

    return {
      title: isPass ? `Parity verified (${metric})` : `Parity variance detected (${metric})`,
      detail: hasValidNumbers
        ? `Variance: ${variance} · Absolute Δ: ${absDiff} · Tolerance: ${res.tolerance_pct ?? tolerancePct}%`
        : `${res.reason || 'Execution failed on one or more platforms.'} · Variance: N/A · Absolute Δ: N/A`,
      lastRunTime: timeStr,
      modelPair: `${sourcePlatform.toUpperCase()} ↔ ${targetPlatform.toUpperCase()}`,
      diagnostics: res.reason || (isPass ? 'Execution values match within configured tolerance bounds.' : 'Values exceed tolerance threshold.'),
      verdict: res.verdict,
    };
  }, [currentResult, history, selectedMetric, sourcePlatform, targetPlatform, tolerancePct]);

  const [accessValidationResult, setAccessValidationResult] = useState(null);

  const accessStatus = useMemo(() => {
    if (accessValidationResult?.verification_status === 'PASSED') {
      return 'PASSED';
    }
    if (
      accessValidationResult?.verification_status === 'ACTION_REQUIRED' ||
      (accessValidationResult?.status === 'translated' && accessValidationResult?.verification_status !== 'FAILED')
    ) {
      return 'TRANSLATED';
    }
    if (accessValidationResult?.verification_status === 'FAILED' || accessValidationResult?.status === 'not translated') {
      return 'FAILED';
    }
    return 'NOT_CHECKED';
  }, [accessValidationResult]);

  const accessDetails = useMemo(() => {
    if (accessValidationResult) {
      const isVerified = accessValidationResult.verification_status === 'PASSED';
      const isTranslatedOnly = !isVerified && accessValidationResult.status === 'translated';
      const role = accessValidationResult.verification?.policy_comparison?.source_role || 'TMDL Role';
      if (isVerified) {
        return {
          title: `Row-level security verified (${role})`,
          detail: `All 4 checks passed on Snowflake ROW ACCESS POLICY under ${accessValidationResult.verification?.identity_context || 'CURRENT_USER()'}`,
        };
      }
      if (isTranslatedOnly) {
        return {
          title: `Row-level security translated, not yet verified (${role})`,
          detail: 'DDL translated (2 of 4 checks passed); deploy the policy in Snowflake and supply a Test Identity to verify effective access.',
        };
      }
      return {
        title: `Row-level security rejected (${role})`,
        detail: accessValidationResult.reason || 'Translation failed.',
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
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            {/* 1. Project Selector */}
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <span style={{ fontSize: 12, color: 'var(--text-tertiary)', fontWeight: 600 }}>Project:</span>
              <select
                value={activeProjectId}
                onChange={(e) => handleProjectChange(e.target.value)}
                style={{
                  ...SELECT_STYLE,
                  width: 'auto',
                  minWidth: 220,
                  maxWidth: 280,
                  fontSize: 12,
                  fontWeight: 600,
                  border: !activeProjectId ? '1px solid #eab308' : undefined,
                }}
              >
                <option value="">-- Choose Project ({projects.length} available) --</option>
                {projects.map((p) => {
                  const pid = p.id || p.project_id || p.name;
                  return (
                    <option key={pid} value={pid}>
                      {p.name || pid} ({pid})
                    </option>
                  );
                })}
              </select>
            </div>

            {/* 2. Warehouse Filter Control */}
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

            {/* 3. Deployed Only Filter Toggle */}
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

            {/* 4. Model Selector Scoped to Selected Project */}
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <span style={{ fontSize: 12, color: 'var(--text-tertiary)', fontWeight: 600 }}>Model:</span>
              <select
                value={selectedModelId}
                onChange={(e) => handleModelSelect(e.target.value)}
                disabled={!activeProjectId}
                style={{
                  ...SELECT_STYLE,
                  width: 'auto',
                  minWidth: 260,
                  maxWidth: 360,
                  fontSize: 12,
                  fontWeight: 600,
                  border: (!selectedModelId && activeProjectId) ? '1px solid #eab308' : undefined,
                }}
              >
                {!activeProjectId ? (
                  <option value="">-- Choose a Project first --</option>
                ) : filteredProjectModels.length === 0 ? (
                  <option value="">-- No matching models for {warehouseFilter} --</option>
                ) : (
                  <>
                    <option value="">-- Choose Semantic Model ({filteredProjectModels.length} candidates) --</option>
                    {filteredProjectModels.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.label}
                      </option>
                    ))}
                  </>
                )}
              </select>
            </div>
          </div>
        }
      />

      {/* ── PERSISTENT CONTEXT LINE ────────────────────────────────────── */}
      <div style={{
        display: 'flex',
        alignItems: 'center',
        gap: 12,
        padding: '8px 14px',
        background: 'var(--bg-surface)',
        borderRadius: 6,
        border: '1px solid var(--border-main)',
        fontSize: 12,
        color: 'var(--text-secondary)',
        flexWrap: 'wrap',
      }}>
        <span>
          <strong style={{ color: 'var(--text-tertiary)' }}>Project:</strong>{' '}
          <span style={{ color: 'var(--text-primary)', fontWeight: 600 }}>
            {selectedProject?.name || 'None selected'}
          </span>
        </span>
        <span style={{ color: 'var(--border-main)' }}>|</span>
        <span>
          <strong style={{ color: 'var(--text-tertiary)' }}>Project ID:</strong>{' '}
          <code style={{ fontSize: 11, background: 'var(--bg-surface-raised)', padding: '2px 6px', borderRadius: 4, color: 'var(--accent-blue)' }}>
            {activeProjectId || 'None'}
          </code>
        </span>
        <span style={{ color: 'var(--border-main)' }}>|</span>
        <span>
          <strong style={{ color: 'var(--text-tertiary)' }}>Warehouse:</strong>{' '}
          <span style={{
            fontWeight: 700,
            color: targetPlatform === 'DATABRICKS' ? '#FF3621' : '#29B5E8',
          }}>
            {targetPlatform === 'DATABRICKS' ? '🧱 Databricks' : '❄️ Snowflake'}
          </span>
        </span>
        <span style={{ color: 'var(--border-main)' }}>|</span>
        <span>
          <strong style={{ color: 'var(--text-tertiary)' }}>Model:</strong>{' '}
          <span style={{ color: 'var(--text-primary)', fontWeight: 600 }}>
            {selectedModelObj?.label || (selectedModelId || 'No model selected')}
          </span>
        </span>
      </div>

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
            key={activeProjectId}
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
            key={activeProjectId}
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
            key={activeProjectId}
            projectId={activeProjectId}
            selectedMetric={selectedMetric}
            projectMetrics={projectMetrics}
            projectDimensions={projectDimensions}
            targetView={effectiveTargetView}
            targetPlatform={targetPlatform}
            readiness={readiness}
          />
        )}

        {activeTab === 'time_window' && (
          <TimeWindowParityTab
            key={activeProjectId}
            projectId={activeProjectId}
            projectMetrics={projectMetrics}
            projectDimensions={projectDimensions}
            targetView={effectiveTargetView}
            targetPlatform={targetPlatform}
            readiness={readiness}
          />
        )}

        {activeTab === 'quality_linter' && (
          <QualityLinterTab key={activeProjectId} projectId={activeProjectId} readiness={readiness} />
        )}

        {activeTab === 'access_policy' && (
          <AccessPolicyTab
            key={activeProjectId}
            projectId={activeProjectId}
            targetPlatform={targetPlatform}
            readiness={readiness}
            projectMetrics={projectMetrics}
            projectDimensions={projectDimensions}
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
          activeTab={activeTab}
          targetView={effectiveTargetView}
          readiness={readiness}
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
