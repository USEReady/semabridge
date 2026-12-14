/**
 * One Power BI field on the Check & plan tab: one line per view it is in (its name and
 * status there), or why it is in none. A rename you made can be reset here.
 */
import { useState } from 'react';
import { ChevronDown, ChevronRight, RotateCcw } from 'lucide-react';
import { btnGhost, faint, muted } from './projectStyles';

const DOT = {
  in_view: { color: 'var(--color-success)', title: 'In view' },
  approximate: { color: 'var(--accent-blue)', title: 'Approximate' },
  custom: { color: 'var(--accent-purple)', title: 'Written by you' },
  left_out: { color: 'var(--color-warning)', title: 'Left out' },
  not_field: { color: 'var(--text-tertiary)', title: 'Not a field' },
  not_checked: { color: 'var(--text-tertiary)', title: 'Not checked' },
};

function Dot({ status }) {
  const d = DOT[status] || DOT.not_checked;
  return <span title={d.title} style={{ width: 8, height: 8, borderRadius: 999, background: d.color, display: 'inline-block', flexShrink: 0 }} />;
}

const mono = { fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: 11.5 };

export default function CheckFieldRow({ row, onReset, resetting = false, onWrite, customStatus = null }) {
  const [open, setOpen] = useState(false);
  const many = row.occurrences.length > 1;
  const expandable = many || row.synonyms.length > 0;
  const first = row.occurrences[0];
  return (
    <div style={{ padding: '7px 12px', borderBottom: '1px solid var(--border-light)', display: 'flex', flexDirection: 'column', gap: 4 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0, flexWrap: 'wrap', rowGap: 2 }}>
        {expandable ? (
          <button type="button" onClick={() => setOpen((v) => !v)} style={{ ...btnGhost, padding: 0 }} aria-label={open ? 'Collapse' : 'Expand'}>
            {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
          </button>
        ) : <span style={{ width: 13 }} />}
        <Dot status={row.status} />
        <span style={{ fontWeight: 600, fontSize: 12.5, minWidth: 0, flex: '0 1 auto', overflowWrap: 'anywhere' }}>{row.name}</span>
        <span style={faint}>{row.kind === 'measure' ? 'Measure' : 'Column'}{row.table ? ` · ${row.table}` : ''}</span>
        <span style={{ flex: 1 }} />
        {first && !many && <span style={{ ...mono, overflowWrap: 'anywhere' }}>{first.name}</span>}
        {many && <span style={faint}>{row.occurrences.length} views</span>}
        {customStatus === 'stale' && <span style={{ fontSize: 11, color: 'var(--color-warning)' }}>review needed</span>}
        {row.kind === 'measure' && onWrite && (
          <button type="button" style={btnGhost} onClick={() => onWrite(row)}
            title="Write this measure's expression yourself">
            {row.status === 'custom' || customStatus ? 'Your expression…' : 'Write it yourself…'}
          </button>
        )}
        {row.saved && (
          <button type="button" style={btnGhost} disabled={resetting} onClick={() => onReset?.(row)}
            title={`Your saved name: ${row.saved.target_name}. Reset to the automatic name.`}>
            <RotateCcw size={11} /> Reset
          </button>
        )}
      </div>
      {!many && first && (first.view || first.note) && (
        <div style={{ ...faint, paddingLeft: 29 }}>{first.view}{first.note ? ` · ${first.note}` : ''}{first.status === 'approximate' ? ' · approximate' : ''}</div>
      )}
      {many && open && row.occurrences.map((o) => (
        <div key={o.view} style={{ display: 'flex', alignItems: 'center', gap: 8, paddingLeft: 29 }}>
          <Dot status={o.status} />
          <span style={{ ...muted, minWidth: 160 }}>{o.view}</span>
          <span style={mono}>{o.name}</span>
          {o.note && <span style={faint}>({o.note})</span>}
          {o.status === 'approximate' && <span style={faint}>approximate</span>}
        </div>
      ))}
      {!row.occurrences.length && row.reason && (
        <div style={{ ...faint, paddingLeft: 29 }}>{row.reason.text}</div>
      )}
      {row.synonyms.length > 0 && open && (
        <div style={{ ...faint, paddingLeft: 29 }}>Synonyms: {row.synonyms.join(', ')}</div>
      )}
    </div>
  );
}
