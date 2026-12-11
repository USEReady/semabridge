/**
 * Check and plan: "Databricks SQL" -- one tab per planned view; each measure or field is a
 * closed row. A measure (or calculated column) opens to its Power BI DAX next to the
 * Databricks SQL; a plain column opens to its Power BI name and type next to the Databricks
 * field, the real column it reads, the join it comes through and why the name changed.
 * Read-only; built from the plan and check already on the page.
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

function Line({ label, children }) {
  return (
    <div style={{ display: 'grid', gridTemplateColumns: '70px minmax(0, 1fr)', gap: 8, fontSize: 12, alignItems: 'baseline' }}>
      <span style={{ ...faint, fontSize: 11 }}>{label}</span>
      <span style={{ minWidth: 0, overflowWrap: 'anywhere' }}>{children}</span>
    </div>
  );
}

function Side({ title, children }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6, minWidth: 0 }}>
      <span style={{ ...lbl, fontSize: 10.5 }}>{title}</span>
      {children}
    </div>
  );
}

/** Name change, synonyms and description: shown under any opened row that has them. */
function Notes({ r }) {
  const synonyms = r.synonyms || [];
  if (!r.nameChange && !synonyms.length && !r.description) return null;
  return (
    <div style={{ gridColumn: '1 / -1', display: 'flex', flexDirection: 'column', gap: 4 }}>
      {r.nameChange && <Line label="Name">{r.nameChange}</Line>}
      {synonyms.length > 0 && <Line label="Synonyms">{synonyms.join(', ')}</Line>}
      {r.description && <Line label="Description">{r.description}</Line>}
    </div>
  );
}

/** A plain column: old name vs new name, and where Databricks really reads it. */
function ColumnDetail({ r }) {
  const via = r.via || [];
  return (
    <>
      <Side title="Power BI">
        <Line label="Column"><code style={CODE}>{r.powerBi}</code></Line>
        {r.powerBiType && <Line label="Type">{r.powerBiType}</Line>}
      </Side>
      <Side title="Databricks">
        <Line label="Field"><code style={CODE}>{r.name}</code></Line>
        <Line label="Reads">
          {r.reads ? <code style={CODE}>{r.reads}</code> : <code style={{ ...CODE, color: 'var(--text-secondary)' }}>{r.expr}</code>}
          {r.readsType ? <span style={faint}> ({r.readsType})</span> : null}
          {r.tableState ? <span style={{ color: 'var(--color-warning)' }}> · {r.tableState}</span> : null}
        </Line>
        <Line label="From">
          {via.length === 0
            ? <span>the view&apos;s own table{r.viewTable ? ` (${r.viewTable})` : ''}</span>
            : <span>{[r.viewTable || 'view table', ...via.map((j) => `${j.table}${j.on ? ` on ${j.on}` : ''}`)].join(', then ')}</span>}
        </Line>
      </Side>
    </>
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
          {r.powerBi && !r.dax ? <ColumnDetail r={r} /> : (
            <>
              <Formula title="Power BI (DAX)" text={r.dax} empty="DAX not in this check: run the check again to see it." />
              <Formula title="Databricks SQL" text={r.expr} empty="No SQL." />
            </>
          )}
          <Notes r={r} />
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

      <div role="tablist" aria-label="Views" style={{ display: 'flex', gap: 4, flexWrap: 'wrap', borderBottom: '1px solid var(--border-main)', maxHeight: 132, overflowY: 'auto', paddingBottom: 1 }}>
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
        : (
          <div style={{ maxHeight: '60vh', overflowY: 'auto' }}>
            <Rows rows={rows} kind={shownPart} openKey={openKey} setOpenKey={setOpenKey} />
          </div>
        )}
      <span style={faint}><code>{view.fqn}</code></span>
    </div>
  );
}
