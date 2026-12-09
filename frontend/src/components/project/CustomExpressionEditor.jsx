/**
 * Write a measure's expression yourself (Databricks). Written in SemaBridge's own SQL
 * form over the model's tables -- TABLE.`column` -- and planned like any measure:
 * checked for safety first, placed in the view its tables allow, staged before it is
 * published, and labelled "written by hand". Saving makes the plan need a re-plan.
 */
import { useEffect, useState } from 'react';
import { api } from '../../utils/api';
import { btn, btnPrimary, btnSmall, faint, muted } from './projectStyles';

const MONO = { fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: 11.5 };

export default function CustomExpressionEditor({ projectId, modelKey = '', measure, status = null, onSaved, onClose }) {
  const [tpl, setTpl] = useState(null);
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    let alive = true;
    api.getCustomExpressions(projectId, modelKey, measure)
      .then((d) => {
        if (!alive) return;
        setTpl(d.template);
        setText(d.template?.saved?.expression || d.template?.converted_sql || '');
      })
      .catch((err) => { if (alive) setError(err?.message || 'The measure could not be read.'); });
    return () => { alive = false; };
  }, [projectId, modelKey, measure]);

  const run = async (fn, done) => {
    setBusy(true);
    setError('');
    try {
      await fn();
      onSaved?.(done);
    } catch (err) {
      setError(err?.payload?.detail?.message || err?.message || 'It could not be saved.');
    } finally {
      setBusy(false);
    }
  };
  const save = () => run(() => api.saveCustomExpression(projectId, { model_key: modelKey, measure, expression: text }),
    'Saved. Re-plan (or run the check) to use it; it is staged before it is published.');
  const remove = () => run(() => api.deleteCustomExpression(projectId, modelKey, measure),
    "SemaBridge's translation is used again after the next re-plan.");
  const acknowledge = () => run(() => api.acknowledgeCustomExpression(projectId, { model_key: modelKey, measure }),
    'Kept for the model as it is now. Re-plan to clear the block.');

  return (
    <div style={{ border: '1px solid var(--border-main)', borderRadius: 8, padding: 10, display: 'flex', flexDirection: 'column', gap: 6, margin: '4px 0 8px 29px' }}>
      <span style={{ fontWeight: 600, fontSize: 12.5 }}>Write [{measure}] yourself</span>
      {status === 'stale' && (
        <span style={{ ...muted, color: 'var(--color-warning)' }}>
          What this was written against changed (its DAX, the measures it uses, its tables' columns or relationships, or its view).
          Its view is blocked until you keep it or use SemaBridge's translation again.
        </span>
      )}
      {tpl && (
        <>
          <span style={faint}>Power BI (DAX)</span>
          <code style={{ ...MONO, whiteSpace: 'pre-wrap' }}>{tpl.dax || '—'}</code>
          <span style={faint}>
            Write SQL over the model's tables as TABLE.`column` (tables: {Object.entries(tpl.tables || {}).map(([t, a]) => `${t} = ${a}`).join(', ')}).
            Only aggregates and common functions; no queries, comments or other objects.
          </span>
        </>
      )}
      <textarea value={text} onChange={(e) => setText(e.target.value)} rows={4} spellCheck={false}
        style={{ ...MONO, width: '100%', boxSizing: 'border-box', padding: 8, borderRadius: 6, border: '1px solid var(--border-main)', background: 'var(--bg-surface)', color: 'var(--text-primary)' }} />
      {error && <span style={{ ...muted, color: 'var(--color-error)' }}>{error}</span>}
      <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end', flexWrap: 'wrap' }}>
        <button type="button" style={btn} disabled={busy} onClick={onClose}>Close</button>
        {tpl?.saved && <button type="button" style={btnSmall} disabled={busy} onClick={remove}>Use SemaBridge&apos;s translation</button>}
        {tpl?.saved && status === 'stale' && <button type="button" style={btnSmall} disabled={busy} onClick={acknowledge}>Review and keep</button>}
        <button type="button" style={btnPrimary} disabled={busy || !text.trim()} onClick={save}>{busy ? 'Saving…' : 'Save expression'}</button>
      </div>
    </div>
  );
}
