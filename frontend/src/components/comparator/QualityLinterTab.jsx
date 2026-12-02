import React, { useState, useMemo } from 'react';
import {
  Shield,
  RefreshCw,
  AlertTriangle,
  AlertCircle,
  CheckCircle2,
  Download,
  Search,
  Filter,
  X,
} from 'lucide-react';
import { BTN_PRIMARY, BTN_SECONDARY } from './comparatorUtils';
import { authFetch, safeJson } from '../../utils/api';

export default function QualityLinterTab({ projectId, readiness }) {
  const [running, setRunning] = useState(false);
  // Unified severity state driving donut, legend, tab buttons, and severity dropdown
  const [severityFilter, setSeverityFilter] = useState('ALL'); // 'ALL' | 'ERROR' | 'WARNING' | 'INFO' | 'PASS'
  const [searchTerm, setSearchTerm] = useState('');
  const [ruleFilter, setRuleFilter] = useState('ALL');
  const [objectTypeFilter, setObjectTypeFilter] = useState('ALL');
  const [report, setReport] = useState(null);
  const [lastRunTime, setLastRunTime] = useState(null);
  const [runId, setRunId] = useState(null);
  const [error, setError] = useState(null);
  const [expandedRows, setExpandedRows] = useState({});

  const handleRunLinter = async () => {
    setRunning(true);
    setError(null);
    try {
      const res = await authFetch('/api/governance/lint', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_id: projectId,
          steward_severity: 'WARNING',
        }),
      });

      const data = await safeJson(res);
      if (!res.ok) {
        throw new Error(data.detail || data.message || `Quality linter failed (${res.status})`);
      }
      setReport(data);
      const now = new Date();
      setLastRunTime(now.toLocaleString());
      const ts = now.toISOString().replace(/[-:T.]/g, '').slice(0, 14);
      setRunId(`QL-${ts}`);
    } catch (e) {
      setError(e.message || 'Linter execution failed.');
    } finally {
      setRunning(false);
    }
  };

  const issues = useMemo(() => report?.issues || [], [report]);
  const passedChecks = useMemo(() => report?.passed_checks || [], [report]);

  const errorIssues = useMemo(() => issues.filter(i => i.severity === 'ERROR' || i.severity === 'BREAKING'), [issues]);
  const warningIssues = useMemo(() => issues.filter(i => i.severity === 'WARNING' || i.severity === 'WARN'), [issues]);
  const infoIssues = useMemo(() => issues.filter(i => i.severity === 'INFO'), [issues]);

  const passedCount = report?.passed_count ?? passedChecks.length;
  const errorCount = report?.error_count ?? errorIssues.length;
  const warningCount = report?.warning_count ?? warningIssues.length;
  const infoCount = report?.info_count ?? infoIssues.length;
  const totalChecks = report?.total_checks ?? (passedCount + warningCount + errorCount + infoCount);
  const lintScore = report?.lint_score ?? (totalChecks > 0 ? Math.round((passedCount / totalChecks) * 1000) / 10 : 100);

  // Unified toggle handler for severity breakdown (legend and donut clicks)
  const toggleSeverity = (targetKey) => {
    setSeverityFilter(prev => (prev === targetKey ? 'ALL' : targetKey));
  };

  const handleClearAllFilters = () => {
    setSeverityFilter('ALL');
    setRuleFilter('ALL');
    setObjectTypeFilter('ALL');
    setSearchTerm('');
  };

  const hasActiveFilters = severityFilter !== 'ALL' || ruleFilter !== 'ALL' || objectTypeFilter !== 'ALL' || Boolean(searchTerm.trim());

  // Severity stats & percentages computed in one place
  const severityBreakdown = useMemo(() => {
    const total = totalChecks > 0 ? totalChecks : 1;
    return [
      {
        key: 'PASS',
        label: 'Passed',
        count: passedCount,
        pct: totalChecks > 0 ? Math.round((passedCount / total) * 100) : 0,
        color: '#22c55e',
        activeBg: 'rgba(34, 197, 94, 0.15)',
      },
      {
        key: 'WARNING',
        label: 'Warning',
        count: warningCount,
        pct: totalChecks > 0 ? Math.round((warningCount / total) * 100) : 0,
        color: '#eab308',
        activeBg: 'rgba(234, 179, 8, 0.15)',
      },
      {
        key: 'ERROR',
        label: 'Error',
        count: errorCount,
        pct: totalChecks > 0 ? Math.round((errorCount / total) * 100) : 0,
        color: '#ef4444',
        activeBg: 'rgba(239, 68, 68, 0.15)',
      },
      {
        key: 'INFO',
        label: 'Info',
        count: infoCount,
        pct: totalChecks > 0 ? Math.round((infoCount / total) * 100) : 0,
        color: '#38bdf8',
        activeBg: 'rgba(56, 189, 248, 0.15)',
      },
    ];
  }, [passedCount, warningCount, errorCount, infoCount, totalChecks]);

  // Distinct rule IDs and Object Types for dropdown filters
  const allRules = useMemo(() => {
    const s = new Set();
    issues.forEach(i => s.add(i.rule_code || i.rule_id));
    passedChecks.forEach(i => s.add(i.rule_code || i.rule_id));
    return Array.from(s).filter(Boolean).sort();
  }, [issues, passedChecks]);

  const allObjectTypes = useMemo(() => {
    const s = new Set();
    issues.forEach(i => s.add(i.object_type));
    passedChecks.forEach(i => s.add(i.object_type));
    return Array.from(s).filter(Boolean).sort();
  }, [issues, passedChecks]);

  // Determine base list based on severityFilter
  const baseList = useMemo(() => {
    if (severityFilter === 'PASS') return passedChecks;
    if (severityFilter === 'ERROR') return errorIssues;
    if (severityFilter === 'WARNING') return warningIssues;
    if (severityFilter === 'INFO') return infoIssues;
    return issues; // 'ALL' shows all findings/issues
  }, [severityFilter, issues, errorIssues, warningIssues, infoIssues, passedChecks]);

  // Combined filters: Severity, Rule, Object Type, and Search
  const filteredList = useMemo(() => {
    return baseList.filter(item => {
      const code = item.rule_code || item.rule_id;
      if (ruleFilter !== 'ALL' && code !== ruleFilter) return false;
      if (objectTypeFilter !== 'ALL' && item.object_type !== objectTypeFilter) return false;

      if (searchTerm.trim()) {
        const q = searchTerm.toLowerCase();
        const obj = (item.object_name || '').toLowerCase();
        const msg = (item.message || '').toLowerCase();
        const fix = (item.suggested_fix || item.remediation || '').toLowerCase();
        const rcode = (code || '').toLowerCase();
        if (!obj.includes(q) && !msg.includes(q) && !fix.includes(q) && !rcode.includes(q)) {
          return false;
        }
      }
      return true;
    });
  }, [baseList, ruleFilter, objectTypeFilter, searchTerm]);

  // Active filter description for empty state & CSV export
  const activeFilterDescription = useMemo(() => {
    const parts = [];
    if (severityFilter !== 'ALL') parts.push(`Severity: ${severityFilter}`);
    if (ruleFilter !== 'ALL') parts.push(`Rule: ${ruleFilter}`);
    if (objectTypeFilter !== 'ALL') parts.push(`Object Type: ${objectTypeFilter}`);
    if (searchTerm.trim()) parts.push(`Search: "${searchTerm.trim()}"`);
    return parts.length ? parts.join(', ') : 'None';
  }, [severityFilter, ruleFilter, objectTypeFilter, searchTerm]);

  // CSV Export with full run traceability + applied filter metadata
  const handleExportCSV = () => {
    if (!filteredList.length) return;
    const scopeLabel = report?.scope === 'project'
      ? `Project (${projectId || 'scoped'})`
      : 'Federated (All Server Projects)';
    const modelLabel = (report?.scoped_domains || []).join('; ') || readiness?.target?.semantic_view || 'N/A';
    const metadataHeader = [
      `# Quality Linter Findings Export`,
      `# Run ID: ${runId || 'N/A'}`,
      `# Project: ${projectId || 'project'}`,
      `# Model: ${modelLabel}`,
      `# Executed: ${lastRunTime || 'N/A'}`,
      `# Scope: ${scopeLabel}`,
      `# Exported: ${new Date().toLocaleString()}`,
      `# Applied Filters: ${activeFilterDescription}`,
      `# Matching Findings: ${filteredList.length}`,
      '#',
    ];
    const headers = ['#', 'Severity', 'Object Type', 'Object Name', 'Rule ID', 'Finding', 'Affected Objects', 'Suggested Fix'];
    const rows = filteredList.map((item, idx) => [
      idx + 1,
      item.severity,
      item.object_type,
      `"${(item.object_name || '').replace(/"/g, '""')}"`,
      item.rule_code || item.rule_id,
      `"${(item.message || '').replace(/"/g, '""')}"`,
      `"${(Array.isArray(item.affected_objects) ? item.affected_objects.join('; ') : '').replace(/"/g, '""')}"`,
      `"${(item.suggested_fix || item.remediation || '').replace(/"/g, '""')}"`,
    ]);
    const csvContent = 'data:text/csv;charset=utf-8,' + encodeURIComponent(
      [...metadataHeader, headers.join(','), ...rows.map(e => e.join(','))].join('\n')
    );
    const link = document.createElement('a');
    link.setAttribute('href', csvContent);
    const filterTag = severityFilter !== 'ALL' ? `_${severityFilter.toLowerCase()}` : '';
    link.setAttribute('download', `quality_linter_${projectId || 'project'}${filterTag}_${Date.now()}.csv`);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
  };

  // SVG Donut calculation
  const CIRCUMFERENCE = 2 * Math.PI * 52; // r = 52 -> C ≈ 326.726
  let cumulativeOffset = 0;
  const donutSlices = severityBreakdown.map(item => {
    const fraction = totalChecks > 0 ? (item.count / totalChecks) : 0;
    const strokeDash = fraction * CIRCUMFERENCE;
    const strokeOffset = -cumulativeOffset;
    cumulativeOffset += strokeDash;
    const isSelected = severityFilter === item.key;
    const isDimmed = severityFilter !== 'ALL' && !isSelected;
    return {
      ...item,
      strokeDash,
      strokeOffset,
      isSelected,
      isDimmed,
    };
  });

  // Center display state
  const activeSeverityObj = severityBreakdown.find(s => s.key === severityFilter);
  const centerCount = activeSeverityObj ? activeSeverityObj.count : totalChecks;
  const centerLabel = activeSeverityObj ? activeSeverityObj.label : 'Checks';
  const centerColor = activeSeverityObj ? activeSeverityObj.color : 'var(--text-primary)';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* Top Banner Card */}
      <div style={{
        padding: '14px 18px',
        borderRadius: 8,
        background: 'var(--bg-surface)',
        border: '1px solid var(--border-main)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        flexWrap: 'wrap',
        gap: 12,
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
          <div style={{
            width: 36,
            height: 36,
            borderRadius: '50%',
            background: 'rgba(34, 197, 94, 0.12)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
          }}>
            <CheckCircle2 size={20} style={{ color: '#22c55e' }} />
          </div>
          <div>
            <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--text-primary)' }}>
              Quality Linter – Model Static Analysis
            </div>
            <div style={{ fontSize: 11.5, color: 'var(--text-tertiary)', marginTop: 2 }}>
              Semantic model linting is a static analysis of the{' '}
              {readiness?.source?.source_type === 'fabric'
                ? 'synced Fabric semantic model metadata'
                : 'extracted PBIX metadata'}{' '}
              (DAX, measures, dimensions, relationships, etc.).
              It does not require a live Fabric/Power BI connection.
            </div>
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
          {runId && (
            <div style={{ textAlign: 'right', fontSize: 11, color: 'var(--text-tertiary)' }}>
              <div>Run ID: <span style={{ fontFamily: 'monospace', color: 'var(--text-secondary)' }}>{runId}</span></div>
              <div>Executed: {lastRunTime}</div>
              {report?.scope && (
                <div>
                  Scope:{' '}
                  <span style={{ color: 'var(--text-secondary)', fontWeight: 600 }}>
                    {report.scope === 'project'
                      ? `Project (${projectId || 'scoped'})`
                      : 'Federated (All Server Projects)'}
                  </span>
                </div>
              )}
            </div>
          )}
          <button
            type="button"
            onClick={handleRunLinter}
            disabled={running}
            style={BTN_PRIMARY}
          >
            {running ? <RefreshCw size={13} className="animate-spin" /> : <RefreshCw size={13} />}
            {running ? 'Running Linter…' : (report ? 'Run Linter Again' : 'Run Quality Linter')}
          </button>
        </div>
      </div>

      {error && (
        <div style={{ padding: '10px 14px', borderRadius: 6, background: 'rgba(239, 68, 68, 0.1)', border: '1px solid rgba(239, 68, 68, 0.3)', color: 'var(--color-error)', fontSize: 12 }}>
          {error}
        </div>
      )}

      {/* KPI Cards Row */}
      {report && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(130px, 1fr))', gap: 10 }}>
          <div style={KPI_CARD}>
            <div style={KPI_TITLE}>Total Checks</div>
            <div style={KPI_VALUE}>{totalChecks}</div>
          </div>
          <div style={KPI_CARD}>
            <div style={KPI_TITLE}>Passed Checks</div>
            <div style={{ ...KPI_VALUE, color: '#22c55e' }}>{passedCount}</div>
          </div>
          <div style={KPI_CARD}>
            <div style={KPI_TITLE}>Warnings</div>
            <div style={{ ...KPI_VALUE, color: '#eab308' }}>{warningCount}</div>
          </div>
          <div style={KPI_CARD}>
            <div style={KPI_TITLE}>Errors</div>
            <div style={{ ...KPI_VALUE, color: '#ef4444' }}>{errorCount}</div>
          </div>
          <div style={KPI_CARD}>
            <div style={KPI_TITLE}>Info</div>
            <div style={{ ...KPI_VALUE, color: '#38bdf8' }}>{infoCount}</div>
          </div>
          <div
            style={KPI_CARD}
            title={`Mean pass rate across ${(report.rule_breakdown || []).filter(r => r.included_in_score).length} active defect rule(s). Severity Breakdown shows per-check percentage (${passedCount}/${totalChecks}).`}
          >
            <div style={KPI_TITLE}>Rule Health Score</div>
            <div style={{ ...KPI_VALUE, color: 'var(--accent-blue, #38bdf8)' }}>{lintScore}%</div>
            <div style={{ fontSize: 10, color: 'var(--text-tertiary)', marginTop: 2 }}>
              Avg across {(report.rule_breakdown || []).filter(r => r.included_in_score).length || allRules.length} rules
            </div>
          </div>
          {report.generated_metrics_excluded > 0 && (
            <div style={KPI_CARD} title="Auto-generated warehouse metrics excluded from authored metric checks">
              <div style={KPI_TITLE}>Generated Excluded</div>
              <div style={{ ...KPI_VALUE, color: 'var(--text-tertiary)' }}>{report.generated_metrics_excluded}</div>
            </div>
          )}
          <div style={{ ...KPI_CARD, background: errorCount > 0 ? 'rgba(239, 68, 68, 0.1)' : (warningCount > 0 ? 'rgba(234, 179, 8, 0.1)' : 'rgba(34, 197, 94, 0.1)') }}>
            <div style={KPI_TITLE}>Status</div>
            <div style={{
              fontSize: 12,
              fontWeight: 700,
              color: errorCount > 0 ? '#ef4444' : (warningCount > 0 ? '#eab308' : '#22c55e'),
              marginTop: 4,
            }}>
              {errorCount > 0 ? '⚠ ERRORS FOUND' : (warningCount > 0 ? '⚠ WARNINGS FOUND' : '✔ ALL CHECKS PASSED')}
            </div>
          </div>
        </div>
      )}

      {/* Per-Rule Accounting Strip */}
      {report && Array.isArray(report.rule_breakdown) && report.rule_breakdown.length > 0 && (
        <div style={{
          padding: '8px 12px',
          borderRadius: 6,
          background: 'var(--bg-surface)',
          border: '1px solid var(--border-main)',
          display: 'flex',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: 8,
          fontSize: 11,
        }}>
          <span style={{ fontWeight: 700, color: 'var(--text-secondary)' }}>Rules Evaluated:</span>
          {report.rule_breakdown.map((rb) => {
            const color = !rb.included_in_score
              ? 'var(--text-tertiary)'
              : (rb.failed_objects > 0 ? '#eab308' : '#22c55e');
            const detail = !rb.included_in_score
              ? `excluded (${rb.failed_objects} unassigned)`
              : `${rb.passed_objects}/${rb.total_objects} (${rb.pass_rate_pct}%)`;
            return (
              <button
                key={rb.rule_code}
                type="button"
                onClick={() => setRuleFilter((prev) => (prev === rb.rule_code ? 'ALL' : rb.rule_code))}
                title={rb.exclusion_reason || `${rb.rule_code}: ${detail}`}
                style={{
                  padding: '2px 8px',
                  borderRadius: 4,
                  border: `1px solid ${ruleFilter === rb.rule_code ? 'var(--accent-blue)' : 'var(--border-main)'}`,
                  background: ruleFilter === rb.rule_code ? 'rgba(56, 189, 248, 0.12)' : 'var(--bg-app)',
                  color,
                  fontSize: 10.5,
                  fontFamily: 'monospace',
                  cursor: 'pointer',
                }}
              >
                {rb.rule_code}: {detail}
              </button>
            );
          })}
        </div>
      )}

      {/* Main Content Layout: Severity Breakdown Donut (Left) + Filtered Table (Right) */}
      {report && (
        <div style={{ display: 'grid', gridTemplateColumns: '260px 1fr', gap: 12, alignItems: 'start' }}>
          {/* Left Panel: Severity Breakdown Donut */}
          <div style={{
            padding: 16,
            borderRadius: 8,
            background: 'var(--bg-surface)',
            border: '1px solid var(--border-main)',
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            gap: 14,
          }}>
            <div style={{ fontSize: 12.5, fontWeight: 700, color: 'var(--text-primary)', alignSelf: 'flex-start' }}>
              Severity Breakdown
            </div>

            {/* SVG Donut Chart */}
            <div style={{ position: 'relative', width: 140, height: 140, margin: '8px 0' }}>
              <svg
                viewBox="0 0 140 140"
                style={{ width: '100%', height: '100%', transform: 'rotate(-90deg)' }}
                role="img"
                aria-label="Severity Breakdown Chart"
              >
                {/* Background track circle */}
                <circle
                  cx="70"
                  cy="70"
                  r="52"
                  fill="none"
                  stroke="rgba(255, 255, 255, 0.06)"
                  strokeWidth="16"
                />
                {/* Individual severity segments */}
                {donutSlices.map(slice => {
                  if (slice.count === 0 || slice.strokeDash <= 0) return null;
                  return (
                    <circle
                      key={slice.key}
                      cx="70"
                      cy="70"
                      r="52"
                      fill="none"
                      stroke={slice.color}
                      strokeWidth={slice.isSelected ? 20 : 15}
                      strokeDasharray={`${slice.strokeDash} ${CIRCUMFERENCE}`}
                      strokeDashoffset={slice.strokeOffset}
                      style={{
                        cursor: 'pointer',
                        transition: 'stroke-width 0.2s ease, opacity 0.2s ease',
                        opacity: slice.isDimmed ? 0.28 : 1,
                      }}
                      onClick={() => toggleSeverity(slice.key)}
                    >
                      <title>{`${slice.label}: ${slice.count} (${slice.pct}%) - Click to filter`}</title>
                    </circle>
                  );
                })}
              </svg>

              {/* Donut Center - Clickable to reset filter */}
              <button
                type="button"
                onClick={() => setSeverityFilter('ALL')}
                title={severityFilter !== 'ALL' ? 'Click to show all checks' : undefined}
                style={{
                  position: 'absolute',
                  top: '50%',
                  left: '50%',
                  transform: 'translate(-50%, -50%)',
                  width: 78,
                  height: 78,
                  borderRadius: '50%',
                  background: 'var(--bg-surface)',
                  border: severityFilter !== 'ALL' ? `1px dashed ${centerColor}` : 'none',
                  display: 'flex',
                  flexDirection: 'column',
                  alignItems: 'center',
                  justifyContent: 'center',
                  cursor: severityFilter !== 'ALL' ? 'pointer' : 'default',
                  padding: 0,
                  outline: 'none',
                }}
              >
                <span style={{ fontSize: 22, fontWeight: 800, color: centerColor, lineHeight: 1.1 }}>
                  {centerCount}
                </span>
                <span style={{ fontSize: 10, color: 'var(--text-tertiary)', marginTop: 2 }}>
                  {centerLabel}
                </span>
              </button>
            </div>

            {/* Donut Legend */}
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6, width: '100%', fontSize: 11.5 }}>
              {donutSlices.map(s => {
                const isSelected = severityFilter === s.key;
                const isDisabled = s.count === 0;
                const isDimmed = severityFilter !== 'ALL' && !isSelected;

                return (
                  <button
                    key={s.key}
                    type="button"
                    disabled={isDisabled}
                    onClick={() => toggleSeverity(s.key)}
                    title={
                      isDisabled
                        ? `No ${s.label.toLowerCase()} findings to filter`
                        : (isSelected ? `Click to clear ${s.label} filter` : `Click to filter by ${s.label}`)
                    }
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      padding: '6px 10px',
                      borderRadius: 6,
                      border: isSelected ? `1px solid ${s.color}` : '1px solid transparent',
                      background: isSelected ? s.activeBg : (isDimmed ? 'transparent' : 'rgba(255, 255, 255, 0.02)'),
                      opacity: isDisabled ? 0.35 : (isDimmed ? 0.35 : 1),
                      cursor: isDisabled ? 'not-allowed' : 'pointer',
                      transition: 'all 0.15s ease',
                      width: '100%',
                      textAlign: 'left',
                      outline: 'none',
                    }}
                  >
                    <span style={{ display: 'flex', alignItems: 'center', gap: 7, color: isSelected ? 'var(--text-primary)' : 'var(--text-secondary)', fontWeight: isSelected ? 600 : 400 }}>
                      <span style={{ width: 8, height: 8, borderRadius: '50%', background: s.color, flexShrink: 0 }} />
                      {s.label}
                    </span>
                    <span style={{ fontWeight: 600, color: isSelected ? s.color : 'var(--text-primary)', fontFamily: 'monospace' }}>
                      {s.count} ({s.pct}%)
                    </span>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Right Panel: Search, Filters, Tabs & Findings Table */}
          <div style={{
            background: 'var(--bg-surface)',
            borderRadius: 8,
            border: '1px solid var(--border-main)',
            overflow: 'hidden',
            display: 'flex',
            flexDirection: 'column',
          }}>
            {/* Search and Filters Bar */}
            <div style={{
              padding: '10px 14px',
              borderBottom: '1px solid var(--border-main)',
              display: 'flex',
              gap: 8,
              alignItems: 'center',
              flexWrap: 'wrap',
              background: 'var(--bg-surface-raised)',
            }}>
              {/* Search input */}
              <div style={{ position: 'relative', flex: '1 1 180px' }}>
                <Search size={13} style={{ position: 'absolute', left: 8, top: 9, color: 'var(--text-tertiary)' }} />
                <input
                  type="text"
                  placeholder="Search by measure, rule, or keyword…"
                  value={searchTerm}
                  onChange={(e) => setSearchTerm(e.target.value)}
                  style={{
                    width: '100%',
                    padding: '5px 8px 5px 26px',
                    borderRadius: 5,
                    border: '1px solid var(--border-main)',
                    background: 'var(--bg-surface)',
                    color: 'var(--text-primary)',
                    fontSize: 11.5,
                  }}
                />
              </div>

              {/* Severity Dropdown */}
              <select
                value={severityFilter}
                onChange={(e) => setSeverityFilter(e.target.value)}
                style={FILTER_SELECT}
              >
                <option value="ALL">Severity: All Findings</option>
                <option value="ERROR" disabled={errorCount === 0}>Severity: Error ({errorCount})</option>
                <option value="WARNING" disabled={warningCount === 0}>Severity: Warning ({warningCount})</option>
                <option value="INFO" disabled={infoCount === 0}>Severity: Info ({infoCount})</option>
                <option value="PASS" disabled={passedCount === 0}>Severity: Passed ({passedCount})</option>
              </select>

              {/* Rule Dropdown */}
              <select
                value={ruleFilter}
                onChange={(e) => setRuleFilter(e.target.value)}
                style={FILTER_SELECT}
              >
                <option value="ALL">Rule: All ({allRules.length})</option>
                {allRules.map(r => (
                  <option key={r} value={r}>{r}</option>
                ))}
              </select>

              {/* Object Type Dropdown */}
              <select
                value={objectTypeFilter}
                onChange={(e) => setObjectTypeFilter(e.target.value)}
                style={FILTER_SELECT}
              >
                <option value="ALL">Object Type: All ({allObjectTypes.length})</option>
                {allObjectTypes.map(t => (
                  <option key={t} value={t}>{t}</option>
                ))}
              </select>

              {/* Clear Filters Button */}
              {hasActiveFilters && (
                <button
                  type="button"
                  onClick={handleClearAllFilters}
                  style={{
                    ...BTN_SECONDARY,
                    padding: '5px 10px',
                    fontSize: 11,
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 5,
                    color: '#ef4444',
                    borderColor: 'rgba(239, 68, 68, 0.4)',
                  }}
                  title="Reset severity, rule, object type, and search filters"
                >
                  <X size={12} /> Clear Filters
                </button>
              )}

              {/* Export CSV Button */}
              <button
                type="button"
                onClick={handleExportCSV}
                disabled={filteredList.length === 0}
                style={{
                  ...BTN_SECONDARY,
                  padding: '5px 10px',
                  fontSize: 11,
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 5,
                  opacity: filteredList.length === 0 ? 0.5 : 1,
                  cursor: filteredList.length === 0 ? 'not-allowed' : 'pointer',
                }}
                title={filteredList.length > 0 ? `Export ${filteredList.length} filtered items to CSV` : 'No items to export'}
              >
                <Download size={12} /> Export CSV ({filteredList.length})
              </button>
            </div>

            {/* Findings Tabs */}
            <div style={{
              display: 'flex',
              gap: 6,
              padding: '8px 14px',
              borderBottom: '1px solid var(--border-main)',
              background: 'var(--bg-surface)',
              alignItems: 'center',
              flexWrap: 'wrap',
            }}>
              <button
                type="button"
                onClick={() => setSeverityFilter('ALL')}
                style={severityFilter === 'ALL' ? TAB_ACTIVE : TAB_INACTIVE}
              >
                All Findings ({issues.length})
              </button>
              <button
                type="button"
                disabled={errorCount === 0}
                onClick={() => toggleSeverity('ERROR')}
                title={errorCount === 0 ? 'No error findings to filter' : 'Filter by Errors'}
                style={{
                  ...(severityFilter === 'ERROR' ? TAB_ACTIVE : TAB_INACTIVE),
                  cursor: errorCount === 0 ? 'not-allowed' : 'pointer',
                  opacity: errorCount === 0 ? 0.45 : 1,
                  color: severityFilter === 'ERROR' ? '#ef4444' : undefined,
                }}
              >
                Errors ({errorCount})
              </button>
              <button
                type="button"
                disabled={warningCount === 0}
                onClick={() => toggleSeverity('WARNING')}
                title={warningCount === 0 ? 'No warning findings to filter' : 'Filter by Warnings'}
                style={{
                  ...(severityFilter === 'WARNING' ? TAB_ACTIVE : TAB_INACTIVE),
                  cursor: warningCount === 0 ? 'not-allowed' : 'pointer',
                  opacity: warningCount === 0 ? 0.45 : 1,
                  color: severityFilter === 'WARNING' ? '#eab308' : undefined,
                }}
              >
                Warnings ({warningCount})
              </button>
              <button
                type="button"
                disabled={infoCount === 0}
                onClick={() => toggleSeverity('INFO')}
                title={infoCount === 0 ? 'No info findings to filter' : 'Filter by Info'}
                style={{
                  ...(severityFilter === 'INFO' ? TAB_ACTIVE : TAB_INACTIVE),
                  cursor: infoCount === 0 ? 'not-allowed' : 'pointer',
                  opacity: infoCount === 0 ? 0.45 : 1,
                  color: severityFilter === 'INFO' ? '#38bdf8' : undefined,
                }}
              >
                Info ({infoCount})
              </button>
              <button
                type="button"
                disabled={passedCount === 0}
                onClick={() => toggleSeverity('PASS')}
                title={passedCount === 0 ? 'No passed checks to filter' : 'Filter by Passed Checks'}
                style={{
                  ...(severityFilter === 'PASS' ? TAB_ACTIVE : TAB_INACTIVE),
                  cursor: passedCount === 0 ? 'not-allowed' : 'pointer',
                  opacity: passedCount === 0 ? 0.45 : 1,
                  color: severityFilter === 'PASS' ? '#22c55e' : undefined,
                }}
              >
                Passed Checks ({passedCount})
              </button>
            </div>

            {/* Table of Findings */}
            <div style={{ overflowX: 'auto', maxHeight: 420 }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 11.5, textAlign: 'left' }}>
                <thead>
                  <tr style={{ background: 'var(--bg-surface-raised)', borderBottom: '1px solid var(--border-main)' }}>
                    <th style={{ ...TH, width: 36 }}>#</th>
                    <th style={{ ...TH, width: 85 }}>Severity</th>
                    <th style={{ ...TH, width: 180 }}>Object / Measure</th>
                    <th style={{ ...TH, width: 85 }}>Rule ID</th>
                    <th style={TH}>Finding (What&apos;s the issue?)</th>
                    <th style={{ ...TH, width: 240 }}>Suggested Fix</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredList.length > 0 ? (
                    filteredList.map((item, idx) => {
                      const isErr = item.severity === 'ERROR' || item.severity === 'BREAKING';
                      const isWarn = item.severity === 'WARNING' || item.severity === 'WARN';
                      const isInfo = item.severity === 'INFO';
                      const isPass = item.severity === 'PASS';
                      const rCode = item.rule_code || item.rule_id;
                      const fix = item.suggested_fix || item.remediation;

                      return (
                        <tr key={idx} style={{ borderBottom: '1px solid var(--border-subtle, rgba(255,255,255,0.06))' }}>
                          <td style={{ ...TD, color: 'var(--text-tertiary)', fontFamily: 'monospace' }}>{idx + 1}</td>
                          <td style={TD}>
                            <span style={{
                              display: 'inline-flex',
                              alignItems: 'center',
                              gap: 4,
                              padding: '2px 7px',
                              borderRadius: 4,
                              fontSize: 10,
                              fontWeight: 700,
                              background: isErr
                                ? 'rgba(239, 68, 68, 0.15)'
                                : (isWarn
                                    ? 'rgba(234, 179, 8, 0.15)'
                                    : (isInfo ? 'rgba(56, 189, 248, 0.15)' : 'rgba(34, 197, 94, 0.15)')),
                              color: isErr ? '#ef4444' : (isWarn ? '#eab308' : (isInfo ? '#38bdf8' : '#22c55e')),
                            }}>
                              {isErr ? '⚠ ERROR' : (isWarn ? '⚠ WARNING' : (isInfo ? 'ℹ INFO' : '✔ PASS'))}
                            </span>
                          </td>
                          <td style={{ ...TD, fontWeight: 600, color: 'var(--text-primary)' }}>
                            <span style={{ color: 'var(--text-tertiary)', fontSize: 10.5, textTransform: 'capitalize' }}>
                              {item.object_type ? `${item.object_type.toLowerCase()}: ` : ''}
                            </span>
                            {item.object_name}
                          </td>
                          <td style={{ ...TD, fontFamily: 'monospace', color: 'var(--text-secondary)' }}>
                            {rCode}
                          </td>
                          <td style={{ ...TD, color: 'var(--text-secondary)' }}>
                            <div>{item.message}</div>
                            {Array.isArray(item.affected_objects) && item.affected_objects.length > 0 && (
                              <div style={{ marginTop: 4 }}>
                                <button
                                  type="button"
                                  onClick={() => setExpandedRows(prev => ({ ...prev, [idx]: !prev[idx] }))}
                                  style={{
                                    background: 'transparent',
                                    border: 'none',
                                    padding: 0,
                                    fontSize: 11,
                                    color: 'var(--accent-blue, #60a5fa)',
                                    cursor: 'pointer',
                                    textDecoration: 'underline',
                                  }}
                                >
                                  {expandedRows[idx]
                                    ? `Hide ${item.affected_objects.length} affected objects`
                                    : `Show all ${item.affected_objects.length} affected objects`}
                                </button>
                                {expandedRows[idx] && (
                                  <div style={{
                                    marginTop: 6,
                                    padding: '6px 8px',
                                    borderRadius: 4,
                                    background: 'var(--bg-app)',
                                    border: '1px solid var(--border-main)',
                                    fontFamily: 'monospace',
                                    fontSize: 10.5,
                                    lineHeight: 1.5,
                                    color: 'var(--text-primary)',
                                    maxHeight: 140,
                                    overflowY: 'auto',
                                  }}>
                                    {item.affected_objects.join(', ')}
                                  </div>
                                )}
                              </div>
                            )}
                          </td>
                          <td style={{ ...TD, color: isPass ? 'var(--text-tertiary)' : 'var(--text-primary)', fontSize: 11 }}>
                            {fix || '—'}
                          </td>
                        </tr>
                      );
                    })
                  ) : (
                    <tr>
                      <td colSpan={6} style={{ padding: '36px 20px', textAlign: 'center', color: 'var(--text-tertiary)' }}>
                        <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 8 }}>
                          <Filter size={24} style={{ opacity: 0.4 }} />
                          <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--text-secondary)' }}>
                            No items found matching the active filters
                          </div>
                          <div style={{ fontSize: 11.5, maxWidth: 440, lineHeight: 1.4 }}>
                            Filtered by: <span style={{ color: 'var(--text-primary)' }}>{activeFilterDescription}</span>
                          </div>
                          {hasActiveFilters && (
                            <button
                              type="button"
                              onClick={handleClearAllFilters}
                              style={{
                                ...BTN_SECONDARY,
                                marginTop: 8,
                                padding: '4px 12px',
                                fontSize: 11,
                              }}
                            >
                              Reset All Filters
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {!report && (
        <div style={{
          padding: 40,
          textAlign: 'center',
          borderRadius: 8,
          background: 'var(--bg-surface)',
          border: '1px solid var(--border-main)',
          color: 'var(--text-tertiary)',
          fontSize: 12.5,
        }}>
          Click <strong>&quot;Run Quality Linter&quot;</strong> to statically analyze measures, descriptions, naming conventions, circular joins, and relationships.
        </div>
      )}
    </div>
  );
}

