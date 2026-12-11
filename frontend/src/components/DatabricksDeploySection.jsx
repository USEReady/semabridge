/**
 * Databricks deploy (Phase 3.8b): preview -> confirm -> results, plus Reconcile
 * and Re-verify. Everything is decided server-side: the preview is stored as an
 * intent, and Confirm executes exactly that intent (never statements from here).
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { AlertTriangle, CheckCircle, ChevronDown, ChevronRight, Info, Rocket, RefreshCw } from 'lucide-react';
import { api } from '../utils/api';
import {
  ACTION_LABEL, OUTCOME_LABEL, RUN_STATUS_LABEL, attention, blockingReasons, canConfirm, confirmSourceText,
  confirmableTables, countsLine, otherBlockedItems, previewCounts, runFinished, viewReasonLines,
} from '../utils/databricksDeploy';

const ROW = { display: 'flex', gap: 8, alignItems: 'flex-start', padding: '6px 14px', borderTop: '1px solid var(--border-subtle)' };
const BTN = {
  display: 'inline-flex', alignItems: 'center', gap: 6, padding: '5px 10px', borderRadius: 6,
  border: '1px solid var(--border-default)', background: 'var(--bg-elevated)', color: 'var(--text-primary)',
  fontSize: 12, cursor: 'pointer',
};
const PRIMARY = { ...BTN, background: '#2563eb', borderColor: '#2563eb', color: '#fff' };
const PRE = { margin: '4px 0 0', padding: 8, background: 'var(--bg-base)', borderRadius: 6, fontSize: 11,
  whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 240, overflow: 'auto' };
const RED = '#f87171';
const AMBER = '#fbbf24';

// A list title that folds its tick-box rows open / closed.
const FOLD = {
  display: 'inline-flex', alignItems: 'center', gap: 6, background: 'none', border: 'none', padding: 0,
  cursor: 'pointer', color: 'inherit', font: 'inherit', textAlign: 'left',
};
// Row details shrink (full text on hover) so the row's buttons always stay in view.
const ONE_LINE = { flex: '0 1 auto', minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' };

export default function DatabricksDeploySection({ projectId, modelSubdir = '', cacheProjectId = '' }) {
  const [createStubs, setCreateStubs] = useState(false);
  const [publishIncomplete, setPublishIncomplete] = useState(false);
  const [result, setResult] = useState(null);       // {preview, intent, fingerprint}
  const [ack, setAck] = useState(false);
  const [run, setRun] = useState(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [note, setNote] = useState('');
  const [steps, setSteps] = useState(null);         // {steps, can_override}: steps whose outcome is unknown
  const [sources, setSources] = useState(null);     // {enabled, active, history}: user-confirmed placeholder sources
  const [picked, setPicked] = useState(() => new Set());   // placeholder tables chosen to confirm together
  const [openConfirmed, setOpenConfirmed] = useState(false);   // the tick-box lists fold open / closed
  const [openConfirmable, setOpenConfirmable] = useState(true);
  const [undoPicked, setUndoPicked] = useState(() => new Set());   // confirmed tables chosen to undo together
  const poll = useRef(null);

  useEffect(() => () => clearTimeout(poll.current), []);

  const loadSources = useCallback(async () => {
    try {
      setSources(await api.listDatabricksSourceConfirmations(projectId, modelSubdir, cacheProjectId));
    } catch {
      setSources(null);
    }
  }, [projectId, modelSubdir, cacheProjectId]);

  // Loads the model's source confirmations when the section opens or the model changes (a fetch, not derived state).
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { loadSources(); }, [loadSources]);

  const scope = {
    ...(modelSubdir ? { model_subdir: modelSubdir } : {}),
    // the dry run's preview id when the plan is stored there (the server checks it belongs to this project)
    ...(cacheProjectId && cacheProjectId !== projectId ? { cache_project_id: cacheProjectId } : {}),
  };

  const doPreview = async () => {
    setBusy('preview'); setError(''); setNote(''); setRun(null); setAck(false); setPicked(new Set());
    try {
      setResult(await api.previewDatabricksDeploy(projectId, {
        create_stubs: createStubs, publish_incomplete: publishIncomplete, ...scope,
      }));
    } catch (err) {
      setResult(null);
      setError(err?.message || 'The deploy preview failed.');
    } finally {
      setBusy('');
    }
  };

  const follow = (runId) => {
    clearTimeout(poll.current);
    const tick = async () => {
      try {
        const r = await api.getDatabricksDeployRun(projectId, runId);
        setRun(r);
        if (!runFinished(r)) poll.current = setTimeout(tick, 2000);
      } catch (err) {
        setError(err?.message || 'Could not read the deploy status.');
      }
    };
    tick();
  };

  const doConfirm = async () => {
    if (!canConfirm(result, ack)) return;
    setBusy('deploy'); setError('');
    try {
      const res = await api.confirmDatabricksDeploy(projectId, {
        intent_id: result.intent.intent_id, acknowledge_destination_access: ack, ...scope,
      });
      setResult((r) => (r ? { ...r, intent: null } : r));      // an intent is used once
      follow(res.run_id);
    } catch (err) {
      setError(err?.message || 'The deploy could not start.');
    } finally {
      setBusy('');
    }
  };

  const loadSteps = async () => {
    try {
      setSteps(await api.getDatabricksOpenSteps(projectId, modelSubdir));
    } catch {
      setSteps(null);
    }
  };

  const doReconcile = async () => {
    setBusy('reconcile'); setError('');
    try {
      const res = await api.reconcileDatabricksDeploy(projectId, scope);
      const other = (res?.other_workspace || []).map((o) => o.why).join('; ');
      setNote(res?.status === 'reconciled'
        ? `Reconciled. Staging copies removed: ${(res.dropped || []).length}.`
        : `Reconcile needs attention: ${res?.status}. ${(res?.drop_errors || []).join('; ')}`
          + (other ? ` Some steps ran in another workspace: ${other}` : ''));
      if (res?.status !== 'reconciled') await loadSteps(); else setSteps(null);
    } catch (err) {
      setError(err?.message || 'Reconcile failed.');
    } finally {
      setBusy('');
    }
  };

  // Verify settles a step from Databricks evidence only. Override (admins) accepts the
  // risk: the step stops blocking the schema, but nothing is certified.
  const doResolve = async (step, action) => {
    let reason = '';
    if (action === 'override') {
      reason = window.prompt(
        `Override ${step.kind} ${step.target_fqn}?\n\nThe step will stop blocking this schema, but NOTHING is certified: `
        + "an object it may have created will not be treated as SemaBridge's and will never be overwritten.\n\n"
        + 'Why (kept with the step, at least 10 characters):', '');
      if (reason === null) return;
    }
    setBusy(`resolve-${step.run_id}-${step.seq}`); setError('');
    try {
      const res = await api.resolveDatabricksDeployStep(projectId, { run_id: step.run_id, seq: step.seq, action, reason });
      setNote(action === 'verify'
        ? (res?.settled ? `Verified from Databricks evidence: ${res.state}.` : 'No Databricks evidence yet: the step is still unknown.')
        : res?.message || 'Overridden.');
      await loadSteps();
    } catch (err) {
      setError(err?.message || 'Could not resolve the step.');
    } finally {
      setBusy('');
    }
  };

  // A placeholder that now holds data -> the real source (explicit, audited, undoable).
  const doConfirmSource = async (table) => {
    if (!window.confirm(confirmSourceText(table, modelSubdir))) return;
    setBusy(`source-${table.dataset}`); setError('');
    try {
      await api.confirmDatabricksSource(projectId, { dataset: table.dataset, ...scope });
      setResult((r) => (r ? { ...r, intent: null } : r));      // this preview can no longer be deployed
      setNote(`${table.dataset}: source confirmed by user. Confirm any other tables below, then run the check `
        + '(or re-plan) again and preview the deploy.');
      await loadSources();
    } catch (err) {
      setError(err?.message || 'The table could not be confirmed as a source.');
    } finally {
      setBusy('');
    }
  };

  // Several placeholders at once: one dialog, one server pass (one lease, one read of Databricks).
  const doConfirmAll = async (tables) => {
    if (!tables.length) return;
    const list = tables.map((t) => `  • ${t.dataset} — ${t.fqn}`).join('\n');
    if (!window.confirm(`Use these ${tables.length} tables as real sources?\n\n${list}\n\n`
      + 'SemaBridge created them empty; they now hold data that SemaBridge did not load and cannot verify. Their views '
      + 'will be labelled "source confirmed by user" (not verified). Every deploy re-checks them; each can be undone.')) return;
    setBusy('source-all'); setError('');
    try {
      const res = await api.confirmDatabricksSource(projectId, { datasets: tables.map((t) => t.dataset), ...scope });
      const results = res?.results || [];
      const ok = results.filter((r) => r.status === 'confirmed' || r.status === 'already_confirmed').map((r) => r.dataset);
      const refused = results.filter((r) => r.status === 'refused');
      setResult((r) => (r ? { ...r, intent: null } : r));      // this preview can no longer be deployed
      setPicked(new Set());
      setNote(`Confirmed as real sources: ${ok.join(', ') || 'none'}.`
        + (refused.length ? `\nNot confirmed:\n${refused.map((r) => `  • ${r.dataset}: ${r.message}`).join('\n')}` : '')
        + '\nNext: run the check (or re-plan) in step 5, then preview the deploy.');
      await loadSources();
    } catch (err) {
      setError(err?.message || 'The tables could not be confirmed as sources.');
    } finally {
      setBusy('');
    }
  };

  const doRevokeSource = async (c) => {
    if (!window.confirm(`Undo the source confirmation of ${c.dataset} (${c.fqn})?

Deployed views and the Genie `
      + 'space are not changed now; the next deploy treats the table as an empty placeholder again (blocked while it holds data).')) return;
    setBusy(`revoke-${c.dataset}`); setError('');
    try {
      await api.revokeDatabricksSource(projectId, { dataset: c.dataset, ...scope });
      setResult(null);
      setNote(`${c.dataset}: source confirmation undone. Run the check (or re-plan) again before deploying.`);
      await loadSources();
    } catch (err) {
      setError(err?.message || 'The confirmation could not be undone.');
    } finally {
      setBusy('');
    }
  };

  // Use the real table the check found instead of the confirmed placeholder: undo the
  // confirmations (one pass); the next check binds the real tables by normal matching.
  const doSwitchToReal = async (items) => {
    if (!items.length) return;
    const real = sources?.real_tables || {};
    const list = items.map((c) => `  • ${c.dataset}: ${c.fqn}  →  ${real[c.dataset]}`).join('\n');
    if (!window.confirm(`Switch ${items.length === 1 ? 'this table' : `these ${items.length} tables`} to the real `
      + `table${items.length === 1 ? '' : 's'} the check found?\n\n${list}\n\nThe source confirmation is undone; `
      + 'the next check (Run check in step 5) uses the real table. Deployed views and the Genie space change only '
      + 'when you deploy again. The placeholder is then reported as not used (never deleted).')) return;
    setBusy('switch'); setError('');
    try {
      const res = items.length === 1
        ? { results: [{ dataset: items[0].dataset, ...(await api.revokeDatabricksSource(projectId, { dataset: items[0].dataset, ...scope })) }] }
        : await api.revokeDatabricksSource(projectId, { datasets: items.map((c) => c.dataset), ...scope });
      const results = res?.results || [];
      const ok = results.filter((r) => r.status === 'revoked').map((r) => `${r.dataset} → ${real[r.dataset]}`);
      const refused = results.filter((r) => r.status !== 'revoked');
      setResult(null);
      setUndoPicked(new Set());
      setNote(`Switching to real tables: ${ok.join(', ') || 'none'}.`
        + (refused.length ? `\nNot switched:\n${refused.map((r) => `  • ${r.dataset}: ${r.message}`).join('\n')}` : '')
        + '\nNext: run the check in step 5 (it binds the real tables), then preview the deploy.');
      await loadSources();
    } catch (err) {
      setError(err?.message || 'Could not switch to the real tables.');
    } finally {
      setBusy('');
    }
  };

  // Several confirmations at once: one dialog, one server pass.
  const doRevokeMany = async (items) => {
    if (!items.length) return;
    const list = items.map((c) => `  • ${c.dataset} — ${c.fqn}`).join('\n');
    if (!window.confirm(`Undo the source confirmation of these ${items.length} tables?\n\n${list}\n\n`
      + 'Deployed views and the Genie space are not changed now; the next deploy treats these tables as empty '
      + 'placeholders again (blocked while they hold data).')) return;
    setBusy('revoke-many'); setError('');
    try {
      const res = await api.revokeDatabricksSource(projectId, { datasets: items.map((c) => c.dataset), ...scope });
      const results = res?.results || [];
      const ok = results.filter((r) => r.status === 'revoked').map((r) => r.dataset);
      const refused = results.filter((r) => r.status !== 'revoked');
      setResult(null);
      setUndoPicked(new Set());
      setNote(`Confirmation undone: ${ok.join(', ') || 'none'}.`
        + (refused.length ? `\nNot undone:\n${refused.map((r) => `  • ${r.dataset}: ${r.message}`).join('\n')}` : '')
        + '\nNext: run the check (or re-plan) in step 5, then preview the deploy.');
      await loadSources();
    } catch (err) {
      setError(err?.message || 'The confirmations could not be undone.');
    } finally {
      setBusy('');
    }
  };

  const doReverify = async () => {
    setBusy('reverify'); setError('');
    try {
      const res = await api.reverifyDatabricksDeploy(projectId, scope);
      const r = res?.results || [];
      setNote(r.length === 0 ? 'Nothing to re-verify.'
        : r.map((x) => `${x.fqn}: ${x.outcome === 'verified' ? 'verified ✓' : `still not verified (${(x.problems || []).join('; ')})`}`).join('\n'));
    } catch (err) {
      setError(err?.message || 'Re-verify failed.');
    } finally {
      setBusy('');
    }
  };

  const preview = result?.preview;
  const counts = previewCounts(preview);
  const blocks = blockingReasons(preview);
  const att = attention(run);
  const needsReconcile = att.needsReconcile || (preview?.model_blockers || []).some((b) => b.code === 'reconcile_required');

  return (
    <div style={{ borderTop: '1px solid var(--border-subtle)' }}>
      <div style={{ ...ROW, borderTop: 'none', alignItems: 'center', flexWrap: 'wrap' }}>
        <Rocket size={13} />
        <strong style={{ color: 'var(--text-primary)' }}>Deploy to Databricks</strong>
        <label style={{ display: 'inline-flex', gap: 4, alignItems: 'center' }}>
          <input type="checkbox" checked={createStubs} onChange={(e) => setCreateStubs(e.target.checked)} />
          Create empty tables for missing sources
        </label>
        <label style={{ display: 'inline-flex', gap: 4, alignItems: 'center' }}>
          <input type="checkbox" checked={publishIncomplete} onChange={(e) => setPublishIncomplete(e.target.checked)} />
          Publish incomplete views
        </label>
        <span style={{ marginLeft: 'auto', display: 'inline-flex', gap: 6 }}>
          <button type="button" style={BTN} disabled={!!busy} onClick={doPreview}>
            <RefreshCw size={11} /> {busy === 'preview' ? 'Checking…' : 'Preview deploy'}
          </button>
          {needsReconcile && (
            <button type="button" style={BTN} disabled={!!busy} onClick={doReconcile}>
              {busy === 'reconcile' ? 'Reconciling…' : 'Reconcile'}
            </button>
          )}
          {att.unverified.length > 0 && (
            <button type="button" style={BTN} disabled={!!busy} onClick={doReverify}>
              {busy === 'reverify' ? 'Re-verifying…' : 'Re-verify'}
            </button>
          )}
        </span>
      </div>
      <div style={{ ...ROW, color: 'var(--text-tertiary)' }}>
        <Info size={13} style={{ flexShrink: 0, marginTop: 1 }} />
        <span>The preview only reads from Databricks. Nothing is written until you confirm it.</span>
      </div>

      {error && <div style={{ ...ROW, color: RED }}><AlertTriangle size={13} /> <span>{error}</span></div>}
      {(steps?.steps || []).length > 0 && (
        <>
          <div style={{ ...ROW, color: AMBER }}>
            <AlertTriangle size={13} style={{ flexShrink: 0 }} />
            <span>These steps have an unknown outcome and block deploys to their schema. Verify checks Databricks for
              evidence; an admin can override (nothing is certified).</span>
          </div>
          {steps.steps.map((s) => (
            <div key={`${s.run_id}-${s.seq}`} style={{ ...ROW, alignItems: 'center' }}>
              <code style={{ flex: '0 0 45%', overflowWrap: 'anywhere' }}>{s.kind} {s.target_fqn}</code>
              <span style={{ flex: 1, color: 'var(--text-tertiary)' }}>
                {s.state}{s.started_at ? ` · run started ${new Date(s.started_at).toLocaleString()}` : ''}
              </span>
              <button type="button" style={BTN} disabled={!!busy} onClick={() => doResolve(s, 'verify')}>Verify</button>
              {steps.can_override && (
                <button type="button" style={{ ...BTN, color: RED }} disabled={!!busy} onClick={() => doResolve(s, 'override')}>
                  Override…
                </button>
              )}
            </div>
          ))}
        </>
      )}
      {note && <div style={{ ...ROW }}><pre style={{ ...PRE, margin: 0, flex: 1 }}>{note}</pre></div>}

      {(sources?.active || []).length > 0 && (() => {
        const active = sources.active;
        const chosen = active.filter((c) => undoPicked.has(c.dataset));
        const all = chosen.length === active.length;
        const real = sources.real_tables || {};
        const switchable = active.filter((c) => real[c.dataset]);
        return (
          <div style={{ ...ROW, flexDirection: 'column', gap: 4, borderLeft: '3px solid #34d399' }}>
            <span style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <button type="button" aria-expanded={openConfirmed} onClick={() => setOpenConfirmed((v) => !v)}
                style={{ ...FOLD, flex: 1 }}>
                {openConfirmed ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                <CheckCircle size={13} color="#34d399" style={{ flexShrink: 0 }} />
                <strong>Confirmed as real sources ({active.length})</strong>
              </button>
              <label style={{ display: 'inline-flex', gap: 4, alignItems: 'center' }}>
                <input type="checkbox" checked={all} disabled={!!busy}
                  onChange={() => setUndoPicked(all ? new Set() : new Set(active.map((c) => c.dataset)))} />
                Select all
              </label>
              {switchable.length > 1 && (
                <button type="button" style={PRIMARY} disabled={!!busy} onClick={() => doSwitchToReal(switchable)}>
                  {busy === 'switch' ? 'Switching…' : `Switch all found (${switchable.length}) to real tables…`}
                </button>
              )}
              <button type="button" style={{ ...BTN, opacity: chosen.length && !busy ? 1 : 0.5 }}
                disabled={!chosen.length || !!busy} onClick={() => doRevokeMany(chosen)}>
                {busy === 'revoke-many' ? 'Undoing…' : `Undo selected (${chosen.length})…`}
              </button>
            </span>
            {openConfirmed && (<>
            <span style={{ color: 'var(--text-tertiary)' }}>
              Placeholder tables you confirmed as real sources (not verified by SemaBridge).
            </span>
            {active.map((c) => (
              <div key={`src-${c.dataset}`} style={{ display: 'flex', gap: 8, alignItems: 'center', alignSelf: 'stretch', minWidth: 0 }}>
                <input type="checkbox" aria-label={`select ${c.dataset}`} checked={undoPicked.has(c.dataset)}
                  disabled={!!busy}
                  onChange={() => setUndoPicked((cur) => {
                    const next = new Set(cur);
                    if (next.has(c.dataset)) next.delete(c.dataset); else next.add(c.dataset);
                    return next;
                  })} />
                <strong style={{ flex: '0 0 150px', overflowWrap: 'anywhere' }}>{c.dataset}</strong>
                <code title={c.fqn} style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', color: 'var(--text-tertiary)' }}>{c.fqn}</code>
                <span style={{ color: 'var(--text-tertiary)', ...ONE_LINE }}
                  title={`${c.row_count_seen != null ? `${c.row_count_seen} rows · ` : ''}${c.confirmed_by || 'unknown user'}${c.confirmed_at ? ` · ${new Date(c.confirmed_at).toLocaleString()}` : ''}`}>
                  {c.row_count_seen != null ? `${c.row_count_seen} rows · ` : ''}{c.confirmed_by || 'unknown user'}
                  {c.confirmed_at ? ` · ${new Date(c.confirmed_at).toLocaleString()}` : ''}
                </span>
                {real[c.dataset] && (
                  <button type="button" style={{ ...BTN, color: AMBER, borderColor: AMBER, flexShrink: 0 }} disabled={!!busy}
                    title={`The last check found the real table ${real[c.dataset]}`}
                    onClick={() => doSwitchToReal([c])}>
                    Switch to real table…
                  </button>
                )}
                <button type="button" style={{ ...BTN, flexShrink: 0 }} disabled={!!busy} onClick={() => doRevokeSource(c)}>
                  {busy === `revoke-${c.dataset}` ? 'Undoing…' : 'Undo'}
                </button>
              </div>
            ))}
            </>)}
            {switchable.length > 0 && (
              <span style={{ color: AMBER }}>
                Real tables found by the last check:{' '}
                {switchable.map((c) => `${c.dataset} → ${real[c.dataset]}`).join(', ')}.
                {' '}They are not used while the confirmation stands.
              </span>
            )}
          </div>
        );
      })()}

      {preview && (
        <>
          <div style={ROW}>
            <span>
              Plan revision {preview.plan_revision} → <code>{preview.destination?.catalog}.{preview.destination?.schema}</code>
              {' · '}{counts.create} to create · {counts.update} to update · {counts.unchanged} unchanged
              {' · '}<span style={{ color: counts.blocked ? AMBER : 'inherit' }}>{counts.blocked} blocked</span>
              {counts.stubs ? ` · ${counts.stubs} empty table(s) to create` : ''}
            </span>
          </div>

          {blocks.model.map((b) => (
            <div key={b.code} style={{ ...ROW, color: RED }}>
              <AlertTriangle size={13} style={{ flexShrink: 0 }} /><span><strong>{b.code}</strong>: {b.message}</span>
            </div>
          ))}
          {(preview.warnings || []).map((w) => (
            <div key={w} style={{ ...ROW, color: 'var(--text-tertiary)' }}><Info size={13} /><span>{w}</span></div>
          ))}

          {(preview.views || []).map((v) => (
            <div key={v.name} style={ROW}>
              <code style={{ flex: '0 0 30%', overflowWrap: 'anywhere' }}>{v.name}</code>
              <span style={{ flex: 1, color: v.action === 'blocked' ? AMBER : 'inherit' }}>
                {ACTION_LABEL[v.action] || v.action}
                {v.readiness === 'incomplete_unverified' && <strong style={{ color: AMBER }}> · INCOMPLETE — not verified for business use</strong>}
                {viewReasonLines(v, preview).map((line) => <div key={line} style={{ color: 'var(--text-tertiary)' }}>{line}</div>)}
              </span>
            </div>
          ))}

          {confirmableTables(preview).length > 0 && (
            <div style={{ ...ROW, flexDirection: 'column', gap: 4, borderLeft: `3px solid ${AMBER}` }}>
              <span style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <button type="button" aria-expanded={openConfirmable} onClick={() => setOpenConfirmable((v) => !v)}
                  style={{ ...FOLD, flex: 1, color: AMBER }}>
                  {openConfirmable ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                  <strong>Placeholder tables that now contain data ({confirmableTables(preview).length})</strong>
                </button>
                {sources?.enabled && (() => {
                  const open = confirmableTables(preview)
                    .filter((t) => !(sources.active || []).some((c) => c.dataset === t.dataset));
                  const chosen = open.filter((t) => picked.has(t.dataset));
                  const all = open.length > 0 && chosen.length === open.length;
                  return open.length > 0 && (
                    <>
                      <label style={{ display: 'inline-flex', gap: 4, alignItems: 'center' }}>
                        <input type="checkbox" checked={all} disabled={!!busy}
                          onChange={() => setPicked(all ? new Set() : new Set(open.map((t) => t.dataset)))} />
                        Select all
                      </label>
                      <button type="button" style={{ ...PRIMARY, opacity: chosen.length && !busy ? 1 : 0.5 }}
                        disabled={!chosen.length || !!busy} onClick={() => doConfirmAll(chosen)}>
                        {busy === 'source-all' ? 'Confirming…' : `Use selected (${chosen.length}) as real sources…`}
                      </button>
                    </>
                  );
                })()}
              </span>
              {openConfirmable && (<>
              <span style={{ color: 'var(--text-tertiary)' }}>
                SemaBridge created these empty; someone loaded data into them. They are never used as a source
                automatically.{' '}
                {sources?.enabled
                  ? 'Use one as the real source (recorded, can be undone), or bind a real table through Source schemas.'
                  : 'Bind real tables through Source schemas, or turn on "Allow using filled placeholder tables as real sources" in the project Settings.'}
              </span>
              {confirmableTables(preview).map((t) => {
                const done = (sources?.active || []).some((c) => c.dataset === t.dataset);
                return (
                  <div key={`confirm-${t.dataset}`} style={{ display: 'flex', gap: 8, alignItems: 'center', alignSelf: 'stretch', minWidth: 0 }}>
                    <input type="checkbox" aria-label={`select ${t.dataset}`}
                      style={{ visibility: sources?.enabled && !done ? 'visible' : 'hidden' }}
                      checked={picked.has(t.dataset)} disabled={!sources?.enabled || done || !!busy}
                      onChange={() => setPicked((cur) => {
                        const next = new Set(cur);
                        if (next.has(t.dataset)) next.delete(t.dataset); else next.add(t.dataset);
                        return next;
                      })} />
                    <strong style={{ flex: '0 0 150px', overflowWrap: 'anywhere' }}>{t.dataset}</strong>
                    <code title={t.fqn} style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', color: 'var(--text-tertiary)' }}>{t.fqn}</code>
                    {done ? <span style={{ color: '#34d399' }}>confirmed ✓</span> : sources?.enabled && (
                      <button type="button" style={{ ...BTN, flexShrink: 0 }} disabled={!!busy} onClick={() => doConfirmSource(t)}>
                        {busy === `source-${t.dataset}` ? 'Confirming…' : 'Use as real source…'}
                      </button>
                    )}
                  </div>
                );
              })}
              </>)}
            </div>
          )}

          {otherBlockedItems(preview, blocks.items).filter((b) => !(preview.views || []).some((v) => v.name === b.scope)).map((b) => (
            <div key={`${b.scope}-${b.code}`} style={{ ...ROW, color: AMBER }}>
              <span><strong>{b.scope}</strong>: {b.message}</span>
            </div>
          ))}

          {(preview.breaking_changes || []).length > 0 && (
            <div style={ROW}>
              <span><strong style={{ color: AMBER }}>Breaking changes for consumers:</strong>{' '}
                {preview.breaking_changes.map((c) => (c.from ? `${c.kind}: ${c.from} → ${c.to}` : `${c.kind}: ${c.name || c.view}`)).join('; ')}
              </span>
            </div>
          )}

          {(preview.missing_grants || []).length > 0 && (
            <div style={ROW}>
              <span style={{ flex: 1 }}>Ask an admin to run:
                <pre style={PRE}>{preview.missing_grants.join('\n')}</pre>
              </span>
            </div>
          )}

          {(preview.unused || []).length > 0 && (
            <div style={{ ...ROW, color: 'var(--text-tertiary)' }}>
              <span>Not used any more (reported only, never deleted): {preview.unused.map((u) => u.fqn).join(', ')}</span>
            </div>
          )}

          {preview.destination_access && (
            <div style={ROW}>
              <label style={{ display: 'inline-flex', gap: 6, alignItems: 'flex-start' }}>
                <input type="checkbox" checked={ack} onChange={(e) => setAck(e.target.checked)} />
                <span>
                  Incomplete views will be readable by:{' '}
                  {preview.destination_access.map((a) => `${a.principal} (${a.via})`).join(', ')}.
                  I understand they are not verified for business use.
                </span>
              </label>
            </div>
          )}

          {(preview.statements || []).length > 0 && (
            <div style={ROW}>
              <details style={{ flex: 1 }}>
                <summary style={{ cursor: 'pointer' }}>Exact SQL, in order ({preview.statements.length} statements)</summary>
                {preview.statements.map((s, i) => (
                  <div key={s.sha256}>
                    <div style={{ marginTop: 6, color: 'var(--text-tertiary)' }}>{i + 1}. {s.kind} — {s.target}</div>
                    <pre style={PRE}>{s.sql}</pre>
                  </div>
                ))}
              </details>
            </div>
          )}

          <div style={{ ...ROW, justifyContent: 'flex-end' }}>
            {!result.intent && <span style={{ marginRight: 'auto', color: 'var(--text-tertiary)' }}>
              {preview.status === 'blocked' ? 'Fix the blocking items, then preview again.' : 'Preview again to deploy.'}
            </span>}
            <button type="button" style={{ ...PRIMARY, opacity: canConfirm(result, ack) && !busy ? 1 : 0.5 }}
              disabled={!canConfirm(result, ack) || !!busy} onClick={doConfirm}>
              <Rocket size={11} /> {busy === 'deploy' ? 'Starting…' : counts.create + counts.update ? 'Confirm and deploy' : 'Confirm (re-verify only)'}
            </button>
          </div>
        </>
      )}

      {run && (
        <>
          <div style={{ ...ROW, alignItems: 'center' }}>
            {runFinished(run) && run.status === 'succeeded' ? <CheckCircle size={13} color="#34d399" /> : <Info size={13} />}
            <strong>{RUN_STATUS_LABEL[run.status] || run.status}</strong>
            <span style={{ color: 'var(--text-tertiary)' }}>run {run.run_id}</span>
            {countsLine(run.summary?.counts) && <span>· {countsLine(run.summary?.counts)}</span>}
          </div>
          {run.summary?.next_action === 'reconcile' && (
            <div style={{ ...ROW, color: AMBER }}><span>A staging copy was left behind: run Reconcile to clean it up.</span></div>
          )}
          {(run.summary?.results || []).map((r) => (
            <div key={`${r.kind}-${r.fqn}`} style={ROW}>
              <code style={{ flex: '0 0 40%', overflowWrap: 'anywhere' }}>{r.fqn}</code>
              <span style={{ flex: 1, color: r.outcome === 'applied_unverified' || r.outcome === 'failed' ? RED : 'inherit' }}>
                {OUTCOME_LABEL[r.outcome] || r.outcome}{r.detail ? ` — ${r.detail}` : ''}
              </span>
            </div>
          ))}
          {run.summary?.stopped && <div style={{ ...ROW, color: RED }}><span>Stopped: {run.summary.stopped}</span></div>}
          {run.summary?.reason && <div style={{ ...ROW, color: AMBER }}><span>{run.summary.reason}</span></div>}
        </>
      )}

    </div>
  );
}
