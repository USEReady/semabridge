/**
 * F2 (display only): what a deploy of the model's current plan would change, per view,
 * and -- separately -- what changed in the Power BI model since the last deploy.
 * Deploy decisions are not affected by anything shown here.
 */
import { useEffect, useState } from 'react';
import { api } from '../../utils/api';
import { modelSection, targetHeadline, targetLines } from '../../utils/changeSummary';
import { card, faint, lbl, muted } from './projectStyles';

const TONE = { ok: 'var(--color-success)', warn: 'var(--color-warning)', n: 'var(--text-secondary)' };

export default function ChangeSummary({ projectId, modelKey = '', refreshKey = 0 }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let alive = true;
    api.getProjectCheckChanges(projectId, modelKey)
      .then((d) => { if (alive) { setData(d); setError(''); } })
      .catch((err) => { if (alive) setError(err?.message || 'The changes could not be read.'); });
    return () => { alive = false; };
  }, [projectId, modelKey, refreshKey]);

  if (error) return <div style={{ ...card, ...muted, color: 'var(--color-error)' }}>{error}</div>;
  if (!data || data.status === 'no_plan') return null;
  if (data.status !== 'ok') return <div style={{ ...card, ...muted }}>{data.message || 'The changes are not available.'}</div>;

  const head = targetHeadline(data.target);
  const lines = targetLines(data.target);
  const model = modelSection(data.model);
  return (
    <div style={{ ...card, gap: 6 }}>
      <span style={lbl}>What changed since the last deploy</span>
      <span style={{ fontSize: 12.5, color: TONE[head.tone] || TONE.n }}>{head.text}</span>
      {lines.length > 0 && (
        <ul style={{ margin: 0, paddingLeft: 18, display: 'flex', flexDirection: 'column', gap: 2 }}>
          {lines.map((l) => <li key={l} style={muted}>{l}</li>)}
        </ul>
      )}
      {(model.text || model.lines.length > 0) && (
        <div style={{ borderTop: '1px solid var(--border-light)', paddingTop: 6, display: 'flex', flexDirection: 'column', gap: 2 }}>
          <span style={faint}>{model.text}</span>
          {model.lines.map((l) => <span key={l} style={muted}>{l}</span>)}
        </div>
      )}
    </div>
  );
}