const KPI_CARD = {
  padding: '10px 14px',
  borderRadius: 6,
  background: 'var(--bg-surface)',
  border: '1px solid var(--border-main)',
  display: 'flex',
  flexDirection: 'column',
  gap: 2,
};

const KPI_TITLE = {
  fontSize: 11,
  color: 'var(--text-tertiary)',
};

const KPI_VALUE = {
  fontSize: 18,
  fontWeight: 800,
  color: 'var(--text-primary)',
};

const FILTER_SELECT = {
  padding: '5px 8px',
  borderRadius: 5,
  border: '1px solid var(--border-main)',
  background: 'var(--bg-surface)',
  color: 'var(--text-primary)',
  fontSize: 11.5,
};

const TAB_ACTIVE = {
  padding: '4px 10px',
  borderRadius: 4,
  fontSize: 11,
  fontWeight: 700,
  background: 'var(--bg-surface-raised)',
  border: '1px solid var(--border-main)',
  color: 'var(--text-primary)',
  cursor: 'pointer',
};

const TAB_INACTIVE = {
  padding: '4px 10px',
  borderRadius: 4,
  fontSize: 11,
  fontWeight: 500,
  background: 'transparent',
  border: '1px solid transparent',
  color: 'var(--text-tertiary)',
  cursor: 'pointer',
};

const TH = {
  padding: '8px 10px',
  fontWeight: 700,
  color: 'var(--text-secondary)',
  fontSize: 11,
};

const TD = {
  padding: '8px 10px',
};
