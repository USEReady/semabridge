import React, { useState } from 'react';
import { Shield, RefreshCw, AlertTriangle, AlertCircle, CheckCircle2, ChevronDown, ChevronRight } from 'lucide-react';
import { BTN_PRIMARY, BTN_SECONDARY } from './comparatorUtils';
import { authFetch, safeJson } from '../../utils/api';

export default function QualityLinterTab({ projectId }) {
  const [running, setRunning] = useState(false);
  const [filter, setFilter] = useState('ALL'); // 'ALL' | 'BREAKING' | 'WARNING'
  const [report, setReport] = useState(null);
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
    } catch (e) {
      setError(e.message || 'Linter execution failed.');
    } finally {
      setRunning(false);
    }
  };

  const issues = report?.issues || [];
  const breakingIssues = issues.filter(i => i.severity === 'ERROR' || i.severity === 'BREAKING');
  const warningIssues = issues.filter(i => i.severity === 'WARNING' || i.severity === 'WARN');
  const filtered = filter === 'ALL' ? issues : filter === 'BREAKING' ? breakingIssues : warningIssues;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* Top Action & Filter Bar */}
      <div style={{
        padding: '12px 16px',
        borderRadius: 8,
        background: 'var(--bg-surface)',
        border: '1px solid var(--border-main)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        flexWrap: 'wrap',
        gap: 10,
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <Shield size={18} style={{ color: 'var(--accent-blue)' }} />
          <div>
            <div style={{ fontSize: 13, fontWeight: 700, color: 'var(--text-primary)' }}>
              Semantic Quality &amp; Governance Linter
            </div>
            <div style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>
              Inspects missing descriptions, naming standards, duplicate measures, and broken references.
            </div>
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <button
            type="button"
            onClick={handleRunLinter}
            disabled={running}
            style={BTN_PRIMARY}
          >
            {running ? <RefreshCw size={13} className="animate-spin" /> : <Shield size={13} />}
            {running ? 'Linting Semantic Model…' : 'Run Quality Linter'}
          </button>
        </div>
      </div>

      {error && (
        <div style={{ padding: '10px 14px', borderRadius: 6, background: 'rgba(239, 68, 68, 0.1)', border: '1px solid rgba(239, 68, 68, 0.3)', color: 'var(--color-error)', fontSize: 12 }}>
          {error}
        </div>
      )}

      {/* Summary KPI Pills */}
      {report && (
        <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
          <button
            type="button"
            onClick={() => setFilter('ALL')}
            style={{
              padding: '6px 14px',
              borderRadius: 6,
              fontSize: 11.5,
              fontWeight: 700,
              background: filter === 'ALL' ? 'var(--bg-surface-raised)' : 'transparent',
              border: '1px solid var(--border-main)',
              color: 'var(--text-primary)',
              cursor: 'pointer',
            }}
          >
            All Findings ({issues.length})
          </button>
          <button
            type="button"
            onClick={() => setFilter('BREAKING')}
            style={{
              padding: '6px 14px',
              borderRadius: 6,
              fontSize: 11.5,
              fontWeight: 700,
              background: filter === 'BREAKING' ? 'rgba(239, 68, 68, 0.15)' : 'transparent',
              border: '1px solid rgba(239, 68, 68, 0.35)',
              color: '#ef4444',
              cursor: 'pointer',
            }}
          >
            {breakingIssues.length} Breaking
          </button>
          <button
            type="button"
            onClick={() => setFilter('WARNING')}
            style={{
              padding: '6px 14px',
              borderRadius: 6,
              fontSize: 11.5,
              fontWeight: 700,
              background: filter === 'WARNING' ? 'rgba(234, 179, 8, 0.15)' : 'transparent',
              border: '1px solid rgba(234, 179, 8, 0.35)',
              color: '#eab308',
              cursor: 'pointer',
            }}
          >
            {warningIssues.length} Warnings
          </button>
        </div>
      )}

      {/* Findings List */}
      <div style={{
        background: 'var(--bg-surface)',
        borderRadius: 8,
        border: '1px solid var(--border-main)',
        overflow: 'hidden',
      }}>
        <div style={{ padding: '10px 14px', background: 'var(--bg-surface-raised)', borderBottom: '1px solid var(--border-main)', fontSize: 12, fontWeight: 700 }}>
          Linter Findings ({filtered.length})
        </div>

        {filtered.length > 0 ? (
          <div style={{ display: 'flex', flexDirection: 'column' }}>
            {filtered.map((iss, idx) => (
              <div key={idx} style={{ padding: '12px 16px', borderBottom: '1px solid var(--border-main)', display: 'flex', alignItems: 'flex-start', gap: 12 }}>
                {iss.severity === 'ERROR' || iss.severity === 'BREAKING' ? (
                  <AlertCircle size={18} style={{ color: '#ef4444', flexShrink: 0, marginTop: 2 }} />
                ) : (
                  <AlertTriangle size={18} style={{ color: '#eab308', flexShrink: 0, marginTop: 2 }} />
                )}
                <div style={{ flex: 1 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <span style={{ fontSize: 12.5, fontWeight: 700, color: 'var(--text-primary)' }}>
                      {iss.target_name || iss.object_name || iss.rule_id || 'Semantic Object'}
                    </span>
                    <span style={{
                      padding: '1px 6px',
                      borderRadius: 3,
                      fontSize: 10,
                      fontWeight: 700,
                      background: iss.severity === 'ERROR' ? 'rgba(239, 68, 68, 0.15)' : 'rgba(234, 179, 8, 0.15)',
                      color: iss.severity === 'ERROR' ? '#ef4444' : '#eab308',
                    }}>
                      {iss.severity}
                    </span>
                    <span style={{ fontSize: 11, color: 'var(--text-tertiary)', fontFamily: 'monospace' }}>
                      {iss.rule_id}
                    </span>
                  </div>
                  <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginTop: 4 }}>
                    {iss.message || iss.description}
                  </div>
                  {iss.recommended_action && (
                    <div style={{ fontSize: 11, color: 'var(--accent-blue)', marginTop: 4 }}>
                      <strong>Recommendation:</strong> {iss.recommended_action}
                    </div>
                  )}
                </div>
              </div>
            ))}
          </div>
        ) : (
          <div style={{ padding: 32, textAlign: 'center', color: 'var(--text-tertiary)', fontSize: 12 }}>
            {report ? 'All semantic definitions and quality rules pass with zero violations!' : 'Click "Run Quality Linter" to inspect definitions, descriptions, and naming standards.'}
          </div>
        )}
      </div>
    </div>
  );
}
