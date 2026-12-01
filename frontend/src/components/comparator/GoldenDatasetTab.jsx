import React, { useState } from 'react';
import { Upload, FileText, CheckCircle2, AlertTriangle, Download, ArrowRight, Table, Copy, Check } from 'lucide-react';
import { extractMetricName, SELECT_STYLE, INPUT_STYLE, LABEL_STYLE, BTN_PRIMARY, BTN_SECONDARY } from './comparatorUtils';
import { authFetch, safeJson } from '../../utils/api';

export default function GoldenDatasetTab({
  projectId,
  selectedMetric,
  projectMetrics = [],
  projectDimensions = [],
  targetView,
  targetPlatform,
  readiness,
}) {
  const [ingestMode, setIngestMode] = useState('upload'); // 'upload' | 'paste'
  const [rawText, setRawText] = useState('');
  const [parsedRows, setParsedRows] = useState([]);
  const [headers, setHeaders] = useState([]);
  const [metricCol, setMetricCol] = useState('');
  const [sliceCol, setSliceCol] = useState('');
  const [targetMetric, setTargetMetric] = useState(selectedMetric || '');
  const [targetDimension, setTargetDimension] = useState('');
  const [tolerancePct, setTolerancePct] = useState(0.01);
  const [nullPolicy, setNullPolicy] = useState('STRICT_NULL');
  const [running, setRunning] = useState(false);
  const [discrepancies, setDiscrepancies] = useState(null);
  const [validationReport, setValidationReport] = useState(null);
  const [error, setError] = useState(null);
  const [showWebInstructions, setShowWebInstructions] = useState(false);

  const availableMetrics = React.useMemo(() => {
    const set = new Set();
    (projectMetrics || []).forEach(m => {
      const name = extractMetricName(m);
      if (name) set.add(name);
    });
    if (selectedMetric && !set.has(selectedMetric)) {
      set.add(selectedMetric);
    }
    return Array.from(set);
  }, [projectMetrics, selectedMetric]);

  const availableDims = React.useMemo(() => {
    const list = [{ value: '', label: '-- None (Overall / Unpartitioned) --' }];
    const seen = new Set();

    const addD = (d) => {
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
      const parts = raw.split('.');
      const tbl = parts[0].replace(/["\[\]]/g, '');
      const col = parts.slice(1).join('.').replace(/["\[\]]/g, '');
      list.push({ value: raw, label: `${tbl} → ${col}` });
    };

    (projectDimensions || []).forEach(addD);
    (projectMetrics || []).forEach(m => {
      if (Array.isArray(m.dimensions)) m.dimensions.forEach(addD);
    });
    return list;
  }, [projectDimensions, projectMetrics]);

  React.useEffect(() => {
    if (!targetMetric && availableMetrics.length > 0) {
      setTargetMetric(selectedMetric || availableMetrics[0]);
    }
  }, [availableMetrics, selectedMetric, targetMetric]);

  React.useEffect(() => {
    if (!targetDimension && availableDims.length > 1) {
      setTargetDimension(availableDims[1].value);
    }
  }, [availableDims, targetDimension]);

  const [uploadedFileName, setUploadedFileName] = useState('');
  const [uploadTimestamp, setUploadTimestamp] = useState(null);

  // Parse CSV / TSV text
  const parseDelimitedText = (text) => {
    if (!text || !text.trim()) return { headers: [], rows: [] };
    const lines = text.trim().split(/\r?\n/).filter(l => l.trim());
    if (lines.length < 2) throw new Error('Dataset must contain at least a header row and one data row.');
    const delim = lines[0].includes('\t') ? '\t' : ',';

    const parseLine = (line) => {
      const res = [];
      let cur = '';
      let inQuotes = false;
      for (let i = 0; i < line.length; i++) {
        const c = line[i];
        if (c === '"') {
          inQuotes = !inQuotes;
        } else if (c === delim && !inQuotes) {
          res.push(cur.trim());
          cur = '';
        } else {
          cur += c;
        }
      }
      if (inQuotes) {
        throw new Error('Unclosed quote detected in line.');
      }
      res.push(cur.trim());
      return res;
    };

    let hdrs;
    try {
      hdrs = parseLine(lines[0]).map(h => h.replace(/^["']|["']$/g, '').trim());
    } catch (e) {
      throw new Error(`Parse error in header row (line 1): ${e.message}`);
    }

    const rws = [];
    const seenKeys = new Set();
    let dupCount = 0;
    let nullCount = 0;

    for (let r = 1; r < lines.length; r++) {
      let vals;
      try {
        vals = parseLine(lines[r]);
      } catch (e) {
        throw new Error(`Parse error at line ${r + 1}: ${e.message}`);
      }
      if (vals.length !== hdrs.length) {
        throw new Error(`Parse error at line ${r + 1}: expected ${hdrs.length} columns (${hdrs.join(', ')}), but found ${vals.length} columns.`);
      }
      const obj = {};
      hdrs.forEach((h, idx) => {
        let val = vals[idx] !== undefined ? vals[idx].replace(/^["']|["']$/g, '').trim() : '';
        if (val === '' || val.toUpperCase() === 'NULL') {
          nullCount++;
          obj[h] = null;
        } else {
          const num = Number(val.replace(/[$,%]/g, ''));
          obj[h] = !isNaN(num) && val !== '' ? num : val;
        }
      });
      const keyVal = String(vals[0] || '');
      if (seenKeys.has(keyVal)) dupCount++;
      else seenKeys.add(keyVal);
      rws.push(obj);
    }

    return {
      headers: hdrs,
      rows: rws,
      stats: {
        totalRows: rws.length,
        duplicateKeys: dupCount,
        nullCount: nullCount,
      },
    };
  };

  const autoMapCsvColumns = React.useCallback((hdrs, rows, dimName, metName) => {
    if (!Array.isArray(hdrs) || hdrs.length === 0) return;
    const norm = (s) => String(s || '').toLowerCase().replace(/[^a-z0-9]/g, '');
    const dimLeaf = norm((dimName || '').split('.').pop());
    const dimFull = norm(dimName);
    const metLeaf = norm((metName || '').split('.').pop());

    const isColNumeric = (col) => {
      const sample = (rows || []).slice(0, 20).map((r) => r[col]).filter((v) => v !== null && v !== undefined && String(v).trim() !== '');
      return sample.length > 0 && sample.every((v) => typeof v === 'number' && !isNaN(v));
    };

    const matchedDim = hdrs.find((h) => {
      const nh = norm(h);
      return (dimLeaf && nh === dimLeaf) || (dimFull && nh === dimFull);
    });
    const matchedMet = hdrs.find((h) => metLeaf && norm(h) === metLeaf);

    const nextSlice = matchedDim || hdrs.find((h) => h !== matchedMet && !isColNumeric(h)) || hdrs[0];
    const nextMetric = matchedMet || hdrs.find((h) => h !== nextSlice && isColNumeric(h)) || (hdrs.length >= 2 ? hdrs[1] : hdrs[0]);

    setSliceCol(nextSlice || '');
    setMetricCol(nextMetric || '');
  }, []);

  const handleFileUpload = (file) => {
    if (!file) return;
    setError(null);
    setDiscrepancies(null);
    setUploadedFileName(file.name);
    setUploadTimestamp(new Date().toISOString());
    const reader = new FileReader();
    reader.onload = () => {
      const content = String(reader.result || '');
      setRawText(content);
      try {
        const parsed = parseDelimitedText(content);
        setHeaders(parsed.headers);
        setParsedRows(parsed.rows);
        setValidationReport(parsed.stats);
        autoMapCsvColumns(parsed.headers, parsed.rows, targetDimension, targetMetric || selectedMetric);
      } catch (err) {
        setError(err.message || 'Failed to parse file.');
        setParsedRows([]);
        setHeaders([]);
      }
    };
    reader.readAsText(file);
  };

  const handlePasteChange = (text) => {
    setRawText(text);
    setError(null);
    setDiscrepancies(null);
    if (!text.trim()) {
      setParsedRows([]);
      setHeaders([]);
      return;
    }
    setUploadedFileName('pasted_data.tsv');
    setUploadTimestamp(new Date().toISOString());
    try {
      const parsed = parseDelimitedText(text);
      setHeaders(parsed.headers);
      setParsedRows(parsed.rows);
      setValidationReport(parsed.stats);
      autoMapCsvColumns(parsed.headers, parsed.rows, targetDimension, targetMetric || selectedMetric);
    } catch (err) {
      setError(err.message || 'Failed to parse pasted data.');
      setParsedRows([]);
      setHeaders([]);
    }
  };

  const handleCompareDataset = async () => {
    if (parsedRows.length === 0) return;
    setRunning(true);
    setError(null);
    setDiscrepancies(null);
    try {
      const effectiveMetric = targetMetric || selectedMetric;
      if (!effectiveMetric) {
        throw new Error('Please select a target warehouse metric to reconcile.');
      }
      const effectiveDim = targetDimension;
      const effectiveView = targetView || readiness?.target?.semantic_view;
      if (!effectiveView) {
        throw new Error('Please select a target semantic model or view before running dataset reconciliation.');
      }
      if (!metricCol) {
        throw new Error('Please map the CSV Metric Value column.');
      }
      const badMetricVal = parsedRows
        .map((r) => r[metricCol])
        .find((v) => v !== null && v !== undefined && String(v).trim() !== '' && (typeof v !== 'number' || isNaN(v)));
      if (badMetricVal !== undefined) {
        throw new Error(`Selected metric value column '${metricCol}' is not numeric (found '${badMetricVal}'). Select a numeric value column before reconciling.`);
      }
      if (!sliceCol && effectiveDim) {
        throw new Error('Please map the CSV Slicing Key column for the selected dimension.');
      }
      const res = await authFetch('/api/reconciliation/golden-dataset/reconcile', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_id: projectId,
          metric_name: effectiveMetric,
          dimension_keys: effectiveDim ? [effectiveDim] : [],
          golden_rows: parsedRows,
          metric_column: metricCol,
          slice_column: sliceCol || undefined,
          target_view: effectiveView,
          target_platform: targetPlatform || 'SNOWFLAKE',
          tolerance_pct: !isNaN(parseFloat(tolerancePct)) ? parseFloat(tolerancePct) : 0.01,
          null_policy: nullPolicy,
          filename: uploadedFileName || (ingestMode === 'paste' ? 'pasted_data.tsv' : 'uploaded_dataset.csv'),
          upload_timestamp: uploadTimestamp || new Date().toISOString(),
        }),
      });

      const data = await safeJson(res);
      if (!res.ok) {
        throw new Error(data.detail || data.message || `Dataset reconciliation failed (${res.status})`);
      }

      setDiscrepancies(data);
    } catch (e) {
      setError(e.message || 'Comparison failed.');
    } finally {
      setRunning(false);
    }
  };

  const exportMismatchCsv = () => {
    const rows = discrepancies?.comparison_rows || parsedRows;
    if (!rows || rows.length === 0) return;
    const header = `${sliceCol || 'Key'},Golden_Value,Warehouse_Value,Abs_Delta,Delta_Pct,Verdict`;
    const body = rows.map(r => {
      const k = r.slice || r.key || r[sliceCol] || '';
      const gVal = r.dax_value ?? r.source_value ?? r[metricCol] ?? '';
      const wVal = r.sql_value ?? r.target_value ?? '';
      const absD = (r.absolute_delta !== null && r.absolute_delta !== undefined)
        ? Number(r.absolute_delta).toFixed(4)
        : (wVal !== '' && gVal !== '' ? Math.abs(Number(wVal) - Number(gVal)).toFixed(4) : '–');
      const pctD = (r.percentage_delta !== null && r.percentage_delta !== undefined)
        ? `${Number(r.percentage_delta).toFixed(4)}%`
        : '–';
      const v = r.status || (r.matched ? 'PASS' : 'FAIL');
      return `"${k}",${gVal},${wVal},${absD},${pctD},${v}`;
    }).join('\n');
    const blob = new Blob([`${header}\n${body}`], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `golden_dataset_reconciliation_${selectedMetric || 'metric'}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* Sub-mode Selector Bar */}
      <div style={{
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        padding: '10px 14px',
        borderRadius: 8,
        background: 'var(--bg-surface)',
        border: '1px solid var(--border-main)',
        flexWrap: 'wrap',
        gap: 8,
      }}>
        <div style={{ display: 'flex', gap: 8 }}>
          <button
            type="button"
            onClick={() => setIngestMode('upload')}
            style={{
              padding: '6px 14px',
              borderRadius: 6,
              fontSize: 12,
              fontWeight: 700,
              background: ingestMode === 'upload' ? 'var(--accent-blue)' : 'transparent',
              color: ingestMode === 'upload' ? '#fff' : 'var(--text-secondary)',
              border: ingestMode === 'upload' ? 'none' : '1px solid var(--border-main)',
              cursor: 'pointer',
              display: 'inline-flex',
              alignItems: 'center',
              gap: 6,
            }}
          >
            <Upload size={13} /> Option 1: Upload Power BI Web CSV
          </button>
          <button
            type="button"
            onClick={() => setIngestMode('paste')}
            style={{
              padding: '6px 14px',
              borderRadius: 6,
              fontSize: 12,
              fontWeight: 700,
              background: ingestMode === 'paste' ? 'var(--accent-blue)' : 'transparent',
              color: ingestMode === 'paste' ? '#fff' : 'var(--text-secondary)',
              border: ingestMode === 'paste' ? 'none' : '1px solid var(--border-main)',
              cursor: 'pointer',
              display: 'inline-flex',
              alignItems: 'center',
              gap: 6,
            }}
          >
            <FileText size={13} /> Option 2: Direct Raw Data Input
          </button>
        </div>

        <button
          type="button"
          onClick={() => setShowWebInstructions(!showWebInstructions)}
          style={{
            background: 'transparent',
            border: 'none',
            color: 'var(--accent-blue)',
            fontSize: 11.5,
            fontWeight: 600,
            cursor: 'pointer',
          }}
        >
          {showWebInstructions ? 'Hide Instructions' : 'How to export from Power BI Web?'}
        </button>
      </div>

      {/* Step by step Web Instructions Callout */}
      {showWebInstructions && (
        <div style={{
          padding: '12px 16px',
          borderRadius: 8,
          background: 'rgba(59, 130, 246, 0.05)',
          border: '1px solid rgba(59, 130, 246, 0.25)',
          fontSize: 12,
          lineHeight: 1.55,
          color: 'var(--text-secondary)',
        }}>
          <strong style={{ color: 'var(--text-primary)', display: 'block', marginBottom: 4 }}>
            Exporting Golden Baseline Data from Power BI Web (app.powerbi.com):
          </strong>
          <ol style={{ margin: 0, paddingLeft: 18 }}>
            <li>Navigate to your report on <strong>Power BI Service (app.powerbi.com)</strong>.</li>
            <li>On the visual displaying the target metric, click <strong>`...` (More options) &rarr; Export data</strong>.</li>
            <li>Select <strong>Summarized data &rarr; .csv</strong> format and save the file.</li>
            <li>Upload the file below or paste its contents to validate against your live {targetPlatform} semantic view.</li>
          </ol>
        </div>
      )}

      {/* Ingestion Panel */}
      <div style={{
        padding: 16,
        borderRadius: 8,
        background: 'var(--bg-surface)',
        border: '1px solid var(--border-main)',
        display: 'flex',
        flexDirection: 'column',
        gap: 12,
      }}>
        {ingestMode === 'upload' ? (
          <div>
            <label style={LABEL_STYLE}>Select Golden CSV / TSV File</label>
            <div style={{
              border: '2px dashed var(--border-main)',
              borderRadius: 8,
              padding: '24px 16px',
              textAlign: 'center',
              background: 'var(--bg-app)',
              cursor: 'pointer',
            }}>
              <Upload size={28} style={{ color: 'var(--accent-blue)', marginBottom: 8 }} />
              <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--text-primary)' }}>
                Click to browse or drop Power BI CSV export here
              </div>
              <div style={{ fontSize: 11, color: 'var(--text-tertiary)', marginTop: 2 }}>
                Supports .csv, .tsv, and .json exported datasets
              </div>
              <input
                type="file"
                accept=".csv,.tsv,.json"
                onChange={(e) => handleFileUpload(e.target.files?.[0])}
                style={{ marginTop: 12, fontSize: 11 }}
              />
            </div>
          </div>
        ) : (
          <div>
            <label style={LABEL_STYLE}>Paste Raw CSV / Tabular Text</label>
            <textarea
              rows={6}
              value={rawText}
              onChange={(e) => handlePasteChange(e.target.value)}
              placeholder="Paste comma-separated or tab-separated rows here:&#10;Account Name,Total Sales&#10;Acme Corp,1250000.45&#10;Fabrikam Inc,840200.12"
              style={{ ...INPUT_STYLE, fontFamily: 'monospace', fontSize: 11.5, resize: 'vertical' }}
            />
          </div>
        )}

        {/* Validation & Column Mapping Bar */}
        {headers.length > 0 && (
          <div style={{
            padding: 12,
            borderRadius: 6,
            background: 'var(--bg-surface-raised)',
            border: '1px solid var(--border-main)',
            display: 'flex',
            flexDirection: 'column',
            gap: 10,
          }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 12, fontSize: 12 }}>
                <span style={{ fontWeight: 700, color: '#22c55e', display: 'flex', alignItems: 'center', gap: 4 }}>
                  <CheckCircle2 size={13} /> {validationReport?.totalRows || parsedRows.length} Rows Parsed
                </span>
                <span style={{ color: 'var(--text-secondary)' }}>
                  Duplicate Keys: {validationReport?.duplicateKeys || 0}
                </span>
                <span style={{ color: 'var(--text-secondary)' }}>
                  NULL Values: {validationReport?.nullCount || 0}
                </span>
              </div>

              <button
                type="button"
                onClick={handleCompareDataset}
                disabled={running}
                style={{ ...BTN_PRIMARY, padding: '6px 14px', fontSize: 11.5 }}
              >
                {running ? 'Reconciling…' : 'Reconcile Dataset with Warehouse SQL'}
              </button>
            </div>

            {/* Column & Semantic Target Mapping Bar */}
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 10 }}>
              <div>
                <label style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-tertiary)', textTransform: 'uppercase', marginBottom: 2, display: 'block' }}>
                  Target Warehouse Metric
                </label>
                <select
                  value={targetMetric}
                  onChange={(e) => setTargetMetric(e.target.value)}
                  style={{ ...SELECT_STYLE, fontFamily: 'monospace' }}
                >
                  {availableMetrics.map(m => <option key={m} value={m}>{m}</option>)}
                </select>
              </div>
              <div>
                <label style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-tertiary)', textTransform: 'uppercase', marginBottom: 2, display: 'block' }}>
                  Target Warehouse Dimension
                </label>
                <select
                  value={targetDimension}
                  onChange={(e) => setTargetDimension(e.target.value)}
                  style={SELECT_STYLE}
                >
                  {availableDims.map(d => <option key={d.value} value={d.value}>{d.label}</option>)}
                </select>
              </div>
              <div>
                <label style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-tertiary)', textTransform: 'uppercase', marginBottom: 2, display: 'block' }}>
                  Map Slicing Key Column (CSV)
                </label>
                <select value={sliceCol} onChange={(e) => setSliceCol(e.target.value)} style={SELECT_STYLE}>
                  {headers.map(h => <option key={h} value={h}>{h}</option>)}
                </select>
              </div>
              <div>
                <label style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-tertiary)', textTransform: 'uppercase', marginBottom: 2, display: 'block' }}>
                  Map Metric Value Column (CSV)
                </label>
                <select value={metricCol} onChange={(e) => setMetricCol(e.target.value)} style={SELECT_STYLE}>
                  {headers.map(h => <option key={h} value={h}>{h}</option>)}
                </select>
              </div>
              <div>
                <label style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-tertiary)', textTransform: 'uppercase', marginBottom: 2, display: 'block' }}>
                  Tolerance & Null Policy
                </label>
                <div style={{ display: 'flex', gap: 6 }}>
                  <input
                    type="number"
                    step="0.001"
                    min="0"
                    value={tolerancePct}
                    onChange={(e) => setTolerancePct(e.target.value)}
                    style={{ ...INPUT_STYLE, width: 70, fontSize: 11, padding: '6px 8px', fontFamily: 'monospace' }}
                    title="Tolerance percentage"
                  />
                  <select
                    value={nullPolicy}
                    onChange={(e) => setNullPolicy(e.target.value)}
                    style={{ ...SELECT_STYLE, flex: 1, fontSize: 11, padding: '6px 8px' }}
                  >
                    <option value="STRICT_NULL">STRICT_NULL</option>
                    <option value="NULL_AS_ZERO">NULL_AS_ZERO</option>
                  </select>
                </div>
              </div>
            </div>
          </div>
        )}
      </div>

      {error && (
        <div style={{ padding: '10px 14px', borderRadius: 6, background: 'rgba(239, 68, 68, 0.1)', border: '1px solid rgba(239, 68, 68, 0.3)', color: 'var(--color-error)', fontSize: 12 }}>
          {error}
        </div>
      )}

      {/* Discrepancies Summary & Reconciliation Results */}
      {discrepancies && (
        <div style={{
          background: 'var(--bg-surface)',
          borderRadius: 8,
          border: '1px solid var(--border-main)',
          padding: 14,
          display: 'flex',
          flexDirection: 'column',
          gap: 12,
        }}>
          {/* Top Verdict Strip */}
          <div style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 10,
            paddingBottom: 10,
            borderBottom: '1px solid var(--border-main)',
          }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <span style={{
                padding: '4px 10px',
                borderRadius: 6,
                fontWeight: 700,
                fontSize: 12,
                background: discrepancies.verdict === 'PASS' ? 'rgba(16, 185, 129, 0.15)' : discrepancies.verdict === 'FAIL' ? 'rgba(239, 68, 68, 0.15)' : 'rgba(245, 158, 11, 0.15)',
                color: discrepancies.verdict === 'PASS' ? '#10b981' : discrepancies.verdict === 'FAIL' ? '#ef4444' : '#f59e0b',
                border: `1px solid ${discrepancies.verdict === 'PASS' ? '#10b981' : discrepancies.verdict === 'FAIL' ? '#ef4444' : '#f59e0b'}`,
              }}>
                {discrepancies.verdict}
              </span>
              <span style={{ fontSize: 13, fontWeight: 700, color: 'var(--text-primary)' }}>
                Golden Dataset Reconciliation Result
              </span>
              <span style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>
                Mode: {discrepancies.execution_mode || 'LIVE'}
              </span>
            </div>

            <button type="button" onClick={exportMismatchCsv} style={BTN_SECONDARY}>
              <Download size={12} /> Export Mismatch CSV
            </button>
          </div>

          {/* Audit Badge for Upload Source */}
          <div style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            padding: '8px 12px',
            borderRadius: 6,
            background: 'rgba(59, 130, 246, 0.08)',
            border: '1px solid rgba(59, 130, 246, 0.25)',
            fontSize: 11.5,
            color: '#60a5fa',
          }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <Upload size={13} />
              <span><strong>Source Mode:</strong> Offline Upload ({discrepancies.upload_filename || uploadedFileName || 'dataset.csv'} &bull; Uploaded {discrepancies.upload_timestamp ? new Date(discrepancies.upload_timestamp).toLocaleTimeString() : 'Just now'})</span>
            </div>
            <span style={{ color: 'var(--text-tertiary)', fontSize: 11 }}>Reconciled via bi_truth_comparison engine</span>
          </div>

          {discrepancies.reason && (
            <div style={{
              padding: '10px 14px',
              borderRadius: 6,
              background: discrepancies.verdict === 'NOT_COMPARABLE' ? 'rgba(245, 158, 11, 0.12)' : 'rgba(239, 68, 68, 0.12)',
              border: `1px solid ${discrepancies.verdict === 'NOT_COMPARABLE' ? 'rgba(245, 158, 11, 0.4)' : 'rgba(239, 68, 68, 0.4)'}`,
              color: discrepancies.verdict === 'NOT_COMPARABLE' ? '#f59e0b' : '#ef4444',
              fontSize: 12,
              display: 'flex',
              flexDirection: 'column',
              gap: 4,
            }}>
              <div style={{ fontWeight: 700, display: 'flex', alignItems: 'center', gap: 6 }}>
                <AlertTriangle size={14} />
                {discrepancies.verdict === 'NOT_COMPARABLE' ? 'Reconciliation Blocked / Incompatible' : 'Verification Issue'}
              </div>
              <div>{discrepancies.reason}</div>
              {discrepancies.sql_query_executed && (
                <div style={{ marginTop: 4, fontFamily: 'monospace', fontSize: 11, opacity: 0.85 }}>
                  Executed Query: {discrepancies.sql_query_executed}
                </div>
              )}
            </div>
          )}

          {/* KPI Stat Cards */}
          <div style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(130px, 1fr))',
            gap: 8,
          }}>
            <div style={{ padding: '8px 10px', background: 'var(--bg-surface-raised)', borderRadius: 6 }}>
              <div style={{ fontSize: 10, color: 'var(--text-tertiary)', fontWeight: 700 }}>MATCHED</div>
              <div style={{ fontSize: 14, fontWeight: 700, color: '#10b981' }}>{discrepancies.matched_rows ?? 0} / {discrepancies.total_golden_rows ?? parsedRows.length}</div>
            </div>
            <div style={{ padding: '8px 10px', background: 'var(--bg-surface-raised)', borderRadius: 6 }}>
              <div style={{ fontSize: 10, color: 'var(--text-tertiary)', fontWeight: 700 }}>MISMATCHED</div>
              <div style={{ fontSize: 14, fontWeight: 700, color: (discrepancies.mismatched_rows || 0) > 0 ? '#ef4444' : 'var(--text-primary)' }}>
                {discrepancies.mismatched_rows ?? 0}
              </div>
            </div>
            <div style={{ padding: '8px 10px', background: 'var(--bg-surface-raised)', borderRadius: 6 }}>
              <div style={{ fontSize: 10, color: 'var(--text-tertiary)', fontWeight: 700 }}>MISSING ROWS</div>
              <div style={{ fontSize: 14, fontWeight: 700, color: (discrepancies.missing_rows || 0) > 0 ? '#f59e0b' : 'var(--text-primary)' }}>
                {discrepancies.missing_rows ?? 0}
              </div>
            </div>
            <div style={{ padding: '8px 10px', background: 'var(--bg-surface-raised)', borderRadius: 6 }}>
              <div style={{ fontSize: 10, color: 'var(--text-tertiary)', fontWeight: 700 }}>AGGREGATE DELTA</div>
              <div style={{ fontSize: 14, fontWeight: 700, fontFamily: 'monospace', color: (discrepancies.aggregate_delta_pct || 0) > 0.01 ? '#ef4444' : '#10b981' }}>
                {discrepancies.aggregate_delta_pct !== null && discrepancies.aggregate_delta_pct !== undefined ? `${Number(discrepancies.aggregate_delta_pct).toFixed(4)}%` : '–'}
              </div>
            </div>
          </div>

          {/* Comparison Slices Table */}
          {discrepancies.comparison_rows && discrepancies.comparison_rows.length > 0 && (
            <div style={{ overflowX: 'auto', maxHeight: 300, border: '1px solid var(--border-main)', borderRadius: 6 }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 11.5 }}>
                <thead>
                  <tr style={{ background: 'var(--bg-app)', borderBottom: '1px solid var(--border-main)', textAlign: 'left' }}>
                    <th style={{ padding: '8px 10px', color: 'var(--text-secondary)' }}>Slice / Key</th>
                    <th style={{ padding: '8px 10px', color: 'var(--text-secondary)' }}>Golden Reference</th>
                    <th style={{ padding: '8px 10px', color: 'var(--text-secondary)' }}>Warehouse SQL</th>
                    <th style={{ padding: '8px 10px', color: 'var(--text-secondary)' }}>Abs Delta</th>
                    <th style={{ padding: '8px 10px', color: 'var(--text-secondary)' }}>Delta %</th>
                    <th style={{ padding: '8px 10px', color: 'var(--text-secondary)', textAlign: 'right' }}>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {discrepancies.comparison_rows.slice(0, 100).map((cr, idx) => {
                    const isMatch = cr.is_match !== undefined ? cr.is_match : Boolean(cr.status === 'MATCH' || cr.matched);
                    const status = cr.status || (isMatch ? 'PASS' : 'FAIL');
                    let badgeBg = 'rgba(16, 185, 129, 0.15)';
                    let badgeColor = '#10b981';
                    let label = 'PASS';
                    if (status === 'EXTRA_IN_SOURCE') {
                      badgeBg = 'rgba(245, 158, 11, 0.15)';
                      badgeColor = '#f59e0b';
                      label = 'EXTRA IN SOURCE';
                    } else if (status === 'EXTRA_IN_TARGET') {
                      badgeBg = 'rgba(168, 85, 247, 0.15)';
                      badgeColor = '#a855f7';
                      label = 'EXTRA IN TARGET';
                    } else if (!isMatch || status === 'MISMATCH' || status === 'FAIL') {
                      badgeBg = 'rgba(239, 68, 68, 0.15)';
                      badgeColor = '#ef4444';
                      label = 'FAIL';
                    }
                    return (
                      <tr key={idx} style={{ borderBottom: '1px solid var(--border-main)' }}>
                        <td style={{ padding: '6px 10px', fontWeight: 600, color: 'var(--text-primary)' }}>{cr.dimension_key || cr.slice || cr.key || '–'}</td>
                        <td style={{ padding: '6px 10px', fontFamily: 'monospace' }}>{cr.dax_value ?? cr.source_value ?? '–'}</td>
                        <td style={{ padding: '6px 10px', fontFamily: 'monospace' }}>{cr.sql_value ?? cr.target_value ?? '–'}</td>
                        <td style={{ padding: '6px 10px', fontFamily: 'monospace' }}>
                          {cr.absolute_delta !== null && cr.absolute_delta !== undefined ? Number(cr.absolute_delta).toFixed(4) : '–'}
                        </td>
                        <td style={{ padding: '6px 10px', fontFamily: 'monospace', color: isMatch ? '#10b981' : '#ef4444' }}>
                          {cr.percentage_delta !== null && cr.percentage_delta !== undefined ? `${Number(cr.percentage_delta).toFixed(4)}%` : '–'}
                        </td>
                        <td style={{ padding: '6px 10px', textAlign: 'right' }}>
                          <span style={{
                            padding: '2px 8px',
                            borderRadius: 4,
                            fontSize: 10,
                            fontWeight: 700,
                            background: badgeBg,
                            color: badgeColor,
                            border: `1px solid ${badgeColor}33`,
                          }}>
                            {label}
                          </span>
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

      {/* Raw Preview Table (if not yet reconciled or toggled) */}
      {!discrepancies && parsedRows.length > 0 && (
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
            <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-primary)' }}>
              Golden Dataset Preview ({parsedRows.length} rows parsed)
            </span>
            <button type="button" onClick={exportMismatchCsv} style={BTN_SECONDARY}>
              <Download size={12} /> Export CSV
            </button>
          </div>

          <div style={{ overflowX: 'auto', maxHeight: 300 }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
              <thead>
                <tr style={{ background: 'var(--bg-app)', borderBottom: '1px solid var(--border-main)', textAlign: 'left' }}>
                  <th style={{ padding: '8px 12px', fontWeight: 700, color: 'var(--text-secondary)' }}>Row #</th>
                  {headers.map(h => (
                    <th key={h} style={{ padding: '8px 12px', fontWeight: 700, color: 'var(--text-secondary)' }}>{h}</th>
                  ))}
                  <th style={{ padding: '8px 12px', fontWeight: 700, color: 'var(--text-secondary)', textAlign: 'right' }}>Status</th>
                </tr>
              </thead>
              <tbody>
                {parsedRows.slice(0, 50).map((r, i) => (
                  <tr key={i} style={{ borderBottom: '1px solid var(--border-main)' }}>
                    <td style={{ padding: '6px 12px', color: 'var(--text-tertiary)', fontSize: 11 }}>{i + 1}</td>
                    {headers.map(h => (
                      <td key={h} style={{ padding: '6px 12px', fontFamily: typeof r[h] === 'number' ? 'monospace' : 'inherit' }}>
                        {r[h] === null ? <span style={{ color: 'var(--text-tertiary)', fontStyle: 'italic' }}>NULL</span> : String(r[h])}
                      </td>
                    ))}
                    <td style={{ padding: '6px 12px', textAlign: 'right' }}>
                      <span style={{
                        padding: '1px 6px',
                        borderRadius: 3,
                        fontSize: 10,
                        fontWeight: 700,
                        background: 'rgba(34, 197, 94, 0.15)',
                        color: '#22c55e',
                      }}>
                        PARSED
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
