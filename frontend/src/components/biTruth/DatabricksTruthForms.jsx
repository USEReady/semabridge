/**
 * Forms of the Databricks BI-Truth view: writing or editing a question (in Power BI
 * terms, from the deployed views), and entering a question's Power BI values.
 */
import React, { useMemo, useState } from 'react';
import { manualText, parseManualText, specFromForm } from '../../utils/biTruthDatabricks';

const INPUT = { padding: '6px 9px', borderRadius: 8, background: 'var(--bg-input)', border: '1px solid var(--border-main)', color: 'var(--text-primary)', fontSize: 12.5 };
const BTN = { display: 'inline-flex', alignItems: 'center', gap: 6, padding: '6px 12px', borderRadius: 8, border: '1px solid var(--border-main)', background: 'var(--bg-surface-raised)', color: 'var(--text-primary)', fontSize: 12, fontWeight: 600, cursor: 'pointer' };
const BTN_PRIMARY = { ...BTN, borderColor: 'var(--accent-blue)', background: 'var(--accent-blue)', color: '#fff' };
const MUTED = { fontSize: 12, color: 'var(--text-secondary)' };
const BOX = { display: 'flex', flexDirection: 'column', gap: 8, padding: 10, borderRadius: 8, border: '1px dashed var(--border-main)' };

const fieldKey = (f) => JSON.stringify({ dataset: f.dataset, column: f.column });

function initialForm(views, c) {
  const spec = c ? (c.spec || {}) : {};
  const view = c?.view_fqn || views[0]?.view_fqn || '';
  const dim = c?.dimension ? JSON.stringify({ dataset: c.dimension.dataset, column: c.dimension.column }) : '';
  const p = c?.period || spec.period;
  return {
    view,
    measure: c?.measure_label || '',
    kind: c && c.kind !== 'total' ? 'slice' : 'total',
    dim,
    periodField: p ? JSON.stringify({ dataset: p.dataset, column: p.column }) : '',
    start: p?.start || '',
    end: p?.end || '',
    question: c?.question || '',
  };
}

/** Write a question, or edit one (wording and/or meaning). */
export function QuestionForm({ views, initial, busy, onSubmit, onCancel }) {
  const [f, setF] = useState(() => initialForm(views || [], initial));
  const set = (k) => (e) => setF((x) => ({ ...x, [k]: e.target.value }));
  const view = useMemo(() => (views || []).find((v) => v.view_fqn === f.view) || (views || [])[0], [views, f.view]);
  const measures = view?.measures || [];
  const fields = view?.fields || [];
  const dates = fields.filter((x) => x.date);
  const ok = f.measure && (f.kind === 'total' || f.dim) && (!f.periodField || (f.start && f.end));

  if (!(views || []).length) return <div style={BOX}><span style={MUTED}>No deployed views to build questions from.</span><button type="button" style={BTN} onClick={onCancel}>Close</button></div>;
  return (
    <div style={BOX}>
      <strong style={{ fontSize: 12.5 }}>{initial ? 'Edit question' : 'Write a question'}</strong>
      <span style={MUTED}>Pick the Power BI measure and how to ask it. The SQL and DAX are built from the deployed view, like the drafts. Changing the measure, breakdown or period makes it a new question (approval and entered values are withdrawn); changing only the wording withdraws approval.</span>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        <select style={INPUT} value={f.view} onChange={(e) => setF((x) => ({ ...x, view: e.target.value, measure: '', dim: '', periodField: '' }))} aria-label="View">
          {(views || []).map((v) => <option key={v.view_fqn} value={v.view_fqn}>{v.view}</option>)}
        </select>
        <select style={INPUT} value={f.measure} onChange={set('measure')} aria-label="Measure">
          <option value="">measure…</option>
          {measures.map((m) => <option key={m.name} value={m.label}>{m.label}{m.approximate ? ' (approximate)' : ''}</option>)}
        </select>
        <select style={INPUT} value={f.kind} onChange={set('kind')} aria-label="Kind">
          <option value="total">Total</option>
          <option value="slice">Breakdown by…</option>
        </select>
        {f.kind === 'slice' && (
          <select style={INPUT} value={f.dim} onChange={set('dim')} aria-label="Breakdown column">
            <option value="">column…</option>
            {fields.map((x) => <option key={fieldKey(x)} value={fieldKey(x)}>{x.dataset} · {x.column}</option>)}
          </select>
        )}
      </div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        <span style={MUTED}>Fixed period (optional):</span>
        <select style={INPUT} value={f.periodField} onChange={set('periodField')} aria-label="Period column">
          <option value="">none</option>
          {dates.map((x) => <option key={fieldKey(x)} value={fieldKey(x)}>{x.dataset} · {x.column}</option>)}
        </select>
        {f.periodField && (
          <>
            <input type="date" style={INPUT} value={f.start} onChange={set('start')} aria-label="Period start" />
            <span style={MUTED}>to</span>
            <input type="date" style={INPUT} value={f.end} onChange={set('end')} aria-label="Period end" />
          </>
        )}
      </div>
      <input style={INPUT} value={f.question} onChange={set('question')} placeholder="Wording Genie is asked (optional; a default is written)" aria-label="Question wording" />
      <div style={{ display: 'flex', gap: 8 }}>
        <button type="button" style={BTN_PRIMARY} disabled={!ok || busy} onClick={() => onSubmit(specFromForm(f), f.question)}>{initial ? 'Save' : 'Add as draft'}</button>
        <button type="button" style={BTN} onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

/** Enter the Power BI answer of one question (read from a Power BI report). */
export function ManualValuesForm({ c, busy, onSave, onClear, onCancel }) {
  const sliced = c.kind !== 'total';
  const current = c.manual_reference;
  const [text, setText] = useState(() => manualText(current?.rows, sliced));
  const [note, setNote] = useState(current?.note || '');
  const [problem, setProblem] = useState('');
  const save = () => {
    try {
      setProblem('');
      onSave(parseManualText(text, sliced), note);
    } catch (e) {
      setProblem(e.message);
    }
  };
  return (
    <div style={BOX}>
      <strong style={{ fontSize: 12.5 }}>Power BI value{sliced ? 's' : ''} for: {c.question}</strong>
      <span style={MUTED}>{sliced ? 'One group per line: "group = value", or paste two columns from Excel. Write "blank" for a blank value. Leave out groups Power BI does not show.' : 'The total as Power BI shows it (thousands separators are fine).'}</span>
      <textarea style={{ ...INPUT, minHeight: sliced ? 120 : 34, fontFamily: 'monospace' }} value={text} onChange={(e) => setText(e.target.value)} aria-label="Power BI values" />
      <input style={INPUT} value={note} onChange={(e) => setNote(e.target.value)} placeholder="Where these values were read (e.g. report page, visual)" aria-label="Source of the values" />
      {problem && <span style={{ ...MUTED, color: 'var(--color-error)' }}>{problem}</span>}
      <div style={{ display: 'flex', gap: 8 }}>
        <button type="button" style={BTN_PRIMARY} disabled={busy} onClick={save}>Save values</button>
        {current && <button type="button" style={BTN} disabled={busy} onClick={onClear}>Clear values</button>}
        <button type="button" style={BTN} onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}
