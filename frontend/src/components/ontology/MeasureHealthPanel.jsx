/**
 * Measure health (Databricks): per measure three independent answers -- how it was
 * converted, whether it is deployed and verified, and whether its numbers match Power
 * BI (BI-Truth; direct SQL and Genie kept apart, "re-test" when the measure changed).
 * "Run in Databricks" runs the deployed measure's total read-only.
 */
import { useEffect, useMemo, useState } from 'react';
import { authFetch } from '../../utils/api';
import { CONVERSION, DEPLOYMENT, NUMBERS, checkLine, healthSummary, leftOutText } from '../../utils/measureHealth.js';
import { INPUT_STYLE, MONO, BTN_SM } from './styles';
import { Pill } from './ui';

function Answer({ map, state, title }) {
  const a = map[state] || { tone: 'n', text: state || '—' };
  return <span title={title}><Pill tone={a.tone}>{a.text}</Pill></span>;
}

function RunButton({ projectId, measure }) {
  const [state, setState] = useState({ busy: false, value: null, error: '' });
  const run = async () => {
    setState({ busy: true, value: null, error: '' });
    try {
      const res = await authFetch(`/api/bi-truth/databricks/run-measure?project_id=${encodeURIComponent(projectId)}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ measure }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof body.detail === 'string' ? body.detail : `HTTP ${res.status}`);
      if (body.error) throw new Error(body.error);
      const first = (body.rows || [])[0] || {};
      setState({ busy: false, value: first.value ?? Object.values(first)[0] ?? '(no rows)', error: '' });
    } catch (err) {
      setState({ busy: false, value: null, error: err?.message || 'Could not run' });
    }
  };
  return (
    <span style={{ display: 'inline-flex', gap: 6, alignItems: 'center' }}>
      <button type="button" style={BTN_SM} disabled={state.busy} onClick={run}>{state.busy ? 'Running…' : 'Run in Databricks'}</button>
      {state.value !== null && <code style={{ fontFamily: MONO, fontSize: 11.5 }}>{String(state.value)}</code>}
      {state.error && <span style={{ fontSize: 11, color: 'var(--color-error)' }}>{state.error}</span>}
    </span>
  );
}

export default function MeasureHealthPanel({ projectId }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');
  useEffect(() => {
    if (!projectId) return undefined;
    let alive = true;
    authFetch(`/api/ontology/projects/${encodeURIComponent(projectId)}/measure-health`)
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`HTTP ${res.status}`))))
      .then((d) => { if (alive) { setData(d); setError(''); } })
      .catch((err) => { if (alive) setError(`Measure health could not be loaded (${err.message}).`); });
    return () => { alive = false; };
  }, [projectId]);

  const measures = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (data?.measures || []).filter((m) => !q || m.name.toLowerCase().includes(q));
  }, [data, query]);
  if (!projectId) return null;
  if (error) return <div style={{ fontSize: 12, color: 'var(--color-error)' }}>{error}</div>;
  if (!data) return <div style={{ fontSize: 12, color: 'var(--text-tertiary)' }}>Loading measure health…</div>;
  const s = healthSummary(data.measures);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div style={{ fontSize: 12.5, color: 'var(--text-secondary)' }}>
        {s.total} measures · {s.verified} deployed and verified · {s.approximate} approximate · {s.left_out} left out ·
        {' '}{s.matches} match Power BI · {s.differs} differ · {s.stale} need a re-test · {s.not_checked} not checked
      </div>
      <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search measures"
        style={{ ...INPUT_STYLE, maxWidth: 280 }} />
      {(data.notes || []).map((n) => <div key={n} style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>{n}</div>)}
      {measures.map((m) => (
        <div key={m.name} style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--border-main)', background: 'var(--bg-surface)', display: 'flex', flexDirection: 'column', gap: 6 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 13, fontWeight: 600, minWidth: 160 }}>{m.name}</span>
            <Answer map={CONVERSION} state={m.conversion.state} title="How SemaBridge converted it" />
            <Answer map={DEPLOYMENT} state={m.deployment.state} title="Planned, deployed, verified" />
            <Answer map={NUMBERS} state={m.numbers.state} title="BI-Truth against Power BI" />
            <span style={{ flex: 1 }} />
            {m.deployment.state === 'verified' || m.deployment.state === 'partly_verified'
              ? <RunButton projectId={projectId} measure={m.name} /> : null}
          </div>
          {m.conversion.state === 'left_out' && (
            <div style={{ fontSize: 12, color: 'var(--text-secondary)' }}>{leftOutText(m.conversion)}</div>
          )}
          {(m.numbers.checks || []).map((c) => (
            <div key={`${c.context}-${c.run_id}`} style={{ fontSize: 11.5, color: c.stale ? 'var(--color-warning)' : 'var(--text-secondary)' }}>
              {checkLine(c)}{c.stale ? ` · ${c.stale}` : ''}{c.ran_at ? ` · ${new Date(c.ran_at).toLocaleDateString()}` : ''}
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}
