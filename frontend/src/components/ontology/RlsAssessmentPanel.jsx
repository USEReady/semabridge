/**
 * RLS migration assessment (Databricks, read-only): how each Power BI role would map to
 * Unity Catalog row filters. SQL is shown only when the translation is complete;
 * otherwise candidate filters and what is still unresolved. SemaBridge never applies
 * security changes -- the data owner reviews and runs any SQL.
 */
import { useEffect, useState } from 'react';
import { api, authFetch } from '../../utils/api';
import { BTN_SM, INPUT_STYLE, MONO } from './styles';
import { Pill } from './ui';

const STATUS = {
  sql_preview: { tone: 'ok', text: 'Complete: SQL preview' },
  candidate: { tone: 'warn', text: 'Candidate: unresolved items' },
  unresolved: { tone: 'bad', text: 'Cannot be translated yet' },
};

export default function RlsAssessmentPanel({ projectId }) {
  const [models, setModels] = useState(null);
  const [modelKey, setModelKey] = useState('');
  const [groups, setGroups] = useState({});
  const [data, setData] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!projectId) return undefined;
    let alive = true;
    api.getProjectCheck(projectId)
      .then((s) => { if (alive) { setModels(s.models || []); setModelKey((s.models || [])[0]?.model_key || ''); } })
      .catch(() => { if (alive) setModels([]); });
    return () => { alive = false; };
  }, [projectId]);

  const run = async () => {
    setBusy(true);
    setError('');
    try {
      const res = await authFetch(`/api/projects/${encodeURIComponent(projectId)}/databricks/rls-assessment`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ model_subdir: modelKey, group_mapping: groups }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof body.detail === 'string' ? body.detail : `HTTP ${res.status}`);
      setData(body);
    } catch (err) {
      setError(err?.message || 'The assessment failed.');
    } finally {
      setBusy(false);
    }
  };

  if (!projectId) return null;
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10, fontSize: 12 }}>
      <div style={{ color: 'var(--text-secondary)' }}>
        How the Power BI roles would map to Unity Catalog row filters. Read-only: nothing is applied. A filter on one
        table is not, by itself, equivalent security.
      </div>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        {(models || []).length > 1 && (
          <select value={modelKey} onChange={(e) => { setModelKey(e.target.value); setData(null); }} style={INPUT_STYLE}>
            {models.map((m) => <option key={m.model_key || '_'} value={m.model_key}>{m.label}</option>)}
          </select>
        )}
        <button type="button" style={BTN_SM} disabled={busy} onClick={run}>{busy ? 'Assessing…' : data ? 'Assess again' : 'Assess roles'}</button>
      </div>
      {error && <div style={{ color: 'var(--color-error)' }}>{error}</div>}
      {data?.note && <div style={{ color: 'var(--text-tertiary)' }}>{data.note}</div>}
      {(data?.roles || []).length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
          <b>Databricks group per role</b>
          {data.roles.map((r) => (
            <div key={r.role} style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              <span style={{ minWidth: 140 }}>{r.role}</span>
              <input value={groups[r.role] || ''} placeholder="account group name" style={{ ...INPUT_STYLE, maxWidth: 240 }}
                onChange={(e) => setGroups((g) => ({ ...g, [r.role]: e.target.value }))} />
              {(r.notes || []).filter((n) => n.startsWith('object-level')).map((n) => (
                <span key={n} style={{ color: 'var(--color-warning)' }}>{n}</span>
              ))}
            </div>
          ))}
        </div>
      )}
      {(data?.tables || []).map((t) => (
        <div key={t.table} style={{ padding: '8px 10px', borderRadius: 8, border: '1px solid var(--border-main)', display: 'flex', flexDirection: 'column', gap: 4 }}>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            <b>{t.table}</b>
            {t.uc_table && <code style={{ fontFamily: MONO }}>{t.uc_table}</code>}
            <Pill tone={STATUS[t.status]?.tone || 'n'}>{STATUS[t.status]?.text || t.status}</Pill>
          </div>
          {(t.candidates || []).map((c) => (
            <div key={c.role} style={{ color: 'var(--text-secondary)' }}>
              {c.role}: <code style={{ fontFamily: MONO }}>{c.dax}</code>{c.predicate ? <> → <code style={{ fontFamily: MONO }}>{c.predicate}</code></> : ' (not translated)'}
            </div>
          ))}
          {(t.unresolved || []).map((u) => <div key={u} style={{ color: 'var(--color-warning)' }}>• {u}</div>)}
          {t.sql_preview && (
            <details>
              <summary style={{ cursor: 'pointer' }}>SQL preview (for the data owner; not run)</summary>
              <pre style={{ fontFamily: MONO, fontSize: 11, whiteSpace: 'pre-wrap', margin: '4px 0 0' }}>{t.sql_preview}</pre>
            </details>
          )}
        </div>
      ))}
    </div>
  );
}
