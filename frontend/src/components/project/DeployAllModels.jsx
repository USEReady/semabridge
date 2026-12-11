/**
 * Deploy and Genie tab, projects with 2+ models: "Deploy all models".
 *
 * Pick models -> Preview selected (read-only: each model's own preview and intent, plus
 * clashes between models) -> one confirmation -> the SERVER deploys them one after
 * another and keeps going if this page closes. Each model still has its own intent,
 * run and checks; this panel only shows the batch and its progress.
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../../utils/api';
import {
  BATCH_LABELS, ITEM_LABELS, NO_OPTIONS, applyOptionsToAll, batchConfirmItems, batchDeployedModels, batchIsOpen,
  batchNeedsAcknowledgement, batchReaders, batchSelectable, defaultBatchSelection, itemTone, modelName,
  needsPlaceholderOptions, placeholderHint, previewModels,
} from '../../utils/deployBatch';
import GenieBatchUpdate from './GenieBatchUpdate';
import { Pill } from './projectUi';
import { btnSmall, card, faint, lbl, muted } from './projectStyles';

const PRIMARY_SMALL = { background: 'var(--accent-blue)', borderColor: 'var(--accent-blue)', color: '#fff' };
const TONE = { ok: 'ok', err: 'err', warn: 'warn', neutral: 'n' };

function newKey() {
  try { return crypto.randomUUID(); } catch { return `${Date.now()}-${Math.random().toString(16).slice(2)}`; }
}

export default function DeployAllModels({ projectId, models, onDeployed }) {
  const keyOf = (m) => m.plan?.model_subdir || m.model_key || '';
  const nameOf = useMemo(() => Object.fromEntries(models.map((m) => [keyOf(m), modelName(m)])), [models]);
  const [selected, setSelected] = useState(() => new Set(defaultBatchSelection(models)));
  // Per model: { create_stubs, publish_incomplete } -- shown only for models with placeholders, off by default.
  const [options, setOptions] = useState({});
  const withPlaceholders = models.filter(needsPlaceholderOptions);
  const [preview, setPreview] = useState(null);
  const [ack, setAck] = useState(false);
  const [batch, setBatch] = useState(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const batchKey = useRef('');
  const finishedOnce = useRef('');

  // The latest batch of this project (a running or interrupted one is shown again).
  useEffect(() => {
    let alive = true;
    api.listDatabricksBatches(projectId)
      .then((res) => {
        const last = (res?.batches || [])[0];
        if (alive && last && (batchIsOpen(last) || last.status === 'interrupted')) setBatch(last);
      })
      .catch(() => {});
    return () => { alive = false; };
  }, [projectId]);

  // Poll while the server is deploying.
  useEffect(() => {
    if (!batch || !batchIsOpen(batch)) return undefined;
    const t = setTimeout(() => {
      api.getDatabricksBatch(projectId, batch.batch_id).then(setBatch).catch(() => {});
    }, 4000);
    return () => clearTimeout(t);
  }, [projectId, batch]);

  useEffect(() => {
    if (batch && !batchIsOpen(batch) && finishedOnce.current !== batch.batch_id) {
      finishedOnce.current = batch.batch_id;
      if (onDeployed) onDeployed();
    }
  }, [batch, onDeployed]);

  const toggle = (key) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key); else next.add(key);
      return next;
    });
    setPreview(null);
  };

  const setOption = (key, name, value) => {
    setOptions((prev) => ({ ...prev, [key]: { ...NO_OPTIONS, ...(prev[key] || {}), [name]: value } }));
    setPreview(null);                       // a preview never outlives the options it was made with
  };

  const applyToAll = (key) => {
    setOptions((prev) => applyOptionsToAll(prev, models, key, keyOf));
    setPreview(null);
  };

  const runPreview = async () => {
    setBusy('preview'); setError(''); setPreview(null); setAck(false);
    try {
      const res = await api.previewDatabricksBatch(projectId, {
        models: previewModels(models, selected, options, keyOf),
      });
      batchKey.current = newKey();        // one preview -> one confirmation key (a retry is the same batch)
      setPreview(res);
    } catch (err) {
      setError(err?.message || 'The preview failed.');
    } finally {
      setBusy('');
    }
  };

  const confirm = async () => {
    setBusy('confirm'); setError('');
    try {
      const res = await api.confirmDatabricksBatch(projectId, {
        batch_key: batchKey.current, items: batchConfirmItems(preview), acknowledge_destination_access: ack,
      });
      setBatch(res);
      setPreview(null);
    } catch (err) {
      setError(err?.message || 'The batch could not start.');
    } finally {
      setBusy('');
    }
  };

  const act = async (fn, label) => {
    setBusy(label); setError('');
    try { setBatch(await fn(projectId, batch.batch_id)); } catch (err) { setError(err?.message || `${label} failed.`); }
    finally { setBusy(''); }
  };

  const items = batchConfirmItems(preview);
  const readers = batchReaders(preview);
  const needsAck = batchNeedsAcknowledgement(preview);
  const showBatch = batch && (batchIsOpen(batch) || ['interrupted', 'stopped', 'finished', 'cancelled'].includes(batch.status));

  return (
    <div style={card}>
      <span style={lbl}>Deploy all models</span>

      {showBatch ? (
        <>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <Pill tone={batch.status === 'finished' ? 'ok' : batchIsOpen(batch) ? 'n' : 'warn'}>
              {BATCH_LABELS[batch.status] || batch.status}
            </Pill>
            <span style={faint}>The server deploys one model at a time; you can leave this page.</span>
          </div>
          {batch.stop_reason && <span style={{ ...muted, color: 'var(--color-warning)' }}>{batch.stop_reason}</span>}
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4, maxHeight: 280, overflowY: 'auto' }}>
            {batch.items.map((it) => (
              <div key={it.model_key} style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12.5 }}>
                <span style={{ minWidth: 220 }}>{nameOf[it.model_key] || it.model_key}</span>
                <Pill tone={TONE[itemTone(it.status)]}>{ITEM_LABELS[it.status] || it.status}</Pill>
                {it.reason && <span style={faint}>{it.reason}</span>}
              </div>
            ))}
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            {batchIsOpen(batch) && !batch.cancel_requested && (
              <button type="button" style={btnSmall} disabled={busy === 'cancel'}
                onClick={() => act(api.cancelDatabricksBatch, 'cancel')}>
                Cancel remaining models
              </button>
            )}
            {batch.cancel_requested && batchIsOpen(batch) && (
              <span style={faint}>Cancelling: the model deploying now finishes, the rest are skipped.</span>
            )}
            {batch.status === 'interrupted' && (
              <>
                <button type="button" style={{ ...btnSmall, ...PRIMARY_SMALL }} disabled={busy === 'resume'}
                  onClick={() => act(api.resumeDatabricksBatch, 'resume')}>
                  Resume
                </button>
                <button type="button" style={btnSmall} disabled={busy === 'cancel'}
                  onClick={() => act(api.cancelDatabricksBatch, 'cancel')}>
                  Cancel the rest
                </button>
              </>
            )}
            {!batchIsOpen(batch) && batch.status !== 'interrupted' && (
              <button type="button" style={btnSmall} onClick={() => setBatch(null)}>New batch</button>
            )}
          </div>
          {!batchIsOpen(batch) && batch.status !== 'interrupted' && (
            <GenieBatchUpdate projectId={projectId} modelKeys={batchDeployedModels(batch)} nameOf={nameOf} />
          )}
        </>
      ) : (
        <>
          <span style={faint}>
            Pick models, preview them together, confirm once. Each model keeps its own preview and checks.
          </span>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4, maxHeight: 280, overflowY: 'auto' }}>
            {models.map((m) => {
              const k = keyOf(m);
              const ok = batchSelectable(m);
              const changed = ok && (!m.deployed?.revision || m.deployed.revision !== m.plan.plan_revision);
              const opt = { ...NO_OPTIONS, ...(options[k] || {}) };
              const showOptions = ok && selected.has(k) && needsPlaceholderOptions(m);
              return (
                <div key={k || '_'} style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
                  <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5, opacity: ok ? 1 : 0.55 }}>
                    <input type="checkbox" checked={selected.has(k)} disabled={!ok} onChange={() => toggle(k)} />
                    <span style={{ minWidth: 220 }} title={m.model_key || ''}>{modelName(m)}</span>
                    <span style={faint}>
                      {!m.plan ? 'no plan yet' : !ok ? 'plan out of date: re-plan first'
                        : `${m.plan.views} views · ${changed ? (m.deployed?.revision ? 'changed since last deploy' : 'not deployed yet') : 'up to date'}`}
                    </span>
                  </label>
                  {showOptions && (
                    <div style={{ paddingLeft: 26, display: 'flex', flexDirection: 'column', gap: 3, fontSize: 12 }}>
                      <span style={faint}>{placeholderHint(m)}</span>
                      <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'center' }}>
                        <label><input type="checkbox" checked={opt.create_stubs}
                          onChange={(e) => setOption(k, 'create_stubs', e.target.checked)} /> Create empty tables</label>
                        <label><input type="checkbox" checked={opt.publish_incomplete}
                          onChange={(e) => setOption(k, 'publish_incomplete', e.target.checked)} /> Publish as INCOMPLETE</label>
                        {withPlaceholders.length > 1 && (
                          <button type="button" onClick={() => applyToAll(k)}
                            style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', fontSize: 12,
                              color: 'var(--accent-blue)' }}>
                            Apply to all
                          </button>
                        )}
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
          <div>
            <button type="button" style={{ ...btnSmall, ...PRIMARY_SMALL }} disabled={!selected.size || busy === 'preview'}
              onClick={runPreview}>
              {busy === 'preview' ? 'Previewing…' : `Preview ${selected.size} model${selected.size === 1 ? '' : 's'}`}
            </button>
            <span style={{ ...faint, marginLeft: 8 }}>The preview only reads from Databricks.</span>
          </div>

          {preview && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6, borderTop: '1px solid var(--border-main)', paddingTop: 8, maxHeight: '55vh', overflowY: 'auto' }}>
              {preview.models.map((m) => {
                const deploys = preview.deployable.includes(m.model_key);
                return (
                  <div key={m.model_key} style={{ display: 'flex', flexDirection: 'column', gap: 2, fontSize: 12.5 }}>
                    <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                      <span style={{ minWidth: 220, fontWeight: 600 }}>{nameOf[m.model_key] || m.model_key}</span>
                      <Pill tone={deploys ? 'ok' : m.status === 'no_op' ? 'n' : 'err'}>
                        {deploys ? 'will deploy' : m.status === 'no_op' ? 'nothing to change' : 'blocked: left out'}
                      </Pill>
                      {deploys && (
                        <span style={faint}>
                          {m.views.create} to create · {m.views.update} to update · {m.views.unchanged} unchanged
                        </span>
                      )}
                    </div>
                    {m.consequences.map((c) => <span key={c} style={{ ...faint, paddingLeft: 12 }}>• {c}</span>)}
                    {m.blockers.map((b) => <span key={b} style={{ ...faint, paddingLeft: 12, color: 'var(--color-error)' }}>• {b}</span>)}
                  </div>
                );
              })}
              {preview.collisions.length > 0 && (
                <span style={{ ...muted, color: 'var(--color-error)' }}>
                  Clash: {preview.collisions.map((c) => `${c.fqn} (${c.models.map((k) => nameOf[k] || k).join(', ')})`).join('; ')}.
                  These models are left out; deploy them one at a time.
                </span>
              )}
              {needsAck && readers.length > 0 && (
                <label style={{ fontSize: 12.5, display: 'flex', gap: 6, alignItems: 'flex-start' }}>
                  <input type="checkbox" checked={ack} onChange={(e) => setAck(e.target.checked)} />
                  <span>Incomplete views will be readable by: {readers.map((a) => `${a.principal} (${a.via})`).join(', ')}.
                    I understand they are not verified for business use.</span>
                </label>
              )}
              <div>
                <button type="button" style={{ ...btnSmall, ...PRIMARY_SMALL }}
                  disabled={!items.length || (needsAck && !ack) || busy === 'confirm'} onClick={confirm}>
                  {busy === 'confirm' ? 'Starting…' : `Confirm and deploy ${items.length} model${items.length === 1 ? '' : 's'}`}
                </button>
                {!items.length && <span style={{ ...faint, marginLeft: 8 }}>Nothing can be deployed from this preview.</span>}
              </div>
            </div>
          )}
        </>
      )}
      {error && <span role="alert" style={{ fontSize: 12, color: 'var(--color-error)' }}>{error}</span>}
    </div>
  );
}
