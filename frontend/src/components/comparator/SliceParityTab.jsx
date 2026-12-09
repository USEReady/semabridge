import React, { useState, useMemo } from 'react';
import { Play, CheckCircle2, AlertTriangle, RefreshCw, Download, Upload, FileText } from 'lucide-react';
import GroupedSearchablePicker from './GroupedSearchablePicker';
import { buildGroupedMetricItems, buildGroupedDimensionItems, extractMetricName, extractViewName, SELECT_STYLE, INPUT_STYLE, LABEL_STYLE, BTN_PRIMARY, BTN_SECONDARY } from './comparatorUtils';
import { authFetch, safeJson } from '../../utils/api';

export default function SliceParityTab({
  projectId,
  projectMetrics = [],
  projectDimensions = [],
  views = [],
  targetPlatform,
  readiness,
}) {
  const [selectedMetricName, setMetricName] = useState('');
  const [selectedDimension, setDimension] = useState('');
  const [selectedTargetView, setTargetView] = useState('');
  const absTol = '0.01';
  const relTol = '0.0001';
  const maxMismatchPct = '0.01';
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState(null);
  const [sliceRows, setSliceRows] = useState([]);
  const [queries, setQueries] = useState(null);
  const [error, setError] = useState(null);
  const [isOverrideView, setIsOverrideView] = useState(false);
  const [uploadedDaxFile, setUploadedDaxFile] = useState(null);
  const [uploadedDaxRows, setUploadedDaxRows] = useState([]);
  const [verdictFilter, setVerdictFilter] = useState('ALL');

  const metricName = useMemo(() => {
    if (selectedMetricName) return selectedMetricName;
    return projectMetrics.length > 0 ? (extractMetricName(projectMetrics[0]) || '') : '';
  }, [selectedMetricName, projectMetrics]);

  const targetView = useMemo(() => {
    if (selectedTargetView) return selectedTargetView;
    const first = projectMetrics[0];
    const fromMetric = first ? extractViewName(first.target_table_or_view || first.semantic_view) : '';
    if (fromMetric) return fromMetric;
    return views.length > 0 ? (extractViewName(views[0]) || '') : '';
  }, [selectedTargetView, projectMetrics, views]);

  const selectedMetricObj = useMemo(() => {
    return projectMetrics.find((m) => (m.name || m.logical_name) === metricName);
  }, [projectMetrics, metricName]);

  const availableDims = useMemo(() => {
    const list = [];
    const seen = new Set();

    const addDim = (d) => {
      if (!d) return;
      let raw = typeof d === 'string' ? d : (d.qualified_name || (d.table && d.column ? `${d.table}.${d.column}` : '') || d.name || '');
      if (!raw || seen.has(raw)) return;
      if (!raw.includes('.')) {
        if (typeof d === 'object' && d.table && d.name) {
          raw = `${d.table}.${d.name}`;
        } else {
          return;
        }
      }
      seen.add(raw);

      let label = raw;
      if (typeof d === 'object' && d.label) {
        label = d.label.replace(' · ', ' → ');
      } else {
        const parts = raw.split('.');
        const tbl = parts[0].replace(/["[\]]/g, '');
        const col = parts.slice(1).join('.').replace(/["[\]]/g, '');
        label = `${tbl} → ${col}`;
      }
      list.push({ value: raw, label });
    };

    if (Array.isArray(projectDimensions) && projectDimensions.length > 0) {
      projectDimensions.forEach(addDim);
    }

    if (selectedMetricObj?.dimensions && Array.isArray(selectedMetricObj.dimensions)) {
      selectedMetricObj.dimensions.forEach(addDim);
    }

    projectMetrics.forEach((m) => {
      if (Array.isArray(m.dimensions)) {
        m.dimensions.forEach(addDim);
      }
    });

    return list;
  }, [selectedMetricObj, projectMetrics, projectDimensions]);

  const dimension = useMemo(() => {
    if (availableDims.length === 0) return '';
    return availableDims.some((d) => d.value === selectedDimension)
      ? selectedDimension
      : availableDims[0].value;
  }, [availableDims, selectedDimension]);

  const parsePowerBiCsv = (csvText) => {
    const lines = csvText.trim().split(/\r?\n/).filter((l) => l.trim().length > 0);
    if (lines.length < 2) throw new Error('File must contain at least a header row and one data row.');
    const delim = lines[0].includes('\t') ? '\t' : ',';
    const splitLine = (line, lineIdx) => {
      const result = [];
      let cur = '';
      let inQuotes = false;
      for (let i = 0; i < line.length; i++) {
        const c = line[i];
        if (c === '"') inQuotes = !inQuotes;
        else if (c === delim && !inQuotes) {
          result.push(cur.trim());
          cur = '';
        } else cur += c;
      }
      if (inQuotes) {
        throw new Error(`Line ${lineIdx}: Unclosed quote detected.`);
      }
      result.push(cur.trim());
      return result;
    };
    const headers = splitLine(lines[0], 1).map((h) => h.replace(/^["']|["']$/g, '').trim());
    const rows = [];
    for (let r = 1; r < lines.length; r++) {
      const vals = splitLine(lines[r], r + 1);
      if (vals.length !== headers.length) {
        throw new Error(`Line ${r + 1}: expected ${headers.length} columns (${headers.join(', ')}), but found ${vals.length} columns.`);
      }
      const obj = {};
      headers.forEach((h, idx) => {
        let val = vals[idx] !== undefined ? vals[idx].replace(/^["']|["']$/g, '').trim() : '';
        const num = Number(val.replace(/[$,%]/g, ''));
        obj[h] = !isNaN(num) && val !== '' ? num : val;
      });
      rows.push(obj);
    }
    return rows;
  };

  const handleDaxFileUpload = (file) => {
    if (!file) return;
    setError(null);
    const reader = new FileReader();
    reader.onload = () => {
      const content = String(reader.result || '').trim();
      if (!content) return;
      let rows = [];
      try {
        if (file.name.toLowerCase().endsWith('.json')) {
          const parsed = JSON.parse(content);
          rows = Array.isArray(parsed) ? parsed : [parsed];
        } else {
          rows = parsePowerBiCsv(content);
        }
        if (rows.length > 0) {
          setUploadedDaxRows(rows);
          setUploadedDaxFile({ name: file.name, rowCount: rows.length, timestamp: new Date().toLocaleTimeString() });
          handleRunSlicedParity(rows);
        }
      } catch (err) {
        setError(`Failed to parse file "${file.name}": ${err.message}`);
      }
    };
    reader.readAsText(file);
  };

  const handleRunSlicedParity = async (overrideRows) => {
    if (!metricName.trim() || !dimension.trim()) return;
    setRunning(true);
    setError(null);
    setResult(null);
    setSliceRows([]);
    setQueries(null);
    try {
      const effectiveView = targetView || readiness?.target?.semantic_view || 'SEMANTIC_VIEW';
      const rowsToUse = overrideRows && Array.isArray(overrideRows) ? overrideRows : uploadedDaxRows;
      const reqPayload = {
        project_id: projectId,
        metric_name: metricName.trim(),
        view_metric: metricName.trim(),
        target_table_or_view: effectiveView,
        target_kind: 'semantic_view',
        dimensions: [dimension],
        tolerance: {
          absolute_tolerance: parseFloat(absTol) || 0.01,
          relative_tolerance: parseFloat(relTol) || 0.0001,
          max_mismatch_percentage: parseFloat(maxMismatchPct) || 0.01,
        },
      };
      if (rowsToUse && rowsToUse.length > 0) {
        reqPayload.dax_results = rowsToUse;
      }
      const res = await authFetch('/api/reconciliation/certify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(reqPayload),
      });

      const data = await safeJson(res);
      if (!res.ok) {
        throw new Error(data.detail || data.reason || data.message || `Sliced parity check failed (${res.status})`);
      }

      if (
        data.verdict === 'NOT_COMPARABLE'
        || data.verification?.verdict === 'NOT_COMPARABLE'
        || data.status === 'NOT_COMPARABLE'
        || data.status === 'PBI_VALUES_NEEDED'
        || data.verification?.status === 'PBI_VALUES_NEEDED'
      ) {
        setError(data.message || data.verification?.message || data.reason || data.verification?.reason || 'Deployment Gate: Power BI source values needed. Upload a Power BI CSV or connect Power BI Desktop to compare slices.');
        setSliceRows([]);
        setResult(null);
        return;
      }

      const samples = data.verification?.comparison_rows || data.verification?.sample_mismatches || [];
      const verObj = {
        ...(data.verification || data),
        is_upload: Boolean(data.is_upload || (rowsToUse && rowsToUse.length > 0)),
        can_certify: Boolean(data.can_certify) && !(data.is_upload || (rowsToUse && rowsToUse.length > 0)),
      };
      const totalCompared = verObj?.total_rows_compared ?? samples.length;
      if (totalCompared > samples.length) {
        verObj._displayCapped = true;
        verObj._totalCompared = totalCompared;
      }
      setResult(verObj);
      setQueries({
        dax_query: data.verification?.dax_query_executed || data.certification?.dax_query || '',
        sql_query: data.verification?.sql_query_executed || data.certification?.sql_query || '',
      });
      if (samples.length > 0) {
        const mapped = samples.map((s) => {
          const sliceKey = s.dimension_key
            || (s.dimension_values && (s.dimension_values[dimension] || s.dimension_values[dimension.split('.').pop()] || Object.values(s.dimension_values)[0]))
            || s.slice
            || s.key
            || s.dimension_value
            || '–';
          const daxVal = s.dax_value ?? s.source_value ?? null;
          const sqlVal = s.sql_value ?? s.target_value ?? null;
          const hasBoth = daxVal !== null && sqlVal !== null;
          const absDiff = (hasBoth && s.absolute_delta !== undefined && s.absolute_delta !== null)
            ? Number(s.absolute_delta)
            : (hasBoth ? Math.abs(Number(sqlVal) - Number(daxVal)) : null);
          const deltaPct = (hasBoth && s.percentage_delta !== undefined && s.percentage_delta !== null)
            ? `${Number(s.percentage_delta).toFixed(4)}%`
            : (hasBoth && s.delta_pct !== undefined && s.delta_pct !== null ? `${Number(s.delta_pct).toFixed(4)}%` : '–');
          const status = s.status || (s.is_match ? 'MATCH' : 'MISMATCH');
          const verdict = s.verdict || (status === 'NOT_COMPARABLE' ? 'NOT_COMPARABLE' : (s.is_match ? 'PASS' : 'FAIL'));
          const isMatched = verdict === 'PASS';

          return {
            slice: sliceKey,
            daxValue: daxVal,
            sqlValue: sqlVal,
            absDiff: absDiff,
            deltaPct: deltaPct,
            matched: isMatched,
            status: status,
            verdict: verdict,
            reason: s.reason || null,
          };
        });
        const rank = { FAIL: 0, NOT_COMPARABLE: 1, PASS: 2 };
        mapped.sort((a, b) => (rank[a.verdict] ?? 1) - (rank[b.verdict] ?? 1));
        const hasIssues = mapped.some((r) => r.verdict !== 'PASS');
        setVerdictFilter(hasIssues ? 'ISSUES' : 'ALL');
        setSliceRows(mapped);
      } else {
        setVerdictFilter('ALL');
        setSliceRows([]);
      }
    } catch (e) {
      setError(e.message || 'Failed to execute sliced parity check.');
    } finally {
      setRunning(false);
    }
  };

  const exportCsv = () => {
    if (!sliceRows.length) return;
    const header = 'Slice,PowerBI_DAX,Warehouse_SQL,Abs_Delta,Delta_Pct,Verdict,Reason';
    const body = sliceRows.map(r => `"${r.slice}",${r.daxValue ?? ''},${r.sqlValue ?? ''},${r.absDiff ?? ''},${r.deltaPct ?? ''},${r.verdict || (r.matched ? 'PASS' : 'FAIL')},"${(r.reason || '').replace(/"/g, '""')}"`).join('\n');
    const blob = new Blob([`${header}\n${body}`], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `slice_parity_${metricName}_${dimension}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const passedCount = result?.matched_rows ?? sliceRows.filter(r => r.verdict === 'PASS').length;
  const failedCount = result?.mismatched_rows ?? sliceRows.filter(r => r.verdict === 'FAIL').length;
  const notComparableCount = result?.not_comparable_rows ?? sliceRows.filter(r => r.verdict === 'NOT_COMPARABLE').length;
  const totalCompared = result?.total_rows_compared ?? (passedCount + failedCount + notComparableCount);
  const isAllMatched = totalCompared > 0 && passedCount === totalCompared && failedCount === 0 && notComparableCount === 0;
  const isUploadResult = Boolean(result?.is_upload || uploadedDaxFile);

  const issueCount = useMemo(
    () => sliceRows.filter((r) => r.verdict !== 'PASS').length,
    [sliceRows],
  );
  const visibleSliceRows = useMemo(() => {
    if (verdictFilter === 'ISSUES') return sliceRows.filter((r) => r.verdict !== 'PASS');
    if (verdictFilter === 'PASS') return sliceRows.filter((r) => r.verdict === 'PASS');
    if (verdictFilter === 'FAIL') return sliceRows.filter((r) => r.verdict === 'FAIL');
    if (verdictFilter === 'NOT_COMPARABLE') return sliceRows.filter((r) => r.verdict === 'NOT_COMPARABLE');
    return sliceRows;
  }, [sliceRows, verdictFilter]);

  const missingRunReason = !metricName.trim() && !dimension.trim()
    ? 'Select a metric and a slicing dimension to run'
    : (!metricName.trim()
      ? 'Select a metric to run'
      : (!dimension.trim() ? 'Select a slicing dimension to run' : 'Run sliced parity check'));

  const groupedMetricItems = useMemo(() => buildGroupedMetricItems(projectMetrics), [projectMetrics]);
  const groupedDimItems = useMemo(() => buildGroupedDimensionItems(availableDims), [availableDims]);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* Configuration Strip */}
      <div style={{
        padding: '14px 16px',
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
            ariaLabel="Slice parity metric picker"
          />
        </div>

        <div>
          <label style={LABEL_STYLE}>Slicing Dimension</label>
          {availableDims.length === 0 ? (
            <div style={{
              ...INPUT_STYLE,
              color: 'var(--text-tertiary)',
              background: 'var(--bg-app)',
              display: 'flex',
              alignItems: 'center',
              fontSize: 11.5,
            }}>
              No dimensions available for this metric.
            </div>
          ) : (
            <GroupedSearchablePicker
              items={groupedDimItems}
              value={dimension}
              onChange={setDimension}
              placeholder="-- Choose Dimension --"
              searchPlaceholder="Search dimensions or concepts…"
              emptyText="No matching dimensions"
              monospace={false}
              ariaLabel="Slice parity dimension picker"
            />
          )}
        </div>

        <div>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 4 }}>
            <label style={{ ...LABEL_STYLE, marginBottom: 0 }}>Target View</label>
            <button
              type="button"
              onClick={() => setIsOverrideView((v) => !v)}
              style={{
                background: 'transparent',
                border: 'none',
                color: isOverrideView ? 'var(--accent-blue)' : 'var(--text-tertiary)',
                fontSize: 10.5,
                fontWeight: 600,
                cursor: 'pointer',
                padding: 0,
              }}
              title={isOverrideView ? 'Lock target view to project default' : 'Override target view'}
            >
              {isOverrideView ? 'Lock' : 'Override'}
            </button>
          </div>
          <input
            type="text"
            value={targetView}
            readOnly={!isOverrideView}
            onChange={(e) => setTargetView(e.target.value)}
            placeholder="e.g. SEMANTIC_VIEW"
            style={{
              ...INPUT_STYLE,
              fontFamily: 'monospace',
              opacity: isOverrideView ? 1 : 0.85,
              background: isOverrideView ? 'var(--bg-surface)' : 'var(--bg-app)',
              cursor: isOverrideView ? 'text' : 'default',
            }}
          />
        </div>

        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          <button
            type="button"
            onClick={() => handleRunSlicedParity()}
            disabled={running || !metricName.trim() || !dimension.trim()}
            title={missingRunReason}
            style={{
              ...BTN_PRIMARY,
              flex: 1,
              justifyContent: 'center',
              padding: '8px 14px',
              opacity: (running || !metricName.trim() || !dimension.trim()) ? 0.55 : 1,
              cursor: (running || !metricName.trim() || !dimension.trim()) ? 'not-allowed' : 'pointer',
            }}
          >
            {running ? <RefreshCw size={13} className="animate-spin" /> : <Play size={13} />}
            {running ? 'Comparing Slices…' : 'Run Sliced Parity Check'}
          </button>

          <label
            style={{
              ...BTN_SECONDARY,
              cursor: 'pointer',
              display: 'inline-flex',
              alignItems: 'center',
              gap: 5,
              padding: '8px 12px',
              fontSize: 11.5,
              whiteSpace: 'nowrap',
            }}
            title="Upload CSV exported from Power BI Web or visual export to compare slices"
          >
            <Upload size={13} style={{ color: 'var(--accent-blue)' }} />
            <span>Upload Power BI CSV</span>
            <input
              type="file"
              accept=".csv,.tsv,.json"
              style={{ display: 'none' }}
              onChange={(e) => handleDaxFileUpload(e.target.files?.[0])}
            />
          </label>
        </div>
      </div>

      {uploadedDaxFile && (
        <div style={{
          padding: '8px 14px',
          borderRadius: 6,
          background: 'rgba(59, 130, 246, 0.08)',
          border: '1px solid rgba(59, 130, 246, 0.3)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          fontSize: 12,
          color: 'var(--accent-blue)',
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <FileText size={14} />
            <span>
              Manual Power BI Data Attached: <strong>{uploadedDaxFile.name}</strong> ({uploadedDaxFile.rowCount} rows parsed)
            </span>
          </div>
          <button
            type="button"
            onClick={() => {
              setUploadedDaxFile(null);
              setUploadedDaxRows([]);
            }}
            style={{
              background: 'transparent',
              border: '1px solid rgba(59, 130, 246, 0.3)',
              borderRadius: 4,
              color: 'var(--text-secondary)',
              cursor: 'pointer',
              fontSize: 11,
              padding: '2px 8px',
            }}
            title="Clear manual uploaded DAX data"
          >
            Clear (Use Live PBI)
          </button>
        </div>
      )}

      {error && (
        <div style={{ padding: '10px 14px', borderRadius: 6, background: 'rgba(239, 68, 68, 0.1)', border: '1px solid rgba(239, 68, 68, 0.3)', color: 'var(--color-error)', fontSize: 12 }}>
          {error}
        </div>
      )}

      {/* KPI Cards Strip */}
      {sliceRows.length > 0 && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: 10 }}>
          <div style={{ padding: 12, borderRadius: 6, background: 'var(--bg-surface)', border: '1px solid var(--border-main)' }}>
            <div style={{ fontSize: 11, color: 'var(--text-tertiary)', textTransform: 'uppercase', fontWeight: 700 }}>Overall Verdict</div>
            <div style={{ fontSize: 17, fontWeight: 800, color: isAllMatched ? '#22c55e' : '#ef4444', marginTop: 4, display: 'flex', alignItems: 'center', gap: 6 }}>
              {isAllMatched ? <CheckCircle2 size={18} /> : <AlertTriangle size={18} />}
              {isAllMatched ? 'PASS (100%)' : (failedCount > 0 ? 'DRIFT DETECTED' : 'PARTIAL / NOT COMPARABLE')}
            </div>
            {isUploadResult && (
              <div style={{ fontSize: 10.5, color: '#f59e0b', marginTop: 4, fontWeight: 600 }}>
                Not certifiable (offline upload)
              </div>
            )}
          </div>
          <div style={{ padding: 12, borderRadius: 6, background: 'var(--bg-surface)', border: '1px solid var(--border-main)' }}>
            <div style={{ fontSize: 11, color: 'var(--text-tertiary)', textTransform: 'uppercase', fontWeight: 700 }}>Slices Compared</div>
            <div style={{ fontSize: 18, fontWeight: 800, color: 'var(--text-primary)', marginTop: 4 }}>
              {totalCompared}
            </div>
            <div style={{ fontSize: 11, color: 'var(--text-secondary)', marginTop: 4, display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <span style={{ color: '#22c55e', fontWeight: 700 }}>{passedCount} passed</span>
              <span>&bull;</span>
              <span style={{ color: failedCount > 0 ? '#ef4444' : 'var(--text-tertiary)', fontWeight: 700 }}>{failedCount} failed</span>
              <span>&bull;</span>
              <span style={{ color: notComparableCount > 0 ? '#f59e0b' : 'var(--text-tertiary)', fontWeight: 700 }}>{notComparableCount} not comparable</span>
            </div>
          </div>
          <div style={{ padding: 12, borderRadius: 6, background: 'var(--bg-surface)', border: '1px solid var(--border-main)' }}>
            <div style={{ fontSize: 11, color: 'var(--text-tertiary)', textTransform: 'uppercase', fontWeight: 700 }}>Tolerance Threshold</div>
            <div style={{ fontSize: 18, fontWeight: 800, color: 'var(--text-primary)', marginTop: 4 }}>
              &le; {absTol} abs ({maxMismatchPct}%)
            </div>
          </div>
          <div style={{ padding: 12, borderRadius: 6, background: 'var(--bg-surface)', border: '1px solid var(--border-main)', display: 'flex', alignItems: 'center', justifyContent: 'flex-end' }}>
            <button type="button" onClick={exportCsv} style={BTN_SECONDARY}>
              <Download size={12} /> Export CSV
            </button>
          </div>
        </div>
      )}

      {/* Slices Table */}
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
          flexWrap: 'wrap',
          gap: 8,
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-primary)' }}>
              Golden Parity Slices: {metricName || 'Measure'} by {dimension}
            </span>
            <span style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>
              {totalCompared} compared &bull; {passedCount} passed &bull; {failedCount} failed &bull; {notComparableCount} not comparable
            </span>
          </div>
          {sliceRows.length > 0 && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              {issueCount > 0 && (
                <button
                  type="button"
                  onClick={() => setVerdictFilter((f) => (f === 'ISSUES' ? 'ALL' : 'ISSUES'))}
                  style={{
                    ...BTN_SECONDARY,
                    padding: '4px 10px',
                    fontSize: 11,
                    borderColor: verdictFilter === 'ISSUES' ? 'rgba(239, 68, 68, 0.45)' : 'var(--border-main)',
                    color: verdictFilter === 'ISSUES' ? '#ef4444' : 'var(--text-secondary)',
                  }}
                >
                  {verdictFilter === 'ISSUES' ? `Show all (${sliceRows.length})` : `Failures & Not Comparable (${issueCount})`}
                </button>
              )}
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 11, color: 'var(--text-secondary)' }}>
                <span>Verdict</span>
                <select
                  aria-label="Filter slices by verdict"
                  value={verdictFilter}
                  onChange={(e) => setVerdictFilter(e.target.value)}
                  style={{ ...SELECT_STYLE, padding: '4px 8px', fontSize: 11, minWidth: 150 }}
                >
                  <option value="ALL">All verdicts ({sliceRows.length})</option>
                  {issueCount > 0 && (
                    <option value="ISSUES">Failures &amp; Not Comparable ({issueCount})</option>
                  )}
                  <option value="FAIL">FAIL ({sliceRows.filter((r) => r.verdict === 'FAIL').length})</option>
                  <option value="NOT_COMPARABLE">NOT COMPARABLE ({sliceRows.filter((r) => r.verdict === 'NOT_COMPARABLE').length})</option>
                  <option value="PASS">PASS ({sliceRows.filter((r) => r.verdict === 'PASS').length})</option>
                </select>
              </label>
            </div>
          )}
        </div>

        {isAllMatched && (
          <div style={{
            padding: '9px 14px',
            background: 'rgba(34, 197, 94, 0.1)',
            borderBottom: '1px solid rgba(34, 197, 94, 0.25)',
            color: '#22c55e',
            fontSize: 12,
            fontWeight: 600,
            display: 'flex',
            alignItems: 'center',
            gap: 8,
          }}>
            <CheckCircle2 size={15} />
            <span>
              All {totalCompared} slices passed &mdash; 0 mismatches, 0 not comparable.
            </span>
          </div>
        )}

        {result?._displayCapped && (
          <div style={{
            padding: '8px 14px',
            background: 'rgba(245, 158, 11, 0.1)',
            borderBottom: '1px solid rgba(245, 158, 11, 0.25)',
            color: '#f59e0b',
            fontSize: 11.5,
            display: 'flex',
            alignItems: 'center',
            gap: 8,
          }}>
            <AlertTriangle size={14} />
            <span>
              Showing {sliceRows.length} of {result._totalCompared} compared slices (display capped at {sliceRows.length} rows). Export CSV to inspect all slices.
            </span>
          </div>
        )}

        {uploadedDaxFile && (
          <div style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            padding: '8px 14px',
            background: 'rgba(59, 130, 246, 0.08)',
            borderBottom: '1px solid rgba(59, 130, 246, 0.25)',
            fontSize: 11.5,
            color: '#60a5fa',
          }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <Upload size={13} />
              <span>
                <strong>Source Mode:</strong> Offline Upload ({uploadedDaxFile.name} &bull; {uploadedDaxFile.rowCount} rows &bull; Uploaded {uploadedDaxFile.timestamp || 'Just now'}) &bull; <strong>Not Certifiable</strong>
              </span>
            </div>
            <button
              type="button"
              onClick={() => {
                setUploadedDaxFile(null);
                setUploadedDaxRows([]);
                setSliceRows([]);
                setResult(null);
              }}
              style={{
                background: 'transparent',
                border: 'none',
                color: 'var(--text-tertiary)',
                fontSize: 11,
                cursor: 'pointer',
                textDecoration: 'underline',
              }}
            >
              Clear upload
            </button>
          </div>
        )}

        {sliceRows.length > 0 ? (
          <div style={{ maxHeight: 380, overflowY: 'auto', overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
              <thead style={{ position: 'sticky', top: 0, zIndex: 2, background: 'var(--bg-app)', boxShadow: '0 1px 0 var(--border-main)' }}>
                <tr style={{ background: 'var(--bg-app)', borderBottom: '1px solid var(--border-main)', textAlign: 'left' }}>
                  <th style={{ padding: '8px 12px', fontWeight: 700, color: 'var(--text-secondary)' }}>Slice ({dimension})</th>
                  <th style={{ padding: '8px 12px', fontWeight: 700, color: 'var(--text-secondary)' }}>Source (DAX)</th>
                  <th style={{ padding: '8px 12px', fontWeight: 700, color: 'var(--text-secondary)' }}>Target ({targetPlatform})</th>
                  <th style={{ padding: '8px 12px', fontWeight: 700, color: 'var(--text-secondary)' }}>Abs Diff</th>
                  <th style={{ padding: '8px 12px', fontWeight: 700, color: 'var(--text-secondary)' }}>Variance</th>
                  <th style={{ padding: '8px 12px', fontWeight: 700, color: 'var(--text-secondary)', textAlign: 'right' }}>Verdict</th>
                </tr>
              </thead>
              <tbody>
                {visibleSliceRows.length === 0 ? (
                  <tr>
                    <td colSpan={6} style={{ padding: 24, textAlign: 'center', color: 'var(--text-tertiary)', fontSize: 12 }}>
                      No slices match the selected verdict filter.
                    </td>
                  </tr>
                ) : visibleSliceRows.map((r, idx) => (
                  <tr key={idx} style={{ borderBottom: '1px solid var(--border-main)' }}>
                    <td style={{ padding: '8px 12px', fontWeight: 600, color: 'var(--text-primary)' }}>
                      <div>{r.slice}</div>
                      {r.reason && r.verdict !== 'PASS' && (
                        <div style={{ fontSize: 10.5, fontWeight: 400, color: 'var(--text-tertiary)', marginTop: 2 }}>
                          {r.reason}
                        </div>
                      )}
                    </td>
                    <td style={{ padding: '8px 12px', fontFamily: 'monospace', color: 'var(--accent-blue)' }}>
                      {typeof r.daxValue === 'number' ? r.daxValue.toLocaleString(undefined, { minimumFractionDigits: 4, maximumFractionDigits: 4 }) : '–'}
                    </td>
                    <td style={{ padding: '8px 12px', fontFamily: 'monospace', color: '#10b981' }}>
                      {typeof r.sqlValue === 'number' ? r.sqlValue.toLocaleString(undefined, { minimumFractionDigits: 4, maximumFractionDigits: 4 }) : '–'}
                    </td>
                    <td style={{ padding: '8px 12px', fontFamily: 'monospace', color: 'var(--text-secondary)' }}>
                      {typeof r.absDiff === 'number' ? r.absDiff.toFixed(4) : '–'}
                    </td>
                    <td style={{ padding: '8px 12px', fontFamily: 'monospace', color: r.matched ? 'var(--text-secondary)' : (r.verdict === 'NOT_COMPARABLE' ? '#f59e0b' : '#ef4444') }}>
                      {r.deltaPct ?? '–'}
                    </td>
                    <td style={{ padding: '8px 12px', textAlign: 'right' }}>
                      {(() => {
                        const status = r.status || (r.matched ? 'MATCH' : 'FAIL');
                        const verdict = r.verdict || (r.matched ? 'PASS' : 'FAIL');
                        let badgeBg = r.matched ? 'rgba(34, 197, 94, 0.15)' : 'rgba(239, 68, 68, 0.15)';
                        let badgeColor = r.matched ? '#22c55e' : '#ef4444';
                        let badgeLabel = r.matched ? 'PASS' : 'FAIL';
                        if (status === 'EXTRA_IN_SOURCE') {
                          badgeBg = 'rgba(245, 158, 11, 0.15)';
                          badgeColor = '#f59e0b';
                          badgeLabel = 'EXTRA IN SOURCE';
                        } else if (status === 'EXTRA_IN_TARGET') {
                          badgeBg = 'rgba(168, 85, 247, 0.15)';
                          badgeColor = '#a855f7';
                          badgeLabel = 'EXTRA IN TARGET';
                        } else if (verdict === 'NOT_COMPARABLE' || status === 'NOT_COMPARABLE') {
                          badgeBg = 'rgba(245, 158, 11, 0.15)';
                          badgeColor = '#f59e0b';
                          badgeLabel = 'NOT COMPARABLE';
                        }
                        return (
                          <span
                            title={r.reason || ''}
                            style={{
                              padding: '2px 8px',
                              borderRadius: 4,
                              fontSize: 10.5,
                              fontWeight: 700,
                              background: badgeBg,
                              color: badgeColor,
                              border: `1px solid ${badgeColor}33`,
                            }}
                          >
                            {badgeLabel}
                          </span>
                        );
                      })()}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div style={{ padding: 32, textAlign: 'center', color: 'var(--text-tertiary)', fontSize: 12 }}>
            No slice comparisons executed yet. Select a metric and dimension, then click <strong>Run Sliced Parity Check</strong>.
          </div>
        )}
      </div>

      {/* Compiled Queries Section */}
      {queries && (queries.dax_query || queries.sql_query) && (
        <div style={{
          display: 'grid',
          gridTemplateColumns: '1fr 1fr',
          gap: 10,
          background: 'var(--bg-surface)',
          padding: 12,
          borderRadius: 8,
          border: '1px solid var(--border-main)',
        }}>
          <div>
            <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-secondary)', marginBottom: 4 }}>
              Compiled DAX Query (Fabric / Power BI)
            </div>
            <pre style={{ margin: 0, padding: 8, borderRadius: 4, background: 'var(--bg-app)', fontSize: 11, overflowX: 'auto', maxHeight: 120 }}>
              {queries.dax_query}
            </pre>
          </div>
          <div>
            <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-secondary)', marginBottom: 4 }}>
              Compiled SQL Query ({targetPlatform})
            </div>
            <pre style={{ margin: 0, padding: 8, borderRadius: 4, background: 'var(--bg-app)', fontSize: 11, overflowX: 'auto', maxHeight: 120 }}>
              {queries.sql_query}
            </pre>
          </div>
        </div>
      )}
    </div>
  );
}
