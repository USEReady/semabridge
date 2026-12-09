/**
 * Drift (read-only): were the deployed metric views changed in Databricks outside
 * SemaBridge? Run on request (it reads Unity Catalog). Nothing is written or repaired.
 */
import { useState } from 'react';
import { api } from '../../utils/api';
import { DRIFT_TEXT, driftHeadline } from '../../utils/drift';
import { btnSmall, card, faint, lbl, muted } from './projectStyles';
import { Pill } from './projectUi';

export default function DriftCheck({ projectId, modelKey = '' }) {
  const [state, setState] = useState({ busy: false, data: null, error: '' });
  const run = async () => {
    setState({ busy: true, data: null, error: '' });
    try {
      setState({ busy: false, data: await api.getDatabricksDrift(projectId, modelKey), error: '' });
    } catch (err) {
      setState({ busy: false, data: null, error: err?.message || 'The check failed.' });
    }
  };
  const head = state.data ? driftHeadline(state.data) : null;
  return (
    <div style={{ ...card, gap: 6 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <span style={lbl}>Changed in Databricks?</span>
        <span style={{ flex: 1 }} />
        <button type="button" style={btnSmall} disabled={state.busy} onClick={run}>
          {state.busy ? 'Checking…' : 'Check now'}
        </button>
      </div>
      {!state.data && !state.error && <span style={faint}>Compares each deployed view in Unity Catalog with what SemaBridge deployed. Read-only.</span>}
      {state.error && <span style={{ ...muted, color: 'var(--color-error)' }}>{state.error}</span>}
      {head && <span style={{ fontSize: 12.5, color: head.tone === 'ok' ? 'var(--color-success)' : 'var(--color-warning)' }}>{head.text}</span>}
      {(state.data?.views || []).filter((v) => v.status !== 'in_sync').map((v) => (
        <div key={v.fqn} style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12 }}>
          <Pill tone={DRIFT_TEXT[v.status]?.tone || 'n'}>{DRIFT_TEXT[v.status]?.label || v.status}</Pill>
          <code>{v.fqn}</code>
          <span style={faint}>{v.detail}</span>
        </div>
      ))}
    </div>
  );
}
