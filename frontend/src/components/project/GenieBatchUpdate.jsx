/**
 * Update several Genie spaces at once -- a SEPARATE preview and confirmation. Used in
 * two places: "Update all Genie spaces" at the top of the Deploy and Genie tab, and after
 * "Deploy all models" (``modelKeys`` = the models that deployed).
 *
 * Each model's row shows its space's state; spaces edited by hand in Genie, unreadable,
 * up to date or with nothing deployed and verified are shown but never ticked. "Include
 * incomplete views" is per model, shown only where placeholder-backed views exist. Each
 * preview is built from what is deployed and verified NOW; each space is then updated
 * exactly as previewed (checksum-bound, through the single update and all its guards).
 */
import { useEffect, useMemo, useState } from 'react';
import { api } from '../../utils/api';
import {
  applyIncompleteToAll, genieConfirmItems, geniePreviewModels, genieRowResult, genieRowState, incompleteViewCount,
} from '../../utils/deployBatch';
import GeniePreviewDetails from '../GeniePreviewDetails';
import { BatchResultRow } from './BatchDetails';
import { Pill } from './projectUi';
import { btnSmall, faint } from './projectStyles';

const PRIMARY_SMALL = { background: 'var(--accent-blue)', borderColor: 'var(--accent-blue)', color: '#fff' };
const TONE = { ok: 'ok', warn: 'warn', err: 'err', n: 'n' };

