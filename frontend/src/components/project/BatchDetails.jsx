/**
 * Batch preview rows (Deploy all models, Update all Genie spaces): a model's result in
 * one line, and its full single-model preview folded underneath in a box that scrolls
 * on its own. A row with a problem opens its details by itself; the user can still fold
 * it. Display only -- the preview content is the same component the single panels use.
 */
import { useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { confirmableTables } from '../../utils/databricksDeploy';
import { Pill } from './projectUi';
import { faint } from './projectStyles';

export function BatchResultRow({ result, children }) {
  const [chosen, setChosen] = useState(null);           // null = follow the default (open on a problem)
  if (!result) return null;
  const open = chosen ?? result.problem;
  return (
    <div style={{ paddingLeft: 26, display: 'flex', flexDirection: 'column', gap: 4 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12.5 }}>
        <Pill tone={result.tone}>{result.label}</Pill>
        {result.why && <span style={faint}>{result.why}</span>}
        <button type="button" aria-expanded={open} onClick={() => setChosen(!open)}
          style={{ marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 4, background: 'none', border: 'none',
            padding: 0, cursor: 'pointer', fontSize: 12, color: 'var(--accent-blue)' }}>
          {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />} Details
        </button>
      </div>
      {open && (
        <div style={{ maxHeight: 320, overflowY: 'auto', border: '1px solid var(--border-main)', borderRadius: 8,
          fontSize: 12, color: 'var(--text-secondary)' }}>
          {children}
        </div>
      )}
    </div>
  );
}

/** In a batch, filled placeholder tables are listed only; using one as a real source is
 *  done in that model's own panel (it keeps its own confirmation there). */
export function PlaceholderNote({ preview }) {
  const tables = confirmableTables(preview);
  if (!tables.length) return null;
  return (
    <div style={{ padding: '6px 14px', borderTop: '1px solid var(--border-subtle)', color: 'var(--color-warning)' }}>
      Placeholder tables that now contain data ({tables.length}): {tables.map((t) => t.dataset).join(', ')}.
      {' '}<span style={{ color: 'var(--text-tertiary)' }}>To use one as the real source, open this model in the panel below.</span>
    </div>
  );
}
