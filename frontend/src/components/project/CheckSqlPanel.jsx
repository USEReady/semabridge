/**
 * Check & plan: "Databricks SQL" -- one tab per planned view; each measure or field is a
 * closed row that opens to its Power BI DAX next to the Databricks SQL, plus the view's
 * full definition. Read-only; built from the plan and check already on the page.
 */
import { useMemo, useState } from 'react';
import { Check, ChevronDown, ChevronRight, Copy } from 'lucide-react';
import { filterSqlRows, sqlViews } from '../../utils/checkSql';
import { btnSmall, card, faint, lbl } from './projectStyles';

const PRE = {
  margin: 0, padding: 10, fontSize: 11.5, lineHeight: 1.5, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere',
  background: 'var(--bg-surface-raised)', border: '1px solid var(--border-light)', borderRadius: 6, maxHeight: 520, overflow: 'auto',
};
const CODE = { fontSize: 11.5, overflowWrap: 'anywhere', color: 'var(--text-primary)' };

function CopyButton({ text, label = 'Copy' }) {
  const [done, setDone] = useState(false);
  if (!text) return null;
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setDone(true);
      setTimeout(() => setDone(false), 1500);
    } catch { /* clipboard not available: nothing to do */ }
  };
  return (
    <button type="button" style={btnSmall} onClick={copy} title="Copy to the clipboard">
      {done ? <Check size={11} /> : <Copy size={11} />} {done ? 'Copied' : label}
    </button>
  );
}

function Formula({ title, text, empty }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6, minWidth: 0 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <span style={{ ...lbl, fontSize: 10.5 }}>{title}</span>
        <span style={{ flex: 1 }} />
        <CopyButton text={text} />
      </div>
      {text ? <pre style={{ ...PRE, maxHeight: 280 }}>{text}</pre> : <span style={faint}>{empty}</span>}
    </div>
  );
}

function Row({ r, open, onToggle }) {
  const Icon = open ? ChevronDown : ChevronRight;
  return (
    <div style={{ borderBottom: '1px solid var(--border-light)' }}>
      <button type="button" onClick={onToggle} aria-expanded={open}
        style={{ display: 'flex', alignItems: 'center', gap: 8, width: '100%', padding: '8px 2px', background: 'none',
          border: 'none', cursor: 'pointer', textAlign: 'left', color: 'inherit' }}>
        <Icon size={13} style={{ flexShrink: 0, color: 'var(--text-tertiary)' }} />
        <span style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--text-primary)' }}>{r.source}</span>
        <code style={{ ...CODE, color: 'var(--text-tertiary)' }}>→ {r.name}</code>
        <span style={faint}>
          {r.table ? ` · ${r.table}` : ''}{r.approximate ? ' · approximate' : ''}{r.custom ? ' · written by you' : ''}
        </span>
      </button>
      {open && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 12, padding: '2px 0 12px 21px' }}>
          <Formula title="Power BI (DAX)" text={r.dax}
            empty={r.table ? 'A plain column in Power BI (no formula).' : 'DAX not in this check: run the check again to see it.'} />
          <Formula title="Databricks SQL" text={r.expr} empty="No SQL." />
        </div>
      )}
    </div>
  );
}

function Rows({ rows, kind, openKey, setOpenKey }) {
  if (rows.length === 0) return <span style={faint}>No {kind} match.</span>;
  return (
    <div style={{ display: 'flex', flexDirection: 'column' }}>
      {rows.map((r) => (
        <Row key={r.name} r={r} open={openKey === r.name} onToggle={() => setOpenKey(openKey === r.name ? '' : r.name)} />
      ))}
    </div>
  );
}

export default function CheckSqlPanel({ plan, result = null }) {
  const views = useMemo(() => sqlViews(plan, result), [plan, result]);
  const [openKey, setOpenKey] = useState('');
  const [selected, setSelected] = useState('');
  const [part, setPart] = useState('measures');
  const [query, setQuery] = useState('');
  if (views.length === 0) return null;

  const view = views.find((v) => v.view === selected) || views[0];
  const parts = [
    ['measures', 'Measures', view.measures.length],
    ['fields', 'Fields', view.fields.length],
    ...(view.createSql ? [['full', 'Full definition', null]] : []),
  ];
  const shownPart = parts.some(([k]) => k === part) ? part : 'measures';
  const rows = filterSqlRows(shownPart === 'fields' ? view.fields : view.measures, query);

  return (
    <div style={{ ...card, gap: 10 }} id="databricks-sql">
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <span style={lbl}>Databricks SQL</span>
        <span style={faint}>Click a measure or field to compare its Power BI DAX with the Databricks SQL. From the current plan; nothing is created until deploy.</span>
      </div>

      <div role="tablist" aria-label="Views" style={{ display: 'flex', gap: 4, flexWrap: 'wrap', borderBottom: '1px solid var(--border-main)' }}>
        {views.map((v) => {
          const on = v.view === view.view;
          return (
            <button key={v.view} type="button" role="tab" aria-selected={on} onClick={() => { setSelected(v.view); setOpenKey(''); }}
              style={{ background: 'none', border: 'none', cursor: 'pointer', padding: '6px 8px 8px', marginBottom: -1, fontSize: 12,
                borderBottom: `2px solid ${on ? 'var(--accent-blue)' : 'transparent'}`,
                color: on ? 'var(--text-primary)' : 'var(--text-tertiary)', fontWeight: on ? 700 : 500 }}>
              {v.view}<span style={{ fontWeight: 400, color: 'var(--text-tertiary)' }}> {v.measures.length}</span>
            </button>
          );
        })}
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        {parts.map(([k, text, n]) => (
          <button key={k} type="button" onClick={() => { setPart(k); setOpenKey(''); }} aria-pressed={shownPart === k}
            style={{ ...btnSmall, ...(shownPart === k ? { borderColor: 'var(--accent-blue)', color: 'var(--text-primary)' } : {}) }}>
            {text}{n != null ? ` (${n})` : ''}
          </button>
        ))}
        <span style={{ flex: 1 }} />
        {shownPart !== 'full' && (
          <input type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search name, DAX or SQL"
            aria-label="Search the SQL" style={{ fontSize: 12, padding: '4px 8px', minWidth: 200 }} />
        )}
        <CopyButton text={view.createSql} label="Copy definition" />
      </div>

      {shownPart === 'full'
        ? <pre style={PRE}>{view.createSql}</pre>
        : <Rows rows={rows} kind={shownPart} openKey={openKey} setOpenKey={setOpenKey} />}
      <span style={faint}><code>{view.fqn}</code></span>
    </div>
  );
}