export default function GenieBatchUpdate({ projectId, modelKeys = null, nameOf = {}, standalone = false }) {
  const [spaces, setSpaces] = useState(null);       // the project's spaces (state, views, left out)
  const [loadError, setLoadError] = useState('');
  const [selected, setSelected] = useState(null);   // Set of model keys; null until the spaces load
  const [options, setOptions] = useState({});       // model key -> include incomplete views
  const [preview, setPreview] = useState(null);
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let alive = true;
    api.listGenieSpaces(projectId)
      .then((d) => { if (alive) { setSpaces(d?.models || []); setLoadError(''); } })
      .catch((err) => { if (alive) setLoadError(err?.message || 'The Genie spaces could not be read.'); });
    return () => { alive = false; };
  }, [projectId, tick]);

  // Rows: every model with a deployment (or only the given ones, after a batch deploy).
  const rows = useMemo(() => {
    const all = spaces || [];
    if (!modelKeys) return all;
    const wanted = new Set(modelKeys);
    return all.filter((s) => wanted.has(s.model_key || ''));
  }, [spaces, modelKeys]);
  const shownSelection = selected ?? new Set(rows.filter((s) => genieRowState(s).defaultOn).map((s) => s.model_key || ''));
  const withIncomplete = rows.filter((s) => incompleteViewCount(s));

  if (modelKeys && !modelKeys.length) return null;
  if (loadError) return <span style={{ ...faint, color: 'var(--color-error)' }}>{loadError}</span>;
  if (!spaces) return <span style={faint}>Reading the Genie spaces…</span>;
  if (!rows.length) return standalone ? <span style={faint}>No model is deployed yet: deploy first, then update its Genie space.</span> : null;

  const nameFor = (k, fallback) => nameOf[k] || fallback || k || 'Model';
  const toggle = (k) => {
    const next = new Set(shownSelection);
    if (next.has(k)) next.delete(k); else next.add(k);
    setSelected(next);
    setPreview(null);
  };
  const setOption = (k, v) => { setOptions((o) => ({ ...o, [k]: v })); setPreview(null); };

  const runPreview = async () => {
    setBusy('preview'); setError(''); setResult(null);
    try {
      setPreview(await api.previewGenieBatch(projectId, { models: geniePreviewModels(rows, shownSelection, options) }));
    } catch (err) {
      setError(err?.message || 'The Genie preview failed.');
    } finally {
      setBusy('');
    }
  };

  const items = genieConfirmItems(preview);
  const pvByKey = Object.fromEntries((preview?.models || []).map((m) => [m.model_key || '', m]));
  const confirm = async () => {
    setBusy('sync'); setError('');
    try {
      setResult(await api.syncGenieBatch(projectId, { items }));
      setPreview(null);
      setSelected(null);
      setTick((t) => t + 1);              // states changed: read them again
    } catch (err) {
      setError(err?.message || 'The Genie update failed.');
    } finally {
      setBusy('');
    }
  };

  const ticked = geniePreviewModels(rows, shownSelection, options).length;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6, ...(standalone ? {} : { borderTop: '1px solid var(--border-main)', paddingTop: 8 }) }}>
      {!standalone && <b style={{ fontSize: 12.5 }}>Update Genie spaces</b>}
      <span style={faint}>Each space is previewed from what is deployed and verified now, then updated exactly as previewed.</span>

      <div style={{ display: 'flex', flexDirection: 'column', gap: 6, maxHeight: '65vh', overflowY: 'auto' }}>
        {rows.map((s) => {
          const k = s.model_key || '';
          const st = genieRowState(s);
          const inc = incompleteViewCount(s);
          return (
            <div key={k || '_'} style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
              <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5, opacity: st.selectable ? 1 : 0.6 }}>
                <input type="checkbox" checked={st.selectable && shownSelection.has(k)} disabled={!st.selectable} onChange={() => toggle(k)} />
                <span style={{ minWidth: 220 }}>{nameFor(k, s.display_name)}</span>
                <span style={faint}>{(s.included || []).length} view{(s.included || []).length === 1 ? '' : 's'}</span>
                <Pill tone={TONE[st.tone]}>{st.label}</Pill>
                {st.reason && <span style={faint}>{st.reason}</span>}
              </label>
              {st.selectable && inc > 0 && shownSelection.has(k) && (
                <div style={{ paddingLeft: 26, display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'center', fontSize: 12 }}>
                  <span style={faint}>{inc} view{inc === 1 ? '' : 's'} read{inc === 1 ? 's' : ''} empty placeholder tables</span>
                  <label><input type="checkbox" checked={Boolean(options[k])} onChange={(e) => setOption(k, e.target.checked)} /> Include incomplete views</label>
                  {withIncomplete.length > 1 && (
                    <button type="button" onClick={() => { setOptions((o) => applyIncompleteToAll(o, rows, k)); setPreview(null); }}
                      style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', fontSize: 12, color: 'var(--accent-blue)' }}>
                      Apply to all
                    </button>
                  )}
                </div>
              )}
              {pvByKey[k] && (
                <BatchResultRow result={genieRowResult(pvByKey[k])}>
                  <GeniePreviewDetails row={pvByKey[k]} preview={pvByKey[k]} />
                </BatchResultRow>
              )}
            </div>
          );
        })}
      </div>

      <div>
        <button type="button" style={btnSmall} disabled={!ticked || busy === 'preview'} onClick={runPreview}>
          {busy === 'preview' ? 'Previewing…' : `Preview ${ticked} space${ticked === 1 ? '' : 's'}`}
        </button>
        <span style={{ ...faint, marginLeft: 8 }}>The preview only reads.</span>
      </div>

      {preview && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 4, borderTop: '1px solid var(--border-main)', paddingTop: 6 }}>
          <div>
            <button type="button" style={{ ...btnSmall, ...PRIMARY_SMALL }} disabled={!items.length || busy === 'sync'} onClick={confirm}>
              {busy === 'sync' ? 'Updating…' : `Confirm and update ${items.length} space${items.length === 1 ? '' : 's'}`}
            </button>
          </div>
        </div>
      )}

      {result && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
          {result.results.map((r) => (
            <div key={r.model_key || '_'} style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12.5, flexWrap: 'wrap' }}>
              <span style={{ minWidth: 220 }}>{nameFor(r.model_key)}</span>
              <Pill tone={r.outcome === 'failed' || r.outcome === 'uncertain' ? 'err' : r.outcome === 'skipped' ? 'n' : 'ok'}>
                {r.outcome}
              </Pill>
              {r.message && <span style={faint}>{r.message}</span>}
              {r.status?.url && (
                <a href={r.status.url} target="_blank" rel="noreferrer" style={{ fontSize: 12, color: 'var(--accent-blue)' }}>Open in Databricks</a>
              )}
            </div>
          ))}
          {result.stopped && <span style={{ ...faint, color: 'var(--color-warning)' }}>{result.stopped}</span>}
        </div>
      )}
      {error && <span role="alert" style={{ fontSize: 12, color: 'var(--color-error)' }}>{error}</span>}
    </div>
  );
}
