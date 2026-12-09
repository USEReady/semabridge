/**
 * Reverse sync (Databricks): changes made to the deployed metric views in Databricks,
 * proposed back to Power BI upgrade-only. Additions, descriptions and synonyms can be
 * applied to a PBIP folder (the existing apply, never deleting); a changed or removed
 * expression is only reported for review.
 */
import { useEffect, useState } from 'react';
import { api, authFetch } from '../../utils/api';
import { btn, btnPrimary, card, faint, lbl, muted } from './projectStyles';
import { Pill } from './projectUi';

const ACTION = {
  ADD_MEASURE: { tone: 'info', text: 'Add measure' },
  UPDATE_DESCRIPTION: { tone: 'info', text: 'Update description' },
  ADD_SYNONYM: { tone: 'info', text: 'Add synonyms' },
  REVIEW_EXPRESSION: { tone: 'warn', text: 'Expression changed: review' },
  REMOVED_IN_DATABRICKS: { tone: 'warn', text: 'Removed in Databricks' },
};

async function postJson(url, body) {
  const res = await authFetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${res.status}`);
  return data;
}

export default function DatabricksReverseSync({ projectId }) {
  const [models, setModels] = useState([]);
  const [modelKey, setModelKey] = useState('');
  const [pbipPath, setPbipPath] = useState('');
  const [data, setData] = useState(null);
  const [selected, setSelected] = useState({});
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');
  useEffect(() => {
    let alive = true;
    api.getProjectCheck(projectId)
      .then((s) => { if (alive) { setModels(s.models || []); setModelKey((s.models || [])[0]?.model_key || ''); } })
      .catch(() => {});
    return () => { alive = false; };
  }, [projectId]);

  const run = async () => {
    setBusy(true); setMsg('');
    try {
      const d = await postJson(`/api/projects/${encodeURIComponent(projectId)}/databricks/reverse-sync/preview`,
        { model_subdir: modelKey, pbip_path: pbipPath.trim() || null });
      setData(d);
      setSelected(Object.fromEntries((d.upgrades || []).map((u, i) => [i, !!u.safe_additive])));
    } catch (err) {
      setMsg(err?.message || 'The preview failed.');
    } finally {
      setBusy(false);
    }
  };
  const chosen = (data?.upgrades || []).filter((u, i) => selected[i] && u.safe_additive);
  const apply = async () => {
    setBusy(true); setMsg('');
    try {
      const d = await postJson('/api/reverse-sync/apply', { pbip_path: pbipPath.trim(), upgrades: chosen });
      setMsg(`Applied ${d.applied_count} to ${d.target_file}.`);
    } catch (err) {
      setMsg(err?.message || 'Applying failed.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ ...card, gap: 8 }}>
      <span style={lbl}>Reverse sync: Databricks → Power BI (upgrade-only)</span>
      <span style={faint}>Finds what was changed in the deployed metric views in Databricks and proposes it for Power BI. Nothing is ever removed from Power BI.</span>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        {models.length > 1 && (
          <select value={modelKey} onChange={(e) => { setModelKey(e.target.value); setData(null); }} style={{ ...btn, padding: '4px 8px' }}>
            {models.map((m) => <option key={m.model_key || '_'} value={m.model_key}>{m.label}</option>)}
          </select>
        )}
        <input value={pbipPath} onChange={(e) => setPbipPath(e.target.value)} placeholder="Power BI PBIP/TMDL folder (optional)"
          style={{ flex: 1, minWidth: 240, fontSize: 12, padding: '5px 8px', borderRadius: 6, border: '1px solid var(--border-main)', background: 'var(--bg-surface)', color: 'var(--text-primary)' }} />
        <button type="button" style={btn} disabled={busy} onClick={run}>{busy ? 'Checking…' : 'Find changes'}</button>
      </div>
      {msg && <span style={muted}>{msg}</span>}
      {data && (
        <>
          <span style={muted}>{data.views_checked} view(s) checked · {data.upgrade_count} change(s)</span>
          {(data.notes || []).map((n) => <span key={n} style={faint}>{n}</span>)}
          {(data.upgrades || []).map((u, i) => (
            <label key={`${u.action}-${u.source_view}-${u.measure}`} style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12 }}>
              <input type="checkbox" disabled={!u.safe_additive} checked={!!selected[i] && !!u.safe_additive}
                onChange={(e) => setSelected((s) => ({ ...s, [i]: e.target.checked }))} />
              <Pill tone={ACTION[u.action]?.tone || 'n'}>{ACTION[u.action]?.text || u.action}</Pill>
              <b>{u.metric_name}</b>
              <span style={faint}>{u.note || u.description || (u.synonyms || []).join(', ')}</span>
            </label>
          ))}
          {chosen.length > 0 && pbipPath.trim() && (
            <button type="button" style={{ ...btnPrimary, alignSelf: 'flex-start' }} disabled={busy} onClick={apply}>
              Apply {chosen.length} to the PBIP folder
            </button>
          )}
          {data.tmsl_script && (
            <details>
              <summary style={{ cursor: 'pointer', fontSize: 12 }}>TMSL script (for Power BI)</summary>
              <pre style={{ fontSize: 11, whiteSpace: 'pre-wrap' }}>{data.tmsl_script}</pre>
            </details>
          )}
        </>
      )}
    </div>
  );
}
