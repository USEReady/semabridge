/**
 * After "Deploy all models": update the Genie spaces of the models that deployed --
 * a SEPARATE preview and confirmation. Each preview is built from what is deployed and
 * verified now (not from the batch's plan); a space edited by hand in Genie, an
 * unreachable one or one with nothing verified is shown and left out.
 */
import { useState } from 'react';
import { api } from '../../utils/api';
import { Pill } from './projectUi';
import { btnSmall, faint } from './projectStyles';

const PRIMARY_SMALL = { background: 'var(--accent-blue)', borderColor: 'var(--accent-blue)', color: '#fff' };

export default function GenieBatchUpdate({ projectId, modelKeys, nameOf }) {
  const [includeIncomplete, setIncludeIncomplete] = useState(false);
  const [preview, setPreview] = useState(null);
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');

  if (!modelKeys.length) return null;
  const eligible = (preview?.models || []).filter((m) => m.eligible);

  const runPreview = async () => {
    setBusy('preview'); setError(''); setResult(null);
    try {
      setPreview(await api.previewGenieBatch(projectId, { model_keys: modelKeys, include_incomplete: includeIncomplete }));
    } catch (err) {
      setError(err?.message || 'The Genie preview failed.');
    } finally {
      setBusy('');
    }
  };

  const confirm = async () => {
    setBusy('sync'); setError('');
    try {
      setResult(await api.syncGenieBatch(projectId, {
        include_incomplete: includeIncomplete,
        items: eligible.map((m) => ({ model_key: m.model_key, expected_checksum: m.checksum })),
      }));
      setPreview(null);
    } catch (err) {
      setError(err?.message || 'The Genie update failed.');
    } finally {
      setBusy('');
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6, borderTop: '1px solid var(--border-main)', paddingTop: 8 }}>
      <b style={{ fontSize: 12.5 }}>Update Genie spaces</b>
      <span style={faint}>A separate step: each space is previewed from what is deployed and verified now.</span>
      <label style={{ fontSize: 12.5 }}>
        <input type="checkbox" checked={includeIncomplete}
          onChange={(e) => { setIncludeIncomplete(e.target.checked); setPreview(null); }} /> Include incomplete views (placeholder tables)
      </label>
      <div>
        <button type="button" style={btnSmall} disabled={busy === 'preview'} onClick={runPreview}>
          {busy === 'preview' ? 'Previewing…' : `Preview ${modelKeys.length} space${modelKeys.length === 1 ? '' : 's'}`}
        </button>
      </div>
      {preview && (
        <>
          {preview.models.map((m) => (
            <div key={m.model_key || '_'} style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', fontSize: 12.5 }}>
              <span style={{ minWidth: 220 }}>{nameOf[m.model_key] || m.display_name || m.model_key}</span>
              <Pill tone={m.eligible ? 'ok' : 'n'}>
                {m.eligible ? (m.status?.state === 'not_created' ? 'will create' : 'will update') : 'left out'}
              </Pill>
              {m.eligible && <span style={faint}>{(m.included || []).length} view(s){(m.left_out || []).length ? ` · ${m.left_out.length} left out` : ''}</span>}
              {!m.eligible && <span style={faint}>{m.reason}</span>}
            </div>
          ))}
          <div>
            <button type="button" style={{ ...btnSmall, ...PRIMARY_SMALL }} disabled={!eligible.length || busy === 'sync'}
              onClick={confirm}>
              {busy === 'sync' ? 'Updating…' : `Confirm and update ${eligible.length} space${eligible.length === 1 ? '' : 's'}`}
            </button>
          </div>
        </>
      )}
      {result && (
        <>
          {result.results.map((r) => (
            <div key={r.model_key || '_'} style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12.5 }}>
              <span style={{ minWidth: 220 }}>{nameOf[r.model_key] || r.model_key}</span>
              <Pill tone={r.outcome === 'failed' || r.outcome === 'uncertain' ? 'err' : r.outcome === 'skipped' ? 'n' : 'ok'}>
                {r.outcome}
              </Pill>
              {r.message && <span style={faint}>{r.message}</span>}
            </div>
          ))}
          {result.stopped && <span style={{ ...faint, color: 'var(--color-warning)' }}>{result.stopped}</span>}
        </>
      )}
      {error && <span role="alert" style={{ fontSize: 12, color: 'var(--color-error)' }}>{error}</span>}
    </div>
  );
}
