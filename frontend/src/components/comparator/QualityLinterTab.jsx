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
} from 'lucide-react';
import { BTN_PRIMARY, BTN_SECONDARY } from './comparatorUtils';
import { authFetch, safeJson } from '../../utils/api';

export default function QualityLinterTab({ projectId }) {
  const [running, setRunning] = useState(false);
  const [activeTab, setActiveTab] = useState('ALL_FINDINGS'); // 'ALL_FINDINGS' | 'ERRORS' | 'WARNINGS' | 'PASSED'
  const [searchTerm, setSearchTerm] = useState('');
  const [severityFilter, setSeverityFilter] = useState('ALL');
  const [ruleFilter, setRuleFilter] = useState('ALL');
  const [objectTypeFilter, setObjectTypeFilter] = useState('ALL');
  const [report, setReport] = useState(null);
  const [lastRunTime, setLastRunTime] = useState(null);
  const [runId, setRunId] = useState(null);
  const [error, setError] = useState(null);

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

  // Determine list based on active tab
  const tabList = useMemo(() => {
    if (activeTab === 'ERRORS') return errorIssues;
    if (activeTab === 'WARNINGS') return warningIssues;
    if (activeTab === 'INFO') return infoIssues;
    if (activeTab === 'PASSED') return passedChecks;
    return issues; // 'ALL_FINDINGS'
  }, [activeTab, issues, errorIssues, warningIssues, infoIssues, passedChecks]);

  // Apply filters and search
  const filteredList = useMemo(() => {
    return tabList.filter(item => {
      if (severityFilter !== 'ALL' && item.severity !== severityFilter) return false;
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
  }, [tabList, severityFilter, ruleFilter, objectTypeFilter, searchTerm]);

  // CSV Export
  const handleExportCSV = () => {
    if (!filteredList.length) return;
    const headers = ['#', 'Severity', 'Object Type', 'Object Name', 'Rule ID', 'Finding', 'Suggested Fix'];
    const rows = filteredList.map((item, idx) => [
      idx + 1,
      item.severity,
      item.object_type,
      `"${(item.object_name || '').replace(/"/g, '""')}"`,
      item.rule_code || item.rule_id,
      `"${(item.message || '').replace(/"/g, '""')}"`,
      `"${(item.suggested_fix || item.remediation || '').replace(/"/g, '""')}"`,
    ]);
    const csvContent = 'data:text/csv;charset=utf-8,' + [headers.join(','), ...rows.map(e => e.join(','))].join('\n');
    const encodedUri = encodeURI(csvContent);
    const link = document.createElement('a');
    link.setAttribute('href', encodedUri);
    link.setAttribute('download', `quality_linter_${projectId || 'project'}_${Date.now()}.csv`);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
  };

  // Pie angles for Donut Chart
  const passedPct = totalChecks > 0 ? (passedCount / totalChecks) * 100 : 100;
  const warnPct = totalChecks > 0 ? (warningCount / totalChecks) * 100 : 0;
  const errorPct = totalChecks > 0 ? (errorCount / totalChecks) * 100 : 0;
  const infoPct = totalChecks > 0 ? (infoCount / totalChecks) * 100 : 0;

  const conicGradient = `conic-gradient(
    #22c55e 0% ${passedPct}%,
    #eab308 ${passedPct}% ${passedPct + warnPct}%,
    #ef4444 ${passedPct + warnPct}% ${passedPct + warnPct + errorPct}%,
    #38bdf8 ${passedPct + warnPct + errorPct}% 100%
  )`;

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
              Semantic model linting is a static analysis of the extracted PBIX metadata (DAX, measures, dimensions, relationships, etc.).
              It does not require a live Fabric/Power BI connection.
            </div>
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
          {runId && (
            <div style={{ textAlign: 'right', fontSize: 11, color: 'var(--text-tertiary)' }}>
              <div>Run ID: <span style={{ fontFamily: 'monospace', color: 'var(--text-secondary)' }}>{runId}</span></div>
              <div>Executed: {lastRunTime}</div>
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
          <div style={KPI_CARD}>
            <div style={KPI_TITLE}>Lint Score</div>
            <div style={{ ...KPI_VALUE, color: 'var(--accent-blue, #38bdf8)' }}>{lintScore}%</div>
          </div>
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

            {/* Donut Chart Ring */}
            <div style={{
              position: 'relative',
              width: 140,
              height: 140,
              borderRadius: '50%',
              background: conicGradient,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              margin: '8px 0',
            }}>
              <div style={{
                width: 96,
                height: 96,
                borderRadius: '50%',
                background: 'var(--bg-surface)',
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                justifyContent: 'center',
              }}>
                <span style={{ fontSize: 22, fontWeight: 800, color: 'var(--text-primary)' }}>{totalChecks}</span>
                <span style={{ fontSize: 10, color: 'var(--text-tertiary)' }}>Checks</span>
              </div>
            </div>

            {/* Donut Legend */}
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8, width: '100%', fontSize: 11.5 }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                <span style={{ display: 'flex', alignItems: 'center', gap: 6, color: 'var(--text-secondary)' }}>
                  <span style={{ width: 8, height: 8, borderRadius: '50%', background: '#22c55e' }} />
                  Passed
                </span>
                <span style={{ fontWeight: 600 }}>{passedCount} ({Math.round(passedPct)}%)</span>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                <span style={{ display: 'flex', alignItems: 'center', gap: 6, color: 'var(--text-secondary)' }}>
                  <span style={{ width: 8, height: 8, borderRadius: '50%', background: '#eab308' }} />
                  Warning
                </span>
                <span style={{ fontWeight: 600 }}>{warningCount} ({Math.round(warnPct)}%)</span>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                <span style={{ display: 'flex', alignItems: 'center', gap: 6, color: 'var(--text-secondary)' }}>
                  <span style={{ width: 8, height: 8, borderRadius: '50%', background: '#ef4444' }} />
                  Error
                </span>
                <span style={{ fontWeight: 600 }}>{errorCount} ({Math.round(errorPct)}%)</span>
              </div>
              {infoCount > 0 && (
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                  <span style={{ display: 'flex', alignItems: 'center', gap: 6, color: 'var(--text-secondary)' }}>
                    <span style={{ width: 8, height: 8, borderRadius: '50%', background: '#38bdf8' }} />
                    Info
                  </span>
                  <span style={{ fontWeight: 600 }}>{infoCount} ({Math.round(infoPct)}%)</span>
                </div>
              )}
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
                <option value="ALL">Severity: All</option>
                <option value="ERROR">Severity: Error</option>
                <option value="WARNING">Severity: Warning</option>
                <option value="PASS">Severity: Pass</option>
              </select>

              {/* Rule Dropdown */}
              <select
                value={ruleFilter}
                onChange={(e) => setRuleFilter(e.target.value)}
                style={FILTER_SELECT}
              >
                <option value="ALL">Rule: All</option>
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
                <option value="ALL">Object Type: All</option>
                {allObjectTypes.map(t => (
                  <option key={t} value={t}>{t}</option>
                ))}
              </select>

              {/* Export CSV Button */}
              <button
                type="button"
                onClick={handleExportCSV}
                style={{
                  ...BTN_SECONDARY,
                  padding: '5px 10px',
                  fontSize: 11,
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 5,
                }}
              >
                <Download size={12} /> Export CSV
              </button>
            </div>

            {/* Findings Tabs */}
            <div style={{
              display: 'flex',
              gap: 6,
              padding: '8px 14px',
              borderBottom: '1px solid var(--border-main)',
              background: 'var(--bg-surface)',
            }}>
              <button
                type="button"
                onClick={() => setActiveTab('ALL_FINDINGS')}
                style={activeTab === 'ALL_FINDINGS' ? TAB_ACTIVE : TAB_INACTIVE}
              >
                All Findings ({issues.length})
              </button>
              <button
                type="button"
                onClick={() => setActiveTab('ERRORS')}
                style={activeTab === 'ERRORS' ? TAB_ACTIVE : TAB_INACTIVE}
              >
                Errors ({errorIssues.length})
              </button>
              <button
                type="button"
                onClick={() => setActiveTab('WARNINGS')}
                style={activeTab === 'WARNINGS' ? TAB_ACTIVE : TAB_INACTIVE}
              >
                Warnings ({warningIssues.length})
              </button>
              {infoIssues.length > 0 && (
                <button
                  type="button"
                  onClick={() => setActiveTab('INFO')}
                  style={activeTab === 'INFO' ? TAB_ACTIVE : TAB_INACTIVE}
                >
                  Info ({infoIssues.length})
                </button>
              )}
              <button
                type="button"
                onClick={() => setActiveTab('PASSED')}
                style={activeTab === 'PASSED' ? TAB_ACTIVE : TAB_INACTIVE}
              >
                Passed Checks ({passedChecks.length})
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
                            {item.message}
                          </td>
                          <td style={{ ...TD, color: isPass ? 'var(--text-tertiary)' : 'var(--text-primary)', fontSize: 11 }}>
                            {fix || '—'}
                          </td>
                        </tr>
                      );
                    })
                  ) : (
                    <tr>
                      <td colSpan={6} style={{ padding: 28, textAlign: 'center', color: 'var(--text-tertiary)' }}>
                        No items matching current tab and filters.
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
