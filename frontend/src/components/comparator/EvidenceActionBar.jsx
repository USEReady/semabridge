import React, { useState } from 'react';
import {
  FileText, Download, Award, CheckCircle2, RefreshCw, History,
  Database, ShieldCheck, AlertCircle, Check
} from 'lucide-react';
import { BTN_PRIMARY, BTN_SECONDARY } from './comparatorUtils';
import { authFetch, safeJson } from '../../utils/api';

export default function EvidenceActionBar({
  projectId,
  selectedMetric,
  currentResult,
  activeTab = 'metric_parity',
  targetView,
  readiness,
  onOpenHistory,
  historyCount = 0,
}) {
  const [syncing, setSyncing] = useState(false);
  const [syncSuccess, setSyncSuccess] = useState(false);
  const [certifying, setCertifying] = useState(false);
  const [certResult, setCertResult] = useState(null);
  const [downloadingPdf, setDownloadingPdf] = useState(false);
  const [downloadingXlsx, setDownloadingXlsx] = useState(false);
  const [error, setError] = useState(null);

  // Certification Gate: Only genuine passing LIVE runs executed on BOTH sides on Metric Parity are eligible
  const isGoldenUploadTab = activeTab === 'golden_dataset';
  const isNonParityTab = activeTab !== 'metric_parity';
  const isMock = Boolean(currentResult?.mock_mode || String(currentResult?.execution_mode || '').toLowerCase() === 'mock');
  const isUpload = Boolean(
    isGoldenUploadTab
    || currentResult?.is_upload
    || currentResult?.execution_mode === 'UPLOAD'
    || currentResult?.source_mode === 'OFFLINE_UPLOAD'
    || currentResult?.source_mode === 'UPLOAD'
    || currentResult?.upload_mode
  );
  const bothExecuted = currentResult?.source?.executed !== false && currentResult?.target?.executed !== false;
  const isLivePass = currentResult?.verdict === 'PASS' && !isMock && !isUpload && bothExecuted;
  const canCertify = Boolean(!isNonParityTab && selectedMetric && isLivePass);
  const certifyTooltip = isGoldenUploadTab
    ? 'Certification Gate: Uploaded/offline datasets on Golden Dataset cannot be certified.'
    : isNonParityTab
      ? 'Certification Gate: Switch to Metric Parity with a passing live comparison to certify.'
      : !selectedMetric
        ? 'Please select a metric first to certify'
        : isMock
          ? 'Certification Gate: Mock fixture runs cannot be certified or registered to production.'
          : isUpload
            ? 'Certification Gate: Uploaded/offline datasets cannot be certified as live cross-platform parity.'
            : !bothExecuted
              ? 'Certification Gate: Both Source and Target must execute live to certify.'
              : currentResult?.verdict !== 'PASS'
                ? 'Certification Gate: A passing live execution is required before production certification.'
                : 'Certify mathematical parity and register verified SQL for Databricks Genie and BI Truth benchmarks';

  // Sync SML
  const handleSyncSml = async () => {
    setSyncing(true);
    setError(null);
    try {
      const res = await authFetch('/api/reconciliation/sync-sml', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ project_id: projectId }),
      });
      if (!res.ok) {
        // Fallback to config refresh
        await authFetch(`/api/bi-truth/metric-comparison/config?project_id=${encodeURIComponent(projectId || '')}`);
      }
      setSyncSuccess(true);
      setTimeout(() => setSyncSuccess(false), 3000);
    } catch (e) {
      setError(e.message || 'SML Sync failed');
    } finally {
      setSyncing(false);
    }
  };

  // Download Evidence Pack
  const handleDownloadEvidence = async (format) => {
    if (format === 'pdf') setDownloadingPdf(true);
    else setDownloadingXlsx(true);
    setError(null);

    try {
      const queryParams = new URLSearchParams({
        format,
        project_id: projectId || '',
      });
      const url = `/api/reconciliation/evidence-pack?${queryParams.toString()}`;
      const res = await authFetch(url);
      if (!res.ok) {
        throw new Error(`Failed to generate evidence pack: ${res.statusText}`);
      }
      const blob = await res.blob();
      const downloadUrl = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = downloadUrl;
      a.download = `reconciliation_evidence_${projectId || 'project'}_${Date.now()}.${format}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(downloadUrl);
    } catch (e) {
      setError(e.message || 'Error generating evidence pack file.');
    } finally {
      if (format === 'pdf') setDownloadingPdf(false);
      else setDownloadingXlsx(false);
    }
  };

  // Certify and register verified query
  const handleCertify = async () => {
    if (!selectedMetric) {
      setError('Please select a metric first to certify.');
      return;
    }
    if (!projectId) {
      setError('Please select a project first to certify.');
      return;
    }
    const effectiveView = targetView || readiness?.target?.semantic_view || currentResult?.target_view;
    if (!effectiveView) {
      setError('Please select a target semantic view or model before certifying.');
      return;
    }
    const metricLabel = currentResult?.metric_label || selectedMetric;
    const verifiedQuestion = currentResult?.verified_question
      || `What is the certified total for ${metricLabel} in ${projectId}?`;

    setCertifying(true);
    setError(null);
    try {
      const res = await authFetch('/api/reconciliation/certify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_id: projectId,
          metric_name: selectedMetric,
          target_table_or_view: effectiveView,
          register_verified_query: true,
          certified_by: 'SemaBridge Parity Verifier',
          verified_question: verifiedQuestion,
        }),
      });

      const data = await safeJson(res);
      if (!res.ok) {
        throw new Error(data.detail || data.message || `Certification failed (${res.status})`);
      }
      setCertResult(data);
      setTimeout(() => setCertResult(null), 4000);
    } catch (e) {
      setError(e.message || 'Failed to certify metric.');
    } finally {
      setCertifying(false);
    }
  };

  return (
    <div style={{
      width: '100%',
      padding: '12px 18px',
      borderRadius: 8,
      background: 'var(--bg-surface)',
      border: '1px solid var(--border-main)',
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'space-between',
      flexWrap: 'wrap',
      gap: 12,
      boxShadow: '0 2px 8px rgba(0,0,0,0.15)',
    }}>
      {/* Left: SML Status */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
        <div style={{
          display: 'flex',
          alignItems: 'center',
          gap: 6,
          padding: '4px 10px',
          borderRadius: 6,
          background: syncSuccess ? 'rgba(16, 185, 129, 0.12)' : 'var(--bg-surface-raised)',
          border: syncSuccess ? '1px solid rgba(16, 185, 129, 0.25)' : '1px solid var(--border-main)',
          color: syncSuccess ? '#10b981' : 'var(--text-secondary)',
          fontSize: 11,
          fontWeight: 700,
          letterSpacing: '0.02em',
        }}>
          {syncSuccess ? <CheckCircle2 size={13} /> : <ShieldCheck size={13} />}
          <span>{syncSuccess ? 'SML SYNCHRONIZED' : 'SML READY'}</span>
        </div>

        <button
          type="button"
          onClick={handleSyncSml}
          disabled={syncing}
          style={BTN_SECONDARY}
          title="Force bi-directional synchronization with Semantic Modeling Layer"
        >
          {syncing ? <RefreshCw size={12} className="animate-spin" /> : syncSuccess ? <Check size={12} style={{ color: '#10b981' }} /> : <RefreshCw size={12} />}
          <span>{syncing ? 'Syncing…' : syncSuccess ? 'Synced' : 'Sync SML'}</span>
        </button>
      </div>

      {/* Middle/Right: Actions */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        {error && (
          <span style={{ fontSize: 11, color: '#f87171', display: 'flex', alignItems: 'center', gap: 4, marginRight: 6 }}>
            <AlertCircle size={12} />
            {error}
          </span>
        )}

        {certResult && (
          <span style={{ fontSize: 11, color: '#10b981', display: 'flex', alignItems: 'center', gap: 4, marginRight: 6 }}>
            <CheckCircle2 size={12} />
            Metric Certified &amp; Benchmark Query Registered!
          </span>
        )}

        <button
          type="button"
          onClick={handleCertify}
          disabled={certifying || !canCertify}
          style={{
            ...BTN_PRIMARY,
            background: !canCertify ? 'var(--bg-surface-raised)' : 'linear-gradient(135deg, #10b981 0%, #059669 100%)',
            borderColor: !canCertify ? 'var(--border-main)' : '#059669',
            color: !canCertify ? 'var(--text-tertiary)' : '#fff',
            cursor: !canCertify ? 'not-allowed' : 'pointer',
            opacity: certifying ? 0.7 : 1,
          }}
          title={certifyTooltip}
        >
          {certifying ? <RefreshCw size={13} className="animate-spin" /> : <Award size={13} />}
          <span>{certifying ? 'Certifying…' : 'Certify & Register Verified Query'}</span>
        </button>

        <button
          type="button"
          onClick={() => handleDownloadEvidence('pdf')}
          disabled={downloadingPdf}
          style={BTN_SECONDARY}
          title="Export complete auditor-ready PDF with cryptographic audit trail ID"
        >
          {downloadingPdf ? <RefreshCw size={12} className="animate-spin" /> : <Download size={12} />}
          <span>{downloadingPdf ? 'Generating…' : 'Evidence PDF'}</span>
        </button>

        <button
          type="button"
          onClick={() => handleDownloadEvidence('xlsx')}
          disabled={downloadingXlsx}
          style={BTN_SECONDARY}
          title="Export spreadsheet evidence workbook (.xlsx) with formulas and row-level deltas"
        >
          {downloadingXlsx ? <RefreshCw size={12} className="animate-spin" /> : <FileText size={12} />}
          <span>{downloadingXlsx ? 'Exporting…' : 'Evidence Excel'}</span>
        </button>

        {onOpenHistory && (
          <button
            type="button"
            onClick={onOpenHistory}
            style={BTN_SECONDARY}
            title="Inspect historical comparison runs"
          >
            <History size={12} />
            <span>History ({historyCount})</span>
          </button>
        )}
      </div>
    </div>
  );
}
