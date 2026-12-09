import React, { useState } from 'react';
import { useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  CheckCircle2, XCircle, AlertCircle, Clock, Database,
  Code, Copy, ChevronDown, ChevronRight, Sparkles, Check,
  Layers, ArrowRight, Shield, AlertTriangle, ExternalLink
} from 'lucide-react';
import { authFetch } from '../../../utils/api';

const BADGE_STYLES = {
  PASS: {
    bg: 'rgba(16, 185, 129, 0.10)',
    border: 'rgba(16, 185, 129, 0.30)',
    color: '#10B981',
    icon: CheckCircle2,
    label: 'PASS',
  },
  FAIL: {
    bg: 'rgba(239, 68, 68, 0.10)',
    border: 'rgba(239, 68, 68, 0.30)',
    color: '#EF4444',
    icon: XCircle,
    label: 'FAIL',
  },
  NOT_COMPARABLE: {
    bg: 'rgba(245, 158, 11, 0.10)',
    border: 'rgba(245, 158, 11, 0.30)',
    color: '#F59E0B',
    icon: AlertCircle,
    label: 'NOT COMPARABLE',
  },
};

export default function MetricComparisonResults({ result, running, error, projectId }) {
  const navigate = useNavigate();
  const [detailTab, setDetailTab] = useState('execution'); // 'execution' | 'dax' | 'sql' | 'data' | 'logs' | 'genie'
  const [copiedQuery, setCopiedQuery] = useState(null);
  const [publishing, setPublishing] = useState(false);
  const [publishStatus, setPublishStatus] = useState(null);
  const [evaluating, setEvaluating] = useState(false);
  const [evaluationResult, setEvaluationResult] = useState(null);

  // Dynamic Genie Space Discovery & Connection Status
  const [genieSpaces, setGenieSpaces] = useState([]);
  const [selectedSpaceId, setSelectedSpaceId] = useState('');
  const [customSpaceId, setCustomSpaceId] = useState('');
  const [loadingSpaces, setLoadingSpaces] = useState(false);
  const [genieConnStatus, setGenieConnStatus] = useState(null);

  const targetPlatform = String(result?.target?.platform || result?.target_platform || '').toUpperCase();
  const isDatabricks = targetPlatform === 'DATABRICKS';

  // Load actual Genie Spaces & Connection Status from workspace
  useEffect(() => {
    if (isDatabricks && (projectId || result)) {
      setLoadingSpaces(true);
      const q = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
      authFetch(`/api/genie/status${q}`)
        .then((r) => r.json())
        .then((data) => {
          setGenieConnStatus(data);
          const spaces = data.spaces || [];
          setGenieSpaces(spaces);
          if (spaces.length > 0 && !selectedSpaceId) {
            setSelectedSpaceId(spaces[0].space_id || spaces[0].id || '');
          }
        })
        .catch((err) => {
          console.warn('Could not check Genie status', err);
          setGenieConnStatus({ status: 'error', error: String(err) });
        })
        .finally(() => setLoadingSpaces(false));
    }
  }, [isDatabricks, projectId, result]);

  const handleCopy = (text, key) => {
    if (!text) return;
    navigator.clipboard.writeText(text);
    setCopiedQuery(key);
    setTimeout(() => setCopiedQuery(null), 2000);
  };

  const handlePublishGenie = async () => {
    if (!result) return;
    const finalSpaceId = (selectedSpaceId === '__custom__' ? customSpaceId : selectedSpaceId).trim();
    if (!finalSpaceId) {
      setPublishStatus({ type: 'error', msg: 'Please select or enter a valid Genie Space ID.' });
      return;
    }

    setPublishing(true);
    setPublishStatus(null);
    try {
      const res = await authFetch('/api/genie/publish', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          space_id: finalSpaceId,
          project_id: projectId || undefined,
          pairs: [
            {
              question: `What is the ${result.metric_name}?`,
              expected_sql: result.target?.query || `SELECT MEASURE(${result.metric_name})`,
            },
          ],
        }),
      });
      const data = await res.json();
      if (res.ok) {
        setPublishStatus({
          type: 'success',
          msg: `Successfully published verified benchmark question to Genie Space '${finalSpaceId}'.`,
        });
      } else {
        setPublishStatus({ type: 'error', msg: data.detail || 'Genie benchmark publishing failed.' });
      }
    } catch (e) {
      setPublishStatus({ type: 'error', msg: String(e) });
    } finally {
      setPublishing(false);
    }
  };

  const handleEvaluateGenie = async () => {
    if (!result) return;
    const finalSpaceId = (selectedSpaceId === '__custom__' ? customSpaceId : selectedSpaceId).trim();
    if (!finalSpaceId) {
      setPublishStatus({ type: 'error', msg: 'Please select or enter a valid Genie Space ID.' });
      return;
    }

    setEvaluating(true);
    setPublishStatus(null);
    setEvaluationResult(null);
    try {
      const res = await authFetch('/api/genie/evaluate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          space_id: finalSpaceId,
          project_id: projectId || undefined,
          run_id: result.run_id || result.id || undefined,
          benchmarks: [
            {
              question: `What is the ${result.metric_name}?`,
              expected_sql: targetObj?.query || `SELECT MEASURE(${result.metric_name})`,
            },
          ],
          timeout_seconds: 60,
        }),
      });
      const data = await res.json();
      if (res.ok) {
        setEvaluationResult(data);
        const scoreVal = Number(data.accuracy_score || 0);
        const formattedScore = scoreVal <= 1.0 ? (scoreVal * 100).toFixed(1) : scoreVal.toFixed(1);
        setPublishStatus({
          type: 'success',
          msg: `Genie evaluation completed. Accuracy score: ${formattedScore}%.`,
        });
      } else {
        setPublishStatus({ type: 'error', msg: data.detail || 'Genie evaluation failed.' });
      }
    } catch (e) {
      setPublishStatus({ type: 'error', msg: String(e) });
    } finally {
      setEvaluating(false);
    }
  };

  // State: Loading / Running
  if (running) {
    return (
      <div style={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '64px 24px',
        background: 'var(--bg-surface)',
        borderRadius: 8,
        border: '1px solid var(--border-main)',
        minHeight: 320,
      }}>
        <Clock size={28} className="animate-spin" style={{ color: 'var(--accent-blue)', marginBottom: 14 }} />
        <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--text-primary)' }}>
          Executing Source DAX &amp; Target SQL Concurrently…
        </div>
        <div style={{ fontSize: 11.5, color: 'var(--text-secondary)', marginTop: 4 }}>
          Evaluating Decimal-safe numeric precision and parity against configured tolerance.
        </div>
      </div>
    );
  }

  // State: Top-level error
  if (error && !result) {
    return (
      <div style={{
        padding: 24,
        background: 'rgba(239, 68, 68, 0.08)',
        borderRadius: 8,
        border: '1px solid rgba(239, 68, 68, 0.25)',
        color: '#EF4444',
      }}>
        <div style={{ fontSize: 13, fontWeight: 700, display: 'flex', alignItems: 'center', gap: 8 }}>
          <AlertCircle size={16} /> Comparison Execution Failed
        </div>
        <div style={{ fontSize: 12, marginTop: 6, color: 'var(--text-secondary)' }}>
          {error}
        </div>
      </div>
    );
  }

  // State A: Before Execution (Minimal, clean empty state)
  if (!result) {
    return (
      <div style={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '64px 24px',
        background: 'var(--bg-surface)',
        borderRadius: 8,
        border: '1px solid var(--border-main)',
        minHeight: 320,
        textAlign: 'center',
      }}>
        <div style={{
          width: 42,
          height: 42,
          borderRadius: '50%',
          background: 'var(--bg-surface-raised)',
          border: '1px solid var(--border-main)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          color: 'var(--text-tertiary)',
          marginBottom: 12,
        }}>
          <Layers size={20} />
        </div>
        <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--text-primary)' }}>
          No Active Comparison
        </div>
        <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginTop: 4, maxWidth: 380 }}>
          Configure your source and target metrics, then run a comparison to view reconciliation results.
        </div>
      </div>
    );
  }

  // State B: After Execution
  const verdict = result.verdict || (result.passed ? 'PASS' : 'FAIL');
  const badgeConfig = BADGE_STYLES[verdict] || BADGE_STYLES.NOT_COMPARABLE;
  const BadgeIcon = badgeConfig.icon;

  const sourceObj = result.source || {
    platform: result.source_platform || 'fabric',
    success: result.source_execution_status ? result.source_execution_status !== 'ERROR' : (result.source_value !== null),
    normalized_value: result.source_value,
    raw_value: result.source_value,
    execution_ms: result.source_execution_duration_ms || result.execution_ms,
    query: result.source_query || result.generated_dax,
    error: result.source_execution_status === 'ERROR' ? result.reason : null,
  };

  const targetObj = result.target || {
    platform: result.target_platform || 'snowflake',
    success: result.target_execution_status ? result.target_execution_status !== 'ERROR' : (result.target_value !== null),
    normalized_value: result.target_value,
    raw_value: result.target_value,
    execution_ms: result.target_execution_duration_ms || result.execution_ms,
    query: result.target_query || result.generated_sql,
    error: result.target_execution_status === 'ERROR' ? result.reason : null,
  };

  const sourceVal = sourceObj.normalized_value ?? sourceObj.value ?? sourceObj.raw_value ?? null;
  const targetVal = targetObj.normalized_value ?? targetObj.value ?? targetObj.raw_value ?? null;
  const absDiff = result.absolute_difference ?? result.absolute_variance;
  const variancePct = result.variance_pct ?? result.percentage_variance;
  const tolerancePct = result.tolerance_pct ?? result.tolerance_percentage;

  // Independent per-side execution status determination (never derived from overall verdict)
  const isSideSuccess = (obj, execStatus, resolvedVal) => {
    if (obj.error) return false;
    if (typeof obj.success === 'boolean') return obj.success;
    const st = String(obj.status || execStatus || '').toUpperCase();
    if (['SUCCESS', 'SUCCEEDED', 'PASSED', 'OK'].includes(st)) return true;
    if (st === 'DEPLOYED') return resolvedVal !== null || Boolean((obj.query || obj.query_text) && !obj.error);
    if (['BLOCKED', 'FAILED', 'ERROR', 'NOT_EXECUTED', 'NOT_DEPLOYED', 'NOT_COMPARABLE'].includes(st)) return false;
    return resolvedVal !== null;
  };

  const sourceSucceeded = isSideSuccess(sourceObj, result.source_execution_status, sourceVal);
  const targetSucceeded = isSideSuccess(targetObj, result.target_execution_status, targetVal);

  const isSourceBlocked = !sourceSucceeded && (
    String(sourceObj.status || result.source_execution_status || '').toUpperCase() === 'BLOCKED' ||
    String(sourceObj.error || '').toLowerCase().includes('deployment gate') ||
    String(result.reason || '').toLowerCase().includes('deployment gate') ||
    String(result.reason || '').toLowerCase().includes('extracted from pbix')
  );

  const sourceStatusLabel = sourceSucceeded
    ? 'SUCCESS'
    : (isSourceBlocked ? 'BLOCKED' : 'FAILED');

  const sourceBadgeStyle = sourceSucceeded
    ? { bg: 'rgba(16, 185, 129, 0.1)', color: '#10B981' }
    : (isSourceBlocked ? { bg: 'rgba(245, 158, 11, 0.1)', color: '#F59E0B' } : { bg: 'rgba(239, 68, 68, 0.1)', color: '#EF4444' });

  const targetStatusCode = String(targetObj.status || result.target_execution_status || '').toUpperCase();
  const targetNotExecuted = !targetSucceeded && (
    targetStatusCode === 'NOT_EXECUTED' ||
    targetStatusCode === 'NOT_DEPLOYED' ||
    (!targetObj.query && !targetObj.query_text && !targetObj.error)
  );
  const targetBlocked = !targetSucceeded && targetStatusCode === 'BLOCKED';

  const targetStatusLabel = targetSucceeded
    ? 'SUCCESS'
    : (targetBlocked ? 'BLOCKED' : (targetNotExecuted ? 'NOT EXECUTED' : 'FAILED'));

  const targetBadgeStyle = targetSucceeded
    ? { bg: 'rgba(16, 185, 129, 0.1)', color: '#10B981' }
    : ((targetBlocked || targetNotExecuted) ? { bg: 'rgba(245, 158, 11, 0.1)', color: '#F59E0B' } : { bg: 'rgba(239, 68, 68, 0.1)', color: '#EF4444' });

  const isBlocked = isSourceBlocked || targetBlocked;
  const sourceLabel = sourceObj.platform === 'power_bi' ? 'Power BI' : (sourceObj.platform === 'pbi_desktop' ? 'PBI Desktop' : 'Fabric');
  const targetLabel = targetObj.platform || 'Snowflake';
  const runId = result.run_id || result.id || null;
  const executedRaw = result.executed_at || result.created_at || (result.timestamp ? result.timestamp * 1000 : null);
  const executedLabel = executedRaw ? new Date(executedRaw).toLocaleString() : null;
  const hasNumericComparison = verdict !== 'NOT_COMPARABLE' && sourceSucceeded && targetSucceeded;
  const absDisplay = hasNumericComparison && absDiff !== null && absDiff !== undefined ? Number(absDiff).toFixed(4) : 'N/A';
  const varDisplay = hasNumericComparison && variancePct !== null && variancePct !== undefined ? `${Number(variancePct).toFixed(4)}%` : 'N/A';
  const tolDisplay = `${tolerancePct !== undefined && tolerancePct !== null ? tolerancePct : '0.01'}%`;
  const sourceRowsList = Array.isArray(sourceObj.rows) && sourceObj.rows.length > 0
    ? sourceObj.rows
    : (sourceSucceeded && sourceObj.raw_value !== null && sourceObj.raw_value !== undefined ? [{ Value: sourceObj.raw_value }] : []);
  const targetRowsList = Array.isArray(targetObj.rows) && targetObj.rows.length > 0
    ? targetObj.rows
    : (targetSucceeded && targetObj.raw_value !== null && targetObj.raw_value !== undefined ? [{ [result.metric_name || 'Value']: targetObj.raw_value }] : []);
  const totalDataRows = Math.max(sourceRowsList.length, targetRowsList.length);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* ── 0. RESULT HEADER (RUN ID + TIMESTAMP + STATUS) ───────────── */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <BadgeIcon size={18} style={{ color: badgeConfig.color, flexShrink: 0 }} />
          <div>
            <div style={{ fontSize: 13.5, fontWeight: 700, color: 'var(--text-primary)' }}>
              Metric Comparison Result
            </div>
            <div style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>
              {result.metric_name} &middot; {sourceLabel} (DAX) vs {targetLabel} (SQL)
            </div>
          </div>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
          <div style={{ textAlign: 'right', fontSize: 11, color: 'var(--text-tertiary)' }}>
            {runId && (
              <div style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                <span>Run ID: <code style={{ color: 'var(--text-secondary)' }}>{runId}</code></span>
                <button
                  type="button"
                  title="Copy Run ID"
                  onClick={() => handleCopy(String(runId), 'run_id')}
                  style={{ background: 'transparent', border: 'none', padding: 0, cursor: 'pointer', color: copiedQuery === 'run_id' ? '#10B981' : 'var(--text-tertiary)', display: 'inline-flex' }}
                >
                  {copiedQuery === 'run_id' ? <Check size={11} /> : <Copy size={11} />}
                </button>
              </div>
            )}
            {executedLabel && <div>Executed: {executedLabel}</div>}
          </div>
          {result.mock_mode && (
            <span style={{
              fontSize: 10.5, fontWeight: 600, padding: '2px 8px', borderRadius: 4,
              background: 'rgba(99, 102, 241, 0.15)', color: '#818CF8', border: '1px solid rgba(99, 102, 241, 0.3)',
            }}>
              MOCK MODE
            </span>
          )}
          <span style={{
            fontSize: 11, fontWeight: 700, padding: '3px 9px', borderRadius: 5,
            background: badgeConfig.bg, color: badgeConfig.color, border: `1px solid ${badgeConfig.border}`,
          }}>
            {sourceSucceeded && targetSucceeded ? 'SUCCESS' : badgeConfig.label}
          </span>
        </div>
      </div>

      {/* ── 1. OVERALL COMPARISON VERDICT BANNER ─────────────────────── */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: 12,
          padding: '12px 16px',
          borderRadius: 8,
          background: badgeConfig.bg,
          border: `1px solid ${badgeConfig.border}`,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <BadgeIcon size={20} style={{ color: badgeConfig.color, flexShrink: 0 }} />
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <span style={{ fontSize: 14, fontWeight: 700, color: badgeConfig.color }}>
                {badgeConfig.label}
              </span>
              <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--text-primary)' }}>
                {result.metric_name}
              </span>
            </div>
            <div style={{ fontSize: 11.5, color: 'var(--text-secondary)', marginTop: 2 }}>
              {result.reason || (result.passed ? 'Source and target metrics match within configured tolerance.' : 'Discrepancy detected across platforms.')}
            </div>
          </div>
        </div>
        <span style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>
          Total Duration: {Math.round((result.execution_ms || (sourceObj.execution_ms || 0) + (targetObj.execution_ms || 0)) * 100) / 100}ms
        </span>
      </div>

      {/* ── 2. SIX-CARD SUMMARY ROW ──────────────────────────────────── */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(135px, 1fr))', gap: 10 }}>
        <div style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--bg-surface-raised)', border: '1px solid var(--border-main)' }}>
          <div style={{ fontSize: 10.5, color: 'var(--text-tertiary)', fontWeight: 600 }}>Source Value ({sourceLabel} / DAX)</div>
          <div style={{ fontSize: 18, fontWeight: 700, color: 'var(--text-primary)', fontFamily: 'monospace', marginTop: 4 }}>
            {sourceVal !== null && sourceVal !== undefined ? sourceVal : 'NULL'}
          </div>
        </div>
        <div style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--bg-surface-raised)', border: '1px solid var(--border-main)' }}>
          <div style={{ fontSize: 10.5, color: 'var(--text-tertiary)', fontWeight: 600 }}>Target Value ({targetLabel} / SQL)</div>
          <div style={{ fontSize: 18, fontWeight: 700, color: 'var(--text-primary)', fontFamily: 'monospace', marginTop: 4 }}>
            {targetVal !== null && targetVal !== undefined ? targetVal : 'NULL'}
          </div>
        </div>
        <div style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--bg-surface-raised)', border: '1px solid var(--border-main)' }}>
          <div style={{ fontSize: 10.5, color: 'var(--text-tertiary)', fontWeight: 600 }}>&Delta; Absolute &Delta;</div>
          <div style={{ fontSize: 18, fontWeight: 700, color: 'var(--text-primary)', fontFamily: 'monospace', marginTop: 4 }}>
            {absDisplay}
          </div>
        </div>
        <div style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--bg-surface-raised)', border: '1px solid var(--border-main)' }}>
          <div style={{ fontSize: 10.5, color: 'var(--text-tertiary)', fontWeight: 600 }}>Variance</div>
          <div style={{
            fontSize: 18, fontWeight: 700, fontFamily: 'monospace', marginTop: 4,
            color: !hasNumericComparison ? 'var(--text-tertiary)' : (result.passed ? '#10B981' : '#EF4444'),
          }}>
            {varDisplay}
          </div>
        </div>
        <div style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--bg-surface-raised)', border: '1px solid var(--border-main)' }}>
          <div style={{ fontSize: 10.5, color: 'var(--text-tertiary)', fontWeight: 600 }}>Tolerance</div>
          <div style={{ fontSize: 18, fontWeight: 700, color: 'var(--text-primary)', fontFamily: 'monospace', marginTop: 4 }}>
            {tolDisplay}
          </div>
        </div>
        <div style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--bg-surface-raised)', border: '1px solid var(--border-main)' }}>
          <div style={{ fontSize: 10.5, color: 'var(--text-tertiary)', fontWeight: 600 }}>Result</div>
          <div style={{ marginTop: 6 }}>
            <span style={{
              display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 11.5, fontWeight: 700,
              padding: '3px 9px', borderRadius: 5, background: badgeConfig.bg, color: badgeConfig.color, border: `1px solid ${badgeConfig.border}`,
            }}>
              <BadgeIcon size={13} /> {badgeConfig.label}
            </span>
          </div>
        </div>
      </div>

      {/* ── 3. DETAILED EXECUTION VIEW (5 TABS) ──────────────────────── */}
      <div style={{
        borderRadius: 8,
        border: '1px solid var(--border-main)',
        background: 'var(--bg-surface)',
        overflow: 'hidden',
      }}>
        <div style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          borderBottom: '1px solid var(--border-main)',
          padding: '0 12px',
          background: 'var(--bg-surface-raised)',
          overflowX: 'auto',
        }}>
          <div style={{ display: 'flex', gap: 18 }}>
            {[
              { id: 'execution', label: 'Execution Details' },
              { id: 'dax', label: 'Query (DAX)' },
              { id: 'sql', label: 'Query (SQL)' },
              { id: 'data', label: `Result Data (${totalDataRows})` },
              { id: 'logs', label: 'Logs' },
            ].map((t) => (
              <button
                key={t.id}
                type="button"
                onClick={() => setDetailTab(t.id)}
                style={{
                  padding: '10px 0',
                  background: 'transparent',
                  border: 'none',
                  borderBottom: `2px solid ${detailTab === t.id ? 'var(--accent-blue)' : 'transparent'}`,
                  color: detailTab === t.id ? 'var(--text-primary)' : 'var(--text-secondary)',
                  fontSize: 12,
                  fontWeight: detailTab === t.id ? 700 : 500,
                  cursor: 'pointer',
                  whiteSpace: 'nowrap',
                }}
              >
                {t.label}
              </button>
            ))}
            {isDatabricks && (
              <button
                type="button"
                onClick={() => setDetailTab('genie')}
                style={{
                  padding: '10px 0',
                  background: 'transparent',
                  border: 'none',
                  borderBottom: `2px solid ${detailTab === 'genie' ? 'var(--accent-blue)' : 'transparent'}`,
                  color: detailTab === 'genie' ? 'var(--text-primary)' : 'var(--text-secondary)',
                  fontSize: 12,
                  fontWeight: detailTab === 'genie' ? 700 : 500,
                  cursor: 'pointer',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 5,
                  whiteSpace: 'nowrap',
                }}
              >
                <Sparkles size={12} style={{ color: 'var(--accent-blue)' }} /> Genie Space Integration
              </button>
            )}
          </div>
        </div>

        {/* Tab 1: Execution Details */}
        {detailTab === 'execution' && (
          <div style={{ padding: 14, display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
            <div style={{ padding: 12, borderRadius: 8, background: 'var(--bg-surface-raised)', border: '1px solid var(--border-main)' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-primary)' }}>
                  Source ({sourceLabel} / DAX)
                </span>
                <span style={{ fontSize: 10.5, fontWeight: 700, padding: '2px 7px', borderRadius: 4, background: sourceBadgeStyle.bg, color: sourceBadgeStyle.color }}>
                  {sourceStatusLabel}
                </span>
              </div>
              <div style={{ fontSize: 11.5, color: 'var(--text-secondary)', lineHeight: 1.7 }}>
                <div>&bull; Execution Time: <code>{sourceObj.execution_ms || 0}ms</code></div>
                <div>&bull; Rows Returned: <code>{sourceRowsList.length}</code></div>
                <div>&bull; Raw Value: <code>{String(sourceObj.raw_value ?? 'NULL')}</code></div>
                <div>&bull; Status: <code>{sourceStatusLabel}</code></div>
              </div>
              {sourceObj.error && (
                <div style={{ marginTop: 8, padding: '6px 8px', borderRadius: 4, background: isBlocked ? 'rgba(245, 158, 11, 0.1)' : 'rgba(239, 68, 68, 0.1)', color: isBlocked ? '#F59E0B' : '#EF4444', fontSize: 11 }}>
                  {sourceObj.error}
                </div>
              )}
            </div>

            <div style={{ padding: 12, borderRadius: 8, background: 'var(--bg-surface-raised)', border: '1px solid var(--border-main)' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-primary)' }}>
                  Target ({targetLabel} / SQL)
                </span>
                <span style={{ fontSize: 10.5, fontWeight: 700, padding: '2px 7px', borderRadius: 4, background: targetBadgeStyle.bg, color: targetBadgeStyle.color }}>
                  {targetStatusLabel}
                </span>
              </div>
              <div style={{ fontSize: 11.5, color: 'var(--text-secondary)', lineHeight: 1.7 }}>
                <div>&bull; Execution Time: <code>{targetObj.execution_ms || 0}ms</code></div>
                <div>&bull; Rows Returned: <code>{targetRowsList.length}</code></div>
                <div>&bull; Raw Value: <code>{String(targetObj.raw_value ?? 'NULL')}</code></div>
                <div>&bull; Status: <code>{targetStatusLabel}</code></div>
              </div>
              {targetObj.error && (
                <div style={{ marginTop: 8, padding: '6px 8px', borderRadius: 4, background: 'rgba(239, 68, 68, 0.1)', color: '#EF4444', fontSize: 11 }}>
                  {targetObj.error}
                </div>
              )}
            </div>
          </div>
        )}

        {/* Tab 2: Query (DAX) */}
        {detailTab === 'dax' && (
          <div style={{ padding: 14 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
              <span style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-secondary)' }}>
                Source DAX Query ({sourceObj.platform || sourceLabel})
              </span>
              <button
                type="button"
                onClick={() => handleCopy(sourceObj.query || sourceObj.query_text, 'src')}
                style={{
                  display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11,
                  background: 'transparent', border: 'none',
                  color: copiedQuery === 'src' ? '#10B981' : 'var(--text-tertiary)', cursor: 'pointer',
                }}
              >
                {copiedQuery === 'src' ? <Check size={11} /> : <Copy size={11} />}
                {copiedQuery === 'src' ? 'Copied' : 'Copy Query'}
              </button>
            </div>
            <pre style={{
              margin: 0, padding: '10px 12px', borderRadius: 6, background: 'var(--bg-surface-raised)',
              border: '1px solid var(--border-main)', fontSize: 11.5, fontFamily: 'monospace', overflowX: 'auto', color: 'var(--text-primary)',
            }}>
              {sourceObj.query || sourceObj.query_text || '-- No DAX query generated'}
            </pre>
          </div>
        )}

        {/* Tab 3: Query (SQL) */}
        {detailTab === 'sql' && (
          <div style={{ padding: 14 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
              <span style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-secondary)' }}>
                Target Warehouse Query ({targetObj.platform || targetLabel})
              </span>
              <button
                type="button"
                onClick={() => handleCopy(targetObj.query || targetObj.query_text, 'tgt')}
                style={{
                  display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11,
                  background: 'transparent', border: 'none',
                  color: copiedQuery === 'tgt' ? '#10B981' : 'var(--text-tertiary)', cursor: 'pointer',
                }}
              >
                {copiedQuery === 'tgt' ? <Check size={11} /> : <Copy size={11} />}
                {copiedQuery === 'tgt' ? 'Copied' : 'Copy Query'}
              </button>
            </div>
            <pre style={{
              margin: 0, padding: '10px 12px', borderRadius: 6, background: 'var(--bg-surface-raised)',
              border: '1px solid var(--border-main)', fontSize: 11.5, fontFamily: 'monospace', overflowX: 'auto', color: 'var(--text-primary)',
            }}>
              {targetObj.query || targetObj.query_text || '-- No SQL query generated'}
            </pre>
          </div>
        )}

        {/* Tab 4: Result Data */}
        {detailTab === 'data' && (
          <div style={{ padding: 14, display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
            <div>
              <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-secondary)', marginBottom: 6 }}>
                Source Rows ({sourceRowsList.length})
              </div>
              <pre style={{
                margin: 0, padding: '10px 12px', borderRadius: 6, background: 'var(--bg-surface-raised)',
                border: '1px solid var(--border-main)', fontSize: 11, fontFamily: 'monospace', overflowX: 'auto', color: 'var(--text-primary)',
              }}>
                {sourceRowsList.length > 0 ? JSON.stringify(sourceRowsList, null, 2) : 'No rows returned'}
              </pre>
            </div>
            <div>
              <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-secondary)', marginBottom: 6 }}>
                Target Rows ({targetRowsList.length})
              </div>
              <pre style={{
                margin: 0, padding: '10px 12px', borderRadius: 6, background: 'var(--bg-surface-raised)',
                border: '1px solid var(--border-main)', fontSize: 11, fontFamily: 'monospace', overflowX: 'auto', color: 'var(--text-primary)',
              }}>
                {targetRowsList.length > 0 ? JSON.stringify(targetRowsList, null, 2) : 'No rows returned'}
              </pre>
            </div>
          </div>
        )}

        {/* Tab 5: Logs */}
        {detailTab === 'logs' && (
          <div style={{ padding: 14, display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-primary)' }}>
              Reconciliation Formula, Normalization Rules &amp; Execution Logs
            </div>
            <div style={{ fontSize: 11.5, color: 'var(--text-secondary)', lineHeight: 1.6 }}>
              <div>&bull; <strong>Decimal Normalization:</strong> Numeric values are rounded using Decimal-safe <code>ROUND(val, 4)</code>.</div>
              <div>&bull; <strong>NULL Policy ({result.null_policy || 'STRICT_NULL'}):</strong> {result.null_policy === 'NULL_EQUALS_ZERO' ? 'Executed NULL values are converted to 0 via COALESCE(val, 0).' : 'Strict matching. If either side evaluates to NULL while the other is numeric, comparison fails.'}</div>
              <div>&bull; <strong>Variance Calculation:</strong> <code>Variance % = (|Source - Target| / |Source|) &times; 100</code></div>
              <div>&bull; <strong>Tolerance Condition:</strong> <code>Variance % &le; {tolDisplay} &rarr; {verdict}</code></div>
            </div>

            {hasNumericComparison && sourceVal !== null && targetVal !== null && (
              <div style={{
                marginTop: 4, padding: '8px 12px', borderRadius: 6, background: 'var(--bg-surface-raised)',
                fontFamily: 'monospace', fontSize: 11.5, color: 'var(--text-primary)',
              }}>
                |{sourceVal} - {targetVal}| / |{sourceVal}| &times; 100 = {varDisplay} {result.passed ? '<=' : '>'} {tolDisplay} ({verdict})
              </div>
            )}
            {(sourceObj.error || targetObj.error) && (
              <div style={{ padding: '8px 12px', borderRadius: 6, background: 'rgba(239, 68, 68, 0.08)', border: '1px solid rgba(239, 68, 68, 0.25)', fontSize: 11, color: '#EF4444' }}>
                {sourceObj.error && <div><strong>Source Error:</strong> {sourceObj.error}</div>}
                {targetObj.error && <div><strong>Target Error:</strong> {targetObj.error}</div>}
              </div>
            )}
          </div>
        )}

        {/* Tab 3: Databricks Genie Space Benchmark */}
        {detailTab === 'genie' && (
          <div style={{ padding: 14, display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
              <div>
                <div style={{ fontSize: 12.5, fontWeight: 700, color: 'var(--text-primary)' }}>
                  Publish Verified Benchmark to Databricks Genie Space
                </div>
                <div style={{ fontSize: 11.5, color: 'var(--text-secondary)', marginTop: 2 }}>
                  Register this verified question-SQL pair as a benchmark in a Databricks Genie Space for automated accuracy testing.
                </div>
              </div>

              {/* Databricks Connection Status Indicator */}
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                {loadingSpaces ? (
                  <span style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>Checking connection…</span>
                ) : genieConnStatus?.status === 'connected' ? (
                  <span style={{
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 5,
                    fontSize: 10.5,
                    padding: '2px 8px',
                    borderRadius: 999,
                    background: 'rgba(16, 185, 129, 0.12)',
                    color: '#10B981',
                    border: '1px solid rgba(16, 185, 129, 0.25)',
                    fontWeight: 600,
                  }}>
                    <span style={{ width: 6, height: 6, borderRadius: '50%', background: '#10B981' }} />
                    Connected {genieConnStatus.host ? `(${genieConnStatus.host})` : ''}
                  </span>
                ) : genieConnStatus?.status === 'not_configured' ? (
                  <span style={{
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 5,
                    fontSize: 10.5,
                    padding: '2px 8px',
                    borderRadius: 999,
                    background: 'rgba(245, 158, 11, 0.12)',
                    color: '#f59e0b',
                    border: '1px solid rgba(245, 158, 11, 0.25)',
                    fontWeight: 600,
                  }}>
                    <span style={{ width: 6, height: 6, borderRadius: '50%', background: '#f59e0b' }} />
                    Not Configured
                  </span>
                ) : genieConnStatus?.status === 'error' ? (
                  <span style={{
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 5,
                    fontSize: 10.5,
                    padding: '2px 8px',
                    borderRadius: 999,
                    background: 'rgba(239, 68, 68, 0.12)',
                    color: '#ef4444',
                    border: '1px solid rgba(239, 68, 68, 0.25)',
                    fontWeight: 600,
                  }}>
                    <span style={{ width: 6, height: 6, borderRadius: '50%', background: '#ef4444' }} />
                    Connection Error
                  </span>
                ) : null}
              </div>
            </div>

            {/* If not configured, show guidance to Settings */}
            {genieConnStatus?.status === 'not_configured' && (
              <div style={{
                padding: '10px 12px',
                borderRadius: 6,
                background: 'rgba(245, 158, 11, 0.08)',
                border: '1px solid rgba(245, 158, 11, 0.25)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 12,
              }}>
                <div style={{ fontSize: 11, color: 'var(--text-secondary)' }}>
                  <strong style={{ color: '#f59e0b' }}>No Databricks Connection Linked:</strong> Reuses Databricks connection credentials already configured in SemaBridge Settings. Please configure Databricks under Settings &rarr; Connections.
                </div>
                <button
                  type="button"
                  onClick={() => navigate('/settings?tab=connections')}
                  style={{
                    padding: '5px 12px',
                    borderRadius: 6,
                    background: 'var(--accent-blue)',
                    color: '#fff',
                    border: 'none',
                    fontSize: 11,
                    fontWeight: 600,
                    cursor: 'pointer',
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 4,
                    whiteSpace: 'nowrap',
                  }}
                >
                  Open Settings <ExternalLink size={11} />
                </button>
              </div>
            )}

            {genieConnStatus?.status === 'error' && (
              <div style={{
                padding: '10px 12px',
                borderRadius: 6,
                background: 'rgba(239, 68, 68, 0.08)',
                border: '1px solid rgba(239, 68, 68, 0.25)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 12,
              }}>
                <div style={{ fontSize: 11, color: '#ef4444' }}>
                  <strong>Databricks Error:</strong> {genieConnStatus.error || 'Failed to authenticate with Databricks workspace.'}
                </div>
                <button
                  type="button"
                  onClick={() => navigate('/settings?tab=connections')}
                  style={{
                    padding: '5px 12px',
                    borderRadius: 6,
                    background: 'var(--accent-blue)',
                    color: '#fff',
                    border: 'none',
                    fontSize: 11,
                    fontWeight: 600,
                    cursor: 'pointer',
                    whiteSpace: 'nowrap',
                  }}
                >
                  Check Settings
                </button>
              </div>
            )}

            {/* Target Genie Space Selector */}
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6, maxWidth: 460 }}>
              <label style={{ fontSize: 11, fontWeight: 700, textTransform: 'uppercase', color: 'var(--text-tertiary)' }}>
                Target Genie Space
              </label>
              {loadingSpaces ? (
                <div style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>Discovering Genie Spaces from Databricks…</div>
              ) : genieSpaces.length > 0 ? (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <select
                    value={selectedSpaceId}
                    onChange={(e) => setSelectedSpaceId(e.target.value)}
                    style={{
                      padding: '6px 10px',
                      borderRadius: 6,
                      background: 'var(--bg-surface-raised)',
                      border: '1px solid var(--border-main)',
                      color: 'var(--text-primary)',
                      fontSize: 12,
                    }}
                  >
                    {genieSpaces.map((s) => (
                      <option key={s.space_id || s.id} value={s.space_id || s.id}>
                        {s.name || s.title || s.space_id} ({s.space_id || s.id})
                      </option>
                    ))}
                    <option value="__custom__">&plus; Enter custom Space ID…</option>
                  </select>

                  {selectedSpaceId === '__custom__' && (
                    <input
                      type="text"
                      placeholder="e.g. 01ef871b933d1b74a1234567"
                      value={customSpaceId}
                      onChange={(e) => setCustomSpaceId(e.target.value)}
                      style={{
                        padding: '6px 10px',
                        borderRadius: 6,
                        background: 'var(--bg-surface-raised)',
                        border: '1px solid var(--border-main)',
                        color: 'var(--text-primary)',
                        fontSize: 12,
                      }}
                    />
                  )}
                </div>
              ) : (
                <input
                  type="text"
                  placeholder="e.g. 01ef871b933d1b74a1234567 or workspace-space"
                  value={selectedSpaceId}
                  onChange={(e) => setSelectedSpaceId(e.target.value)}
                  style={{
                    padding: '6px 10px',
                    borderRadius: 6,
                    background: 'var(--bg-surface-raised)',
                    border: '1px solid var(--border-main)',
                    color: 'var(--text-primary)',
                    fontSize: 12,
                  }}
                />
              )}
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginTop: 4, flexWrap: 'wrap' }}>
              <button
                type="button"
                onClick={handlePublishGenie}
                disabled={publishing || evaluating}
                style={{
                  padding: '7px 16px',
                  borderRadius: 6,
                  background: 'var(--accent-blue)',
                  color: '#fff',
                  border: 'none',
                  fontSize: 12,
                  fontWeight: 600,
                  cursor: (publishing || evaluating) ? 'not-allowed' : 'pointer',
                  opacity: (publishing || evaluating) ? 0.7 : 1,
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 6,
                }}
              >
                {publishing ? 'Publishing…' : 'Publish Benchmark Question'}
              </button>

              <button
                type="button"
                onClick={handleEvaluateGenie}
                disabled={publishing || evaluating}
                style={{
                  padding: '7px 16px',
                  borderRadius: 6,
                  background: 'var(--bg-surface-raised)',
                  color: 'var(--text-primary)',
                  border: '1px solid var(--border-main)',
                  fontSize: 12,
                  fontWeight: 600,
                  cursor: (publishing || evaluating) ? 'not-allowed' : 'pointer',
                  opacity: (publishing || evaluating) ? 0.7 : 1,
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 6,
                }}
              >
                <Sparkles size={13} style={{ color: '#FF3621' }} />
                {evaluating ? 'Evaluating in Genie…' : 'Run Genie Evaluation'}
              </button>
            </div>

            {publishStatus && (
              <div style={{
                marginTop: 6,
                padding: '8px 12px',
                borderRadius: 6,
                fontSize: 11.5,
                background: publishStatus.type === 'success' ? 'rgba(16, 185, 129, 0.1)' : 'rgba(239, 68, 68, 0.1)',
                color: publishStatus.type === 'success' ? '#10B981' : '#EF4444',
                border: `1px solid ${publishStatus.type === 'success' ? 'rgba(16, 185, 129, 0.3)' : 'rgba(239, 68, 68, 0.3)'}`,
              }}>
                {publishStatus.msg}
              </div>
            )}

            {/* Evaluation Results Scoreboard */}
            {evaluationResult && (
              <div style={{
                marginTop: 10,
                padding: 14,
                borderRadius: 8,
                background: 'var(--bg-surface-raised)',
                border: '1px solid var(--border-main)',
                display: 'flex',
                flexDirection: 'column',
                gap: 10,
              }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                  <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-primary)', display: 'flex', alignItems: 'center', gap: 6 }}>
                    <Shield size={14} style={{ color: '#10B981' }} /> Genie Benchmark Evaluation Outcome
                  </div>
                  <div style={{
                    fontSize: 11,
                    fontWeight: 700,
                    padding: '2px 8px',
                    borderRadius: 4,
                    background: (Number(evaluationResult.accuracy_score || 0) >= 80 || Number(evaluationResult.accuracy_score || 0) === 1.0) ? 'rgba(16, 185, 129, 0.15)' : 'rgba(239, 68, 68, 0.15)',
                    color: (Number(evaluationResult.accuracy_score || 0) >= 80 || Number(evaluationResult.accuracy_score || 0) === 1.0) ? '#10B981' : '#EF4444',
                  }}>
                    Accuracy: {Number(evaluationResult.accuracy_score || 0) <= 1.0 ? (Number(evaluationResult.accuracy_score || 0) * 100).toFixed(1) : Number(evaluationResult.accuracy_score || 0).toFixed(1)}%
                  </div>
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(130px, 1fr))', gap: 8, fontSize: 11 }}>
                  <div>
                    <span style={{ color: 'var(--text-tertiary)' }}>Total Benchmarks:</span>{' '}
                    <strong style={{ color: 'var(--text-primary)' }}>{evaluationResult.total_benchmarks}</strong>
                  </div>
                  <div>
                    <span style={{ color: 'var(--text-tertiary)' }}>Passed:</span>{' '}
                    <strong style={{ color: '#10B981' }}>{evaluationResult.passed_benchmarks}</strong>
                  </div>
                  <div>
                    <span style={{ color: 'var(--text-tertiary)' }}>Failed:</span>{' '}
                    <strong style={{ color: '#EF4444' }}>{evaluationResult.failed_benchmarks}</strong>
                  </div>
                  <div>
                    <span style={{ color: 'var(--text-tertiary)' }}>Duration:</span>{' '}
                    <strong style={{ color: 'var(--text-primary)' }}>{evaluationResult.duration_ms} ms</strong>
                  </div>
                </div>

                {Array.isArray(evaluationResult.results) && evaluationResult.results.length > 0 && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginTop: 4 }}>
                    {evaluationResult.results.map((r, i) => {
                      const v = (r.verdict || (r.passed || r.status === 'PASS' ? 'GOOD' : 'BAD')).toUpperCase();
                      const isGood = v === 'GOOD' || v === 'PASS';
                      const isNeedsReview = v === 'NEEDS_REVIEW' || v === 'REVIEW';
                      const badgeColor = isGood ? '#10B981' : isNeedsReview ? '#F59E0B' : '#EF4444';
                      const badgeBg = isGood ? 'rgba(16, 185, 129, 0.15)' : isNeedsReview ? 'rgba(245, 158, 11, 0.15)' : 'rgba(239, 68, 68, 0.15)';
                      const badgeLabel = isGood ? '✓ GOOD' : isNeedsReview ? '⚠ NEEDS REVIEW' : '✗ BAD';

                      return (
                        <div key={i} style={{
                          padding: 10,
                          borderRadius: 6,
                          background: 'var(--bg-surface)',
                          border: '1px solid var(--border-main)',
                          fontSize: 11.5,
                        }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
                            <span style={{ fontWeight: 600, color: 'var(--text-primary)' }}>{r.question}</span>
                            <span style={{
                              fontWeight: 700,
                              fontSize: 10.5,
                              padding: '2px 6px',
                              borderRadius: 4,
                              background: badgeBg,
                              color: badgeColor,
                            }}>
                              {badgeLabel}
                            </span>
                          </div>
                          {r.generated_sql && (
                          <div style={{ marginTop: 4 }}>
                            <div style={{ fontSize: 10, color: 'var(--text-tertiary)' }}>Genie Generated SQL:</div>
                            <pre style={{
                              margin: '2px 0 0',
                              padding: '6px 8px',
                              borderRadius: 4,
                              background: 'var(--bg-surface-raised)',
                              fontSize: 11,
                              fontFamily: 'monospace',
                              overflowX: 'auto',
                            }}>
                              {r.generated_sql}
                            </pre>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
                )}
              </div>
            )}
          </div>
        )}
      </div>

      {/* ── 4. COMPARISON RESULT TABLE ───────────────────────────────── */}
      <div style={{
        borderRadius: 8,
        border: '1px solid var(--border-main)',
        background: 'var(--bg-surface)',
        overflow: 'hidden',
      }}>
        <div style={{
          padding: '9px 14px',
          borderBottom: '1px solid var(--border-main)',
          background: 'var(--bg-surface-raised)',
          fontSize: 12,
          fontWeight: 700,
          color: 'var(--text-primary)',
        }}>
          Comparison Result
        </div>
        <div style={{ overflowX: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
            <thead>
              <tr style={{ borderBottom: '1px solid var(--border-main)', textAlign: 'left', color: 'var(--text-tertiary)', fontSize: 11 }}>
                <th style={{ padding: '8px 14px', fontWeight: 600 }}>Metric</th>
                <th style={{ padding: '8px 14px', fontWeight: 600 }}>Source Value</th>
                <th style={{ padding: '8px 14px', fontWeight: 600 }}>Target Value</th>
                <th style={{ padding: '8px 14px', fontWeight: 600 }}>Absolute &Delta;</th>
                <th style={{ padding: '8px 14px', fontWeight: 600 }}>Variance</th>
                <th style={{ padding: '8px 14px', fontWeight: 600 }}>Tolerance</th>
                <th style={{ padding: '8px 14px', fontWeight: 600 }}>Result</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td style={{ padding: '9px 14px', fontFamily: 'monospace', fontWeight: 700, color: 'var(--text-primary)' }}>
                  {result.metric_name}
                </td>
                <td style={{ padding: '9px 14px', fontFamily: 'monospace', color: 'var(--text-primary)' }}>
                  {sourceVal !== null && sourceVal !== undefined ? sourceVal : 'NULL'}
                </td>
                <td style={{ padding: '9px 14px', fontFamily: 'monospace', color: 'var(--text-primary)' }}>
                  {targetVal !== null && targetVal !== undefined ? targetVal : 'NULL'}
                </td>
                <td style={{ padding: '9px 14px', fontFamily: 'monospace', color: 'var(--text-primary)' }}>
                  {absDisplay}
                </td>
                <td style={{
                  padding: '9px 14px',
                  fontFamily: 'monospace',
                  fontWeight: 600,
                  color: !hasNumericComparison ? 'var(--text-tertiary)' : (result.passed ? '#10B981' : '#EF4444'),
                }}>
                  {varDisplay}
                </td>
                <td style={{ padding: '9px 14px', fontFamily: 'monospace', color: 'var(--text-secondary)' }}>
                  {tolDisplay}
                </td>
                <td style={{ padding: '9px 14px' }}>
                  <span style={{
                    display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11, fontWeight: 700,
                    padding: '2px 8px', borderRadius: 4, background: badgeConfig.bg, color: badgeConfig.color, border: `1px solid ${badgeConfig.border}`,
                  }}>
                    <BadgeIcon size={12} /> {badgeConfig.label}
                  </span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
