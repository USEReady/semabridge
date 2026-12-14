/**
 * Field mappings on the Check & plan tab: every Power BI field of the model, one line
 * per view it is in; the ones in no view grouped by WHO limits them (model, Databricks,
 * SemaBridge, another field, your choice) and by reason. Saved renames are always kept:
 * Reset (one) and Reset all (only renames you made, only this model, listed first)
 * are the only changes made here. Saving invalidates open deploy previews and the plan
 * turns stale until it is re-planned or checked again.
 */
import { useMemo, useState } from 'react';
import { api } from '../../utils/api';
import { FILTERS, buildFieldRows, filterRows, groupNotPlaced, statusCounts } from '../../utils/checkFields';
import CheckFieldRow from './CheckFieldRow';
import CustomExpressionEditor from './CustomExpressionEditor';
import { btn, btnPrimary, btnSmall, card, faint, lbl, muted } from './projectStyles';

function ResetAllDialog({ renames, busy, onCancel, onConfirm }) {
  return (
    <div style={{ ...card, border: '1px solid var(--color-warning)', gap: 8 }}>
      <span style={{ fontWeight: 600, fontSize: 13 }}>Reset {renames.length} rename{renames.length === 1 ? '' : 's'} you made for this model?</span>
      <span style={muted}>These fields go back to their automatic names. Nothing else changes: other models, names you did not set, and planner options stay as they are.</span>
      <div style={{ maxHeight: 180, overflow: 'auto', border: '1px solid var(--border-light)', borderRadius: 6 }}>
        {renames.map((r) => (
          <div key={r.source_path} style={{ display: 'flex', gap: 8, padding: '4px 10px', fontSize: 12 }}>
            <span style={{ flex: 1 }}>{r.source_path.split('.').slice(-1)[0]}</span>
            <code>{r.target_name}</code><span style={faint}>→ automatic name</span>
          </div>
        ))}
      </div>
      <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
        <button type="button" style={btn} disabled={busy} onClick={onCancel}>Cancel</button>
        <button type="button" style={btnPrimary} disabled={busy} onClick={onConfirm}>Reset {renames.length}</button>
      </div>
    </div>
  );
}

export default function CheckFieldList({ projectId, plan, result, model, columnReasons = [], renames = [], onSaved }) {
  const [filter, setFilter] = useState('all');
  const [query, setQuery] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [confirmAll, setConfirmAll] = useState(false);
  const [notice, setNotice] = useState('');
  const [writing, setWriting] = useState(null);           // the measure whose expression is being written
  const customStatus = useMemo(() => Object.fromEntries((plan?.custom_expressions || []).map((c) => [c.measure, c.status])),
    [plan]);

  const rows = useMemo(() => buildFieldRows({ plan, result, columnReasons, renames }), [plan, result, columnReasons, renames]);
  const counts = useMemo(() => statusCounts(rows), [rows]);
  const shown = useMemo(() => filterRows(rows, filter, query), [rows, filter, query]);
  const placed = shown.filter((r) => r.occurrences.length);
  const groups = useMemo(() => groupNotPlaced(shown), [shown]);

  const done = (text) => {
    setNotice(`${text} The plan needs a re-plan (or a new check) before deploying.`);
    onSaved?.();
  };
  const resetOne = async (row) => {
    setBusy(true);
    setError('');
    try {
      await api.resetMappingOverride(projectId, row.path, row.saved?.model || '');
      done(`${row.name} is back to its automatic name.`);
    } catch (err) {
      setError(err?.message || 'The rename could not be reset.');
    } finally {
      setBusy(false);
    }
  };
  const resetAll = async () => {
    setBusy(true);
    setError('');
    try {
      const res = await api.resetModelRenames(projectId, model?.model_key || '', renames.map((r) => r.source_path));
      setConfirmAll(false);
      done(`${(res?.removed || []).length} rename${(res?.removed || []).length === 1 ? '' : 's'} reset.`);
    } catch (err) {
      setError(err?.status === 409
        ? 'Your renames changed since this page loaded. Reloaded: review the list and try again.'
        : (err?.message || 'The renames could not be reset.'));
      setConfirmAll(false);
      onSaved?.();
    } finally {
      setBusy(false);
    }
  };

  const renderRow = (r) => (
    <div key={r.path}>
      <CheckFieldRow row={r} onReset={resetOne} resetting={busy} customStatus={customStatus[r.name] || null}
        onWrite={(row) => setWriting(writing === row.name ? null : row.name)} />
      {writing === r.name && (
        <CustomExpressionEditor projectId={projectId} modelKey={model?.model_key || ''} measure={r.name}
          status={customStatus[r.name] || null} onClose={() => setWriting(null)}
          onSaved={(text) => { setWriting(null); done(text); }} />
      )}
    </div>
  );

  return (
    <div style={{ ...card, gap: 8 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <span style={lbl}>Field mappings</span>
        <span style={{ flex: 1 }} />
        {renames.length > 0 && !confirmAll && (
          <button type="button" style={btnSmall} disabled={busy} onClick={() => setConfirmAll(true)}>
            Reset all my renames ({renames.length})…
          </button>
        )}
      </div>
      {confirmAll && <ResetAllDialog renames={renames} busy={busy} onCancel={() => setConfirmAll(false)} onConfirm={resetAll} />}
      {notice && <span style={{ ...muted, color: 'var(--color-warning)' }}>{notice}</span>}
      {error && <span style={{ ...muted, color: 'var(--color-error)' }}>{error}</span>}
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
        {FILTERS.map((f) => (
          <button key={f.key} type="button" onClick={() => setFilter(f.key)}
            style={{ ...btnSmall, ...(filter === f.key ? { background: 'var(--accent-blue)', color: '#fff', borderColor: 'var(--accent-blue)' } : {}) }}>
            {f.label} <span style={{ opacity: 0.7 }}>{counts[f.key]}</span>
          </button>
        ))}
        <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search fields or views"
          style={{ marginLeft: 'auto', fontSize: 12, padding: '4px 8px', borderRadius: 6, border: '1px solid var(--border-main)', background: 'var(--bg-surface)', color: 'var(--text-primary)' }} />
      </div>
      {!result && <span style={faint}>Field details from the check are not available here; run the check again for the full list.</span>}

      <div style={{ maxHeight: '60vh', overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 6 }}>
      {placed.length > 0 && (
        <div style={{ border: '1px solid var(--border-light)', borderRadius: 8 }}>
          {placed.map((r) => renderRow(r))}
        </div>
      )}
      {groups.map((g) => (
        <div key={g.cls} style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          <span style={{ ...lbl, marginTop: 6 }}>{g.label}</span>
          {g.reasons.map((reason) => (
            <details key={reason.key} style={{ border: '1px solid var(--border-light)', borderRadius: 8 }}>
              <summary style={{ padding: '7px 12px', cursor: 'pointer', fontSize: 12 }}>
                {reason.text} <span style={faint}>({reason.rows.length} {reason.kind === 'measure' ? 'measure' : 'column'}{reason.rows.length === 1 ? '' : 's'})</span>
              </summary>
              {reason.rows.map((r) => renderRow(r))}
            </details>
          ))}
        </div>
      ))}
      {!shown.length && <span style={faint}>No fields match.</span>}
      </div>
    </div>
  );
}
