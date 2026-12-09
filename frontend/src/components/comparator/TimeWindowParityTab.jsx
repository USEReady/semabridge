import React, { useState, useMemo } from 'react';
import { Clock, Play, RefreshCw, Calendar, CheckCircle2, AlertTriangle, AlertCircle, Download } from 'lucide-react';
import GroupedSearchablePicker from './GroupedSearchablePicker';
import {
  buildGroupedMetricItems,
  buildGroupedDimensionItems,
  DEPLOYMENT_GATE_SOURCE_MESSAGE,
  SELECT_STYLE,
  INPUT_STYLE,
  LABEL_STYLE,
  BTN_PRIMARY,
  BTN_SECONDARY,
} from './comparatorUtils';
import { authFetch, safeJson } from '../../utils/api';

export default function TimeWindowParityTab({
  projectId,
  projectMetrics = [],
  projectDimensions = [],
  targetView,
  targetPlatform,
  readiness,
}) {
  const [metricName, setMetricName] = useState('');
  const [dateDim, setDateDim] = useState('');
  const [granularity, setGranularity] = useState('MONTHLY'); // 'DAILY' | 'WEEKLY' | 'MONTHLY' | 'QUARTERLY' | 'YEARLY'
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [tolerancePct, setTolerancePct] = useState(0.01);
  const [nullPolicy, setNullPolicy] = useState('STRICT_NULL'); // 'STRICT_NULL' | 'NULL_AS_ZERO'
  const [running, setRunning] = useState(false);
  const [timeRows, setTimeRows] = useState([]);
  const [error, setError] = useState(null);
  const [warningNotice, setWarningNotice] = useState(null);

  const effectiveMetricName = metricName;

  const selectedMetricObj = React.useMemo(() => {
    if (!metricName) return null;
    return projectMetrics.find((m) => m.name === metricName || m.logical_name === metricName) || null;
  }, [metricName, projectMetrics]);

  const reachableConceptSet = React.useMemo(() => {
    const rc = selectedMetricObj?.reachable_concepts;
    if (!Array.isArray(rc) || rc.length === 0) return null;
    return new Set(rc.map((c) => String(c).toLowerCase()));
  }, [selectedMetricObj]);

  const dateDimOptions = React.useMemo(() => {
    const list = [];
    const seen = new Set();
    const addD = (raw) => {
      if (!raw || seen.has(raw)) return;
      if (!raw.includes('.')) return;
      if (reachableConceptSet) {
        const tbl = raw.split('.')[0].trim().toLowerCase();
        if (!reachableConceptSet.has(tbl)) return;
      }
      seen.add(raw);
      list.push(raw);
    };

    if (Array.isArray(projectDimensions)) {
      projectDimensions.forEach((d) => {
        const str = typeof d === 'string' ? d : (d.qualified_name || `${d.table}.${d.column}`);
        if (/date|calendar|year|month|period|day|quarter/i.test(str)) {
          addD(str);
        }
      });
    }

    projectMetrics.forEach((m) => {
      if (Array.isArray(m.dimensions)) {
        m.dimensions.forEach((d) => {
          const str = typeof d === 'string' ? d : (d.qualified_name || `${d.table}.${d.column}`);
          if (/date|calendar|year|month|period|day|quarter/i.test(str)) {
            addD(str);
          }
        });
      }
    });

    if (list.length === 0 && Array.isArray(projectDimensions)) {
      projectDimensions.forEach((d) => {
        const str = typeof d === 'string' ? d : (d.qualified_name || `${d.table}.${d.column}`);
        addD(str);
      });
    }

    return list;
  }, [projectMetrics, projectDimensions, reachableConceptSet]);

  const effectiveDateDim = (dateDim && dateDimOptions.includes(dateDim)) ? dateDim : (dateDimOptions[0] || '');

  const [timeResult, setTimeResult] = useState(null);
  const [showEmptyPeriods, setShowEmptyPeriods] = useState(false);

  const isSourceReady = Boolean(readiness?.source?.source_connected || readiness?.source?.is_deployed || readiness?.source?.live_desktop_active);
  const isTargetReady = Boolean(readiness?.target?.is_deployed || readiness?.target?.semantic_view || targetView);

  const handleRunTimeParity = async () => {
    const activeMetric = metricName || effectiveMetricName;
    const activeDim = dateDim || effectiveDateDim;
    if (!activeMetric) return;
    const effectiveView = targetView || readiness?.target?.semantic_view;
    if (!effectiveView) {
      setError('Please select a target semantic view or model before running time-window parity.');
      return;
    }
    setRunning(true);
    setError(null);
    setWarningNotice(null);
    setTimeResult(null);
    setTimeRows([]);
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 20000);
    try {
      const res = await authFetch('/api/reconciliation/time-window/reconcile', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: controller.signal,
        body: JSON.stringify({
          project_id: projectId,
          metric_name: activeMetric,
          date_dimension: activeDim,
          granularity: granularity,
          start_date: startDate.trim() || null,
          end_date: endDate.trim() || null,
          target_platform: targetPlatform || 'SNOWFLAKE',
          target_view: effectiveView,
          tolerance_pct: !isNaN(parseFloat(tolerancePct)) ? parseFloat(tolerancePct) : 0.01,
          null_policy: nullPolicy,
        }),
      });

      const data = await safeJson(res);
      if (!res.ok) {
        throw new Error(data.detail || data.reason || data.message || `Time-window parity check failed (${res.status})`);
      }

      setTimeResult(data);
      const rawPeriods = data.periods || [];
      const mapped = rawPeriods.map(p => {
        const daxVal = (p.dax !== undefined && p.dax !== null)
          ? p.dax
          : ((p.source_value !== undefined && p.source_value !== null) ? p.source_value : null);
        const sqlVal = (p.sql !== undefined && p.sql !== null)
          ? p.sql
          : ((p.target_value !== undefined && p.target_value !== null) ? p.target_value : null);

        const hasBoth = daxVal !== null && sqlVal !== null;
        const delta = (hasBoth && typeof (p.delta ?? p.absolute_delta) === 'number')
          ? (p.delta ?? p.absolute_delta)
          : null;

        let deltaPct = '–';
        if (hasBoth) {
          if (p.deltaPct !== undefined && p.deltaPct !== null) {
            deltaPct = p.deltaPct;
          } else if (p.percentage_delta !== undefined && p.percentage_delta !== null) {
            deltaPct = `${Number(p.percentage_delta).toFixed(4)}%`;
          }
        }

        const isMatch = Boolean(p.matched ?? p.is_match);
        const verdict = p.verdict ?? (isMatch ? 'PASS' : (!hasBoth ? 'NOT_COMPARABLE' : 'FAIL'));
        const isEmpty = Boolean(p.empty ?? (daxVal === null && sqlVal === null));

        return {
          period: p.period,
          dax: daxVal !== null ? daxVal : '–',
          sql: sqlVal !== null ? sqlVal : '–',
          delta: delta !== null ? delta : '–',
          deltaPct,
          matched: isMatch,
          verdict,
          empty: isEmpty,
          reason: p.reason || null,
        };
      });

      setTimeRows(mapped);
      setShowEmptyPeriods(mapped.every((r) => r.empty));
      if (data.overall_verdict === 'NOT_COMPARABLE') {
        if (data.failed_side === 'target' || data.target_status === 'failed' || data.target_status === 'blocked') {
          setError(data.reason || data.target_error || 'Target warehouse query execution failed.');
        } else {
          setWarningNotice(data.reason || data.source_error || DEPLOYMENT_GATE_SOURCE_MESSAGE);
        }
      }
    } catch (e) {
      const msg = e.name === 'AbortError' ? 'Time-window reconciliation timed out after 20 seconds.' : (e.message || 'Time-window parity check failed.');
      setError(msg);
      setTimeRows([]);
    } finally {
      clearTimeout(timeoutId);
      setRunning(false);
    }
  };

  const exportTimeCsv = () => {
    if (!timeRows.length) return;
    const header = 'Period,PowerBI_DAX,Warehouse_SQL,Abs_Delta,Delta_Pct,Verdict';
    const body = timeRows.map(r => `"${r.period}",${r.dax},${r.sql},${r.delta},${r.deltaPct},${r.verdict || (r.matched ? 'PASS' : 'FAIL')}`).join('\n');
    const blob = new Blob([`${header}\n${body}`], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `time_window_parity_${metricName}_${granularity}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const groupedMetricItems = useMemo(() => buildGroupedMetricItems(projectMetrics), [projectMetrics]);
  const groupedDateDimItems = useMemo(() => buildGroupedDimensionItems(dateDimOptions), [dateDimOptions]);

  const partitionCounts = useMemo(() => {
    const empty = timeResult?.empty_periods ?? timeRows.filter((r) => r.empty).length;
    const oneSided = timeResult?.one_sided_periods ?? timeRows.filter((r) => !r.empty && ((r.dax === '–') !== (r.sql === '–'))).length;
    const differing = timeResult?.differing_periods ?? timeRows.filter((r) => !r.empty && r.dax !== '–' && r.sql !== '–' && !r.matched && r.verdict === 'FAIL').length;
    const matched = timeResult?.matched_periods ?? timeRows.filter((r) => !r.empty && r.matched).length;
    const total = timeResult?.total_periods ?? (matched + differing + oneSided + empty);
    return { matched, differing, oneSided, empty, total };
  }, [timeResult, timeRows]);

  const visibleTimeRows = useMemo(() => {
    const filtered = showEmptyPeriods ? timeRows : timeRows.filter((r) => !r.empty);
    return [...filtered].sort((a, b) => Number(a.empty) - Number(b.empty));
  }, [timeRows, showEmptyPeriods]);

  const badgeVerdict = useMemo(() => {
    if (!timeResult) return null;
    if (timeResult.failed_side || timeResult.target_status === 'failed' || timeResult.target_status === 'blocked' || timeResult.source_status === 'failed' || timeResult.source_status === 'blocked') {
      return 'NOT_COMPARABLE';
    }
    if (partitionCounts.matched === 0 && partitionCounts.differing === 0 && partitionCounts.oneSided === 0) {
      return 'NOT_COMPARABLE';
    }
    if (partitionCounts.differing === 0 && partitionCounts.oneSided === 0) {
      return 'PASS';
    }
    return 'FAIL';
  }, [timeResult, partitionCounts]);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* Configuration Strip */}
      <div style={{
        padding: 16,
        borderRadius: 8,
        background: 'var(--bg-surface)',
        border: '1px solid var(--border-main)',
        display: 'grid',
        gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
        gap: 12,
        alignItems: 'end',
      }}>
        <div>
          <label style={LABEL_STYLE}>Metric to Reconcile</label>
          <GroupedSearchablePicker
            items={groupedMetricItems}
            value={metricName}
            onChange={setMetricName}
            placeholder="-- Choose Metric --"
            searchPlaceholder="Search measures or concepts…"
            emptyText="No matching measures"
            ariaLabel="Time-window metric picker"
          />
        </div>

        <div>
          <label style={LABEL_STYLE}>Date Dimension</label>
          <GroupedSearchablePicker
            items={groupedDateDimItems}
            value={dateDim || effectiveDateDim}
            onChange={setDateDim}
            placeholder="-- Choose Date Dimension --"
            searchPlaceholder="Search date dimensions or concepts…"
            emptyText="No matching date dimensions"
            monospace={false}
            ariaLabel="Time-window date dimension picker"
          />
        </div>

        <div>
          <label style={LABEL_STYLE}>Time Granularity</label>
          <div style={{ display: 'flex', borderRadius: 6, overflow: 'hidden', border: '1px solid var(--border-main)' }}>
            {['DAILY', 'MONTHLY', 'QUARTERLY', 'YEARLY'].map(g => (
              <button
                key={g}
                type="button"
                onClick={() => setGranularity(g)}
                style={{
                  flex: 1,
                  padding: '5px 4px',
                  fontSize: 10.5,
                  fontWeight: 600,
                  background: granularity === g ? 'var(--accent-blue)' : 'var(--bg-surface-raised)',
                  color: granularity === g ? '#fff' : 'var(--text-secondary)',
                  border: 'none',
                  cursor: 'pointer',
                }}
              >
                {g.slice(0, 4)}
              </button>
            ))}
          </div>
        </div>

        <div>
          <label style={LABEL_STYLE}>Date Range (Optional)</label>
          <div style={{ display: 'flex', gap: 6 }}>
            <input
              type="text"
              value={startDate}
              onChange={(e) => setStartDate(e.target.value)}
              placeholder="Auto / Start"
              style={{ ...INPUT_STYLE, flex: 1, fontSize: 11, padding: '6px 8px', fontFamily: 'monospace' }}
              title="Start date filter (e.g. 2011-01-01). Leave blank to auto-detect."
            />
            <input
              type="text"
              value={endDate}
              onChange={(e) => setEndDate(e.target.value)}
              placeholder="Auto / End"
              style={{ ...INPUT_STYLE, flex: 1, fontSize: 11, padding: '6px 8px', fontFamily: 'monospace' }}
              title="End date filter (e.g. 2014-12-31). Leave blank to auto-detect."
            />
          </div>
        </div>

        <div>
          <label style={LABEL_STYLE}>Tolerance & Null Policy</label>
          <div style={{ display: 'flex', gap: 6 }}>
            <input
              type="number"
              step="0.001"
              min="0"
              value={tolerancePct}
              onChange={(e) => setTolerancePct(e.target.value)}
              style={{ ...INPUT_STYLE, width: 70, fontSize: 11, padding: '6px 8px', fontFamily: 'monospace' }}
              title="Relative tolerance percentage (e.g. 0.01%)"
            />
            <select
              value={nullPolicy}
              onChange={(e) => setNullPolicy(e.target.value)}
              style={{ ...SELECT_STYLE, flex: 1, fontSize: 11, padding: '6px 8px' }}
            >
              <option value="STRICT_NULL">STRICT_NULL (NULL ≠ 0)</option>
              <option value="NULL_AS_ZERO">NULL_AS_ZERO (NULL = 0)</option>
            </select>
          </div>
        </div>

        <div>
          <button
            type="button"
            onClick={handleRunTimeParity}
            disabled={running || !metricName || (!isSourceReady && !isTargetReady)}
            title={!isSourceReady && isTargetReady
              ? "Run live time-window parity (source endpoint is blocked; warehouse periods will be evaluated honestly)"
              : (!metricName ? "Please select a metric first." : "Run Time-Window Parity")}
            style={{
              ...BTN_PRIMARY,
              width: '100%',
              justifyContent: 'center',
              padding: '8px 14px',
              opacity: running || !metricName || (!isSourceReady && !isTargetReady) ? 0.6 : 1,
              cursor: (!isSourceReady && !isTargetReady) ? 'not-allowed' : 'pointer',
            }}
          >
            {running ? <RefreshCw size={13} className="animate-spin" /> : <Play size={13} />}
            {running ? 'Checking Periods…' : 'Run Time-Window Parity'}
          </button>
        </div>
      </div>

      {warningNotice && (
        <div style={{
          padding: '10px 14px',
          borderRadius: 6,
          background: 'rgba(234, 179, 8, 0.08)',
          border: '1px solid rgba(234, 179, 8, 0.25)',
          display: 'flex',
          alignItems: 'center',
          gap: 8,
          fontSize: 11.5,
          color: '#d97706',
        }}>
          <AlertCircle size={14} style={{ flexShrink: 0 }} />
          <span>{warningNotice}</span>
        </div>
      )}

      {error && (
        <div style={{ padding: '10px 14px', borderRadius: 6, background: 'rgba(239, 68, 68, 0.1)', border: '1px solid rgba(239, 68, 68, 0.3)', color: 'var(--color-error)', fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
          {error}
        </div>
      )}

      {timeResult && (timeResult.source_status || timeResult.target_status) && (
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
          {[
            {
              label: 'Source (DAX)',
              status: timeResult.source_status || 'unknown',
              err: timeResult.source_error,
            },
            {
              label: `Target (${targetPlatform || 'SNOWFLAKE'})`,
              status: timeResult.target_status || 'unknown',
              err: timeResult.target_error,
            },
          ].map((side) => {
            const isOk = side.status === 'ok';
            const isFail = side.status === 'failed' || side.status === 'blocked';
            const badgeColor = isOk ? '#22c55e' : (isFail ? '#ef4444' : 'var(--text-tertiary)');
            const badgeBg = isOk ? 'rgba(34, 197, 94, 0.12)' : (isFail ? 'rgba(239, 68, 68, 0.12)' : 'rgba(148, 163, 184, 0.12)');
            const statusText = side.status === 'ok'
              ? 'OK'
              : (side.status === 'not_run' ? 'Not run' : side.status.toUpperCase());
            return (
              <div key={side.label} style={{ padding: '10px 12px', borderRadius: 6, background: 'var(--bg-surface)', border: '1px solid var(--border-main)' }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                  <span style={{ fontSize: 11.5, fontWeight: 700, color: 'var(--text-secondary)' }}>{side.label}</span>
                  <span style={{ padding: '2px 7px', borderRadius: 4, fontSize: 10.5, fontWeight: 700, background: badgeBg, color: badgeColor }}>
                    {statusText}
                  </span>
                </div>
                {side.err && (
                  <div style={{ marginTop: 6, fontSize: 11, color: '#ef4444', fontFamily: 'monospace', whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
                    {side.err}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* Period by Period Comparison Table */}
      <div style={{
        background: 'var(--bg-surface)',
        borderRadius: 8,
        border: '1px solid var(--border-main)',
        overflow: 'hidden',
      }}>
        <div style={{
          padding: '10px 14px',
          background: 'var(--bg-surface-raised)',
          borderBottom: '1px solid var(--border-main)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-primary)' }}>
              Time-Window Aggregations: {metricName || 'Metric'} ({granularity})
            </span>
            {timeResult && (
              <>
                <span style={{
                  padding: '2px 8px',
                  borderRadius: 4,
                  fontSize: 10.5,
                  fontWeight: 700,
                  background: badgeVerdict === 'PASS'
                    ? 'rgba(34, 197, 94, 0.15)'
                    : (badgeVerdict === 'NOT_COMPARABLE' ? 'rgba(234, 179, 8, 0.15)' : 'rgba(239, 68, 68, 0.15)'),
                  color: badgeVerdict === 'PASS'
                    ? '#22c55e'
                    : (badgeVerdict === 'NOT_COMPARABLE' ? '#eab308' : '#ef4444'),
                }}>
                  {badgeVerdict === 'NOT_COMPARABLE'
                    ? (timeResult.failed_side === 'target' || timeResult.target_status === 'failed' || timeResult.target_status === 'blocked'
                      ? `NOT COMPARABLE (Target ${targetPlatform || 'warehouse'} ${timeResult.target_status === 'blocked' ? 'blocked' : 'failed'} • Source ${timeResult.source_status === 'ok' ? 'ready' : 'not run'})`
                      : (timeResult.failed_side === 'source' || timeResult.source_status === 'blocked' || timeResult.source_status === 'failed'
                        ? `NOT COMPARABLE (Source endpoint ${timeResult.source_status === 'failed' ? 'failed' : 'blocked'} • ${timeResult.target_periods ?? timeResult.total_periods ?? 0} target periods retrieved)`
                        : `NOT COMPARABLE (0 comparable periods • ${partitionCounts.empty} empty)`))
                    : badgeVerdict}
                </span>
                {badgeVerdict !== 'NOT_COMPARABLE' && (
                  <span style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>
                    {partitionCounts.matched} matched &bull; {partitionCounts.differing} differing &bull; {partitionCounts.oneSided} one-sided &bull; {partitionCounts.empty} empty ({partitionCounts.total} total)
                  </span>
                )}
              </>
            )}
          </div>
          {timeRows.length > 0 && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              {partitionCounts.empty > 0 && (
                <button
                  type="button"
                  onClick={() => setShowEmptyPeriods((v) => !v)}
                  style={{ ...BTN_SECONDARY, padding: '4px 10px', fontSize: 11 }}
                >
                  {showEmptyPeriods ? `Hide empty (${partitionCounts.empty})` : `Show empty (${partitionCounts.empty})`}
                </button>
              )}
              <button type="button" onClick={exportTimeCsv} style={BTN_SECONDARY}>
                <Download size={12} /> Export CSV
              </button>
            </div>
          )}
        </div>

        {timeRows.length > 0 ? (
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
              <thead>
                <tr style={{ background: 'var(--bg-app)', borderBottom: '1px solid var(--border-main)', textAlign: 'left' }}>
                  <th style={{ padding: '8px 12px', fontWeight: 700, color: 'var(--text-secondary)' }}>Period</th>
                  <th style={{ padding: '8px 12px', fontWeight: 700, color: 'var(--text-secondary)' }}>Source (DAX)</th>
                  <th style={{ padding: '8px 12px', fontWeight: 700, color: 'var(--text-secondary)' }}>Target ({targetPlatform})</th>
                  <th style={{ padding: '8px 12px', fontWeight: 700, color: 'var(--text-secondary)' }}>Abs Delta</th>
                  <th style={{ padding: '8px 12px', fontWeight: 700, color: 'var(--text-secondary)' }}>Variance %</th>
                  <th style={{ padding: '8px 12px', fontWeight: 700, color: 'var(--text-secondary)', textAlign: 'right' }}>Verdict</th>
                </tr>
              </thead>
              <tbody>
                {visibleTimeRows.map((r, i) => (
                  <tr key={i} style={{ borderBottom: '1px solid var(--border-main)' }}>
                    <td style={{ padding: '8px 12px', fontWeight: 600, color: 'var(--text-primary)' }}>
                      <div>{r.period}</div>
                      {r.reason && !r.matched && (
                        <div style={{ fontSize: 10.5, fontWeight: 400, color: 'var(--text-tertiary)', marginTop: 2 }}>
                          {r.reason}
                        </div>
                      )}
                    </td>
                    <td style={{ padding: '8px 12px', fontFamily: 'monospace', color: 'var(--accent-blue)' }}>
                      {typeof r.dax === 'number' ? r.dax.toLocaleString(undefined, { minimumFractionDigits: 4, maximumFractionDigits: 4 }) : r.dax}
                    </td>
                    <td style={{ padding: '8px 12px', fontFamily: 'monospace', color: '#10b981' }}>
                      {typeof r.sql === 'number' ? r.sql.toLocaleString(undefined, { minimumFractionDigits: 4, maximumFractionDigits: 4 }) : r.sql}
                    </td>
                    <td style={{ padding: '8px 12px', fontFamily: 'monospace', color: 'var(--text-secondary)' }}>
                      {typeof r.delta === 'number' ? r.delta.toFixed(4) : r.delta}
                    </td>
                    <td style={{ padding: '8px 12px', fontFamily: 'monospace' }}>
                      {r.deltaPct}
                    </td>
                    <td style={{ padding: '8px 12px', textAlign: 'right' }}>
                      <span style={{
                        padding: '2px 8px',
                        borderRadius: 4,
                        fontSize: 10.5,
                        fontWeight: 700,
                        background: r.matched ? 'rgba(34, 197, 94, 0.15)' : (r.verdict === 'NOT_COMPARABLE' ? 'rgba(234, 179, 8, 0.15)' : 'rgba(239, 68, 68, 0.15)'),
                        color: r.matched ? '#22c55e' : (r.verdict === 'NOT_COMPARABLE' ? '#eab308' : '#ef4444'),
                      }}>
                        {r.matched ? 'PASS' : (r.verdict || 'FAIL')}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div style={{ padding: 32, textAlign: 'center', color: 'var(--text-tertiary)', fontSize: 12 }}>
            No time-window reconciliations run yet. Choose a metric, time granularity, and click <strong>Run Time-Window Parity</strong>.
          </div>
        )}
      </div>
    </div>
  );
}
