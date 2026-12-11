/**
 * Check & plan field rows (Databricks): one row per Power BI field with one line per
 * OCCURRENCE (a field can be in several views, with a different name and status in
 * each), and plain-language reasons classified by WHO limits it -- never overstated.
 * Pure functions; the wizard's DryRunMappingTable is not affected.
 */

export const CLASSES = {
  model: { label: 'Model issue (check in Power BI)', order: 1 },
  databricks: { label: 'Databricks limitation', order: 2 },
  semabridge: { label: 'SemaBridge limitation', order: 3 },
  depends: { label: 'Depends on another field', order: 4 },
  choice: { label: 'Your choice', order: 5 },
  column: { label: 'Not a field', order: 6 },
  other: { label: 'Other', order: 9 },
};

const fieldPath = (dataset, column) => `datasets.${dataset}.columns.${column}`;
const measurePath = (name) => `metrics.${name}`;

const COMPOSITION = new Set([
  'needs_composition', 'composition_unsupported', 'mixed_grain_needs_composition', 'ambiguous_composition_root',
  'mixed_view_unproven',
]);

/** A left-out measure's reason: { cls, key, text }. */
export function classifyLeftOut(lo) {
  const reason = String(lo?.reason || '');
  const detail = String(lo?.detail || '');
  const d = detail.toLowerCase();
  const dep = detail.match(/depends on \[([^\]]+)\]/i);
  if (reason === 'user_excluded') return { cls: 'choice', key: 'excluded', text: 'Excluded by you (tick it again to include).' };
  if (reason === 'custom_invalid') return { cls: 'choice', key: 'custom_invalid', text: detail || 'Your expression cannot be used.' };
  if (reason === 'custom_dependency') return { cls: 'depends', key: 'custom_dependency', text: detail || 'Built on a measure you rewrote.' };
  if (/strict mode/i.test(detail)) {
    return { cls: 'choice', key: 'strict_mode', text: 'Left out by Strict mode (switch to Approximate and re-plan to include it).' };
  }
  if (reason === 'depends_on' || reason === 'measure_dependency') {
    return { cls: 'depends', key: 'depends_on', text: dep ? `Built on a measure that was left out: ${dep[1]}.` : 'Built on a measure that was left out.' };
  }
  if (reason === 'view_not_selected') return { cls: 'choice', key: 'view_not_selected', text: 'Its view is not selected.' };
  if (reason === 'table_skipped') return { cls: 'choice', key: 'table_skipped', text: 'Needs a table that is skipped in the table settings.' };
  if (reason === 'unrecognised_pattern') {
    const fn = detail.match(/function\s+([A-Z][A-Z0-9_.]*)/i);
    return { cls: 'semabridge', key: 'unrecognised_pattern', text: `Uses ${fn ? fn[1] : 'a DAX function'}, which SemaBridge doesn't translate yet.` };
  }
  if (reason === 'filter_removal_unsupported') {
    return { cls: 'databricks', key: 'filter_removal', text: 'Removes report filters (ALL / REMOVEFILTERS): metric views cannot ignore the filters of a query.' };
  }
  if (reason === 'filter_semantics_differ') {
    return { cls: 'databricks', key: 'filter_semantics', text: 'Its filters would behave differently in a metric view than in Power BI.' };
  }
  if (reason === 'count_attribution_ambiguous') {
    return { cls: 'semabridge', key: 'count_attribution', text: "Counts rows of several tables that SemaBridge can't combine in one view yet." };
  }
  if (COMPOSITION.has(reason)) {
    return { cls: 'semabridge', key: 'composition', text: "Combines several tables in a way SemaBridge can't put in one view yet." };
  }
  if (reason === 'ambiguous_path') {
    return { cls: 'model', key: 'ambiguous_path', text: 'Several relationship paths join its tables: SemaBridge cannot tell which one Power BI uses.' };
  }
  if (reason === 'constant_zero_row') return { cls: 'semabridge', key: 'constant', text: 'A constant with no rows to read from: not translated.' };
  if (reason === 'conversion_failed') return classifyConversion(detail, d);
  return { cls: 'other', key: reason || 'other', text: detail || reason || 'Left out.' };
}

function classifyConversion(detail, d) {
  const cols = detail.match(/(?:missing from the source model[^:]*|did not find in the model):\s*(.+?)(?:\.\s|$)/i);
  if (/missing from the|did not find in the model/.test(d)) {
    return {
      cls: 'model', key: 'missing_column',
      text: `Refers to a column SemaBridge did not find in the model${cols ? `: ${cols[1]}` : ''}. It may be renamed or removed in Power BI, or read differently; check the measure.`,
    };
  }
  const unresolved = detail.match(/unresolved metric\(s\):\s*'([^']+)'/i);
  if (unresolved) return { cls: 'depends', key: 'unresolved', text: `Built on a measure SemaBridge could not resolve: ${unresolved[1]}.` };
  if (/window/.test(d)) {
    return { cls: 'databricks', key: 'window', text: 'Compares against a total over other rows (window calculation): not supported in Databricks metric views.' };
  }
  if (/\brank/.test(d)) return { cls: 'databricks', key: 'ranking', text: 'Ranking: not supported in Databricks metric views.' };
  if (/allexcept|removefilters|\ball\b|re-partition/.test(d)) {
    return { cls: 'databricks', key: 'filter_removal', text: 'Removes report filters (ALL / REMOVEFILTERS): metric views cannot ignore the filters of a query.' };
  }
  if (/text result|string valu/.test(d)) return { cls: 'semabridge', key: 'text_result', text: 'Returns text: SemaBridge only translates numeric measures for now.' };
  if (/compile-time constant|no column\/measure\/table reference/.test(d)) {
    return { cls: 'semabridge', key: 'constant', text: 'A constant with no table data: nothing to aggregate, not translated.' };
  }
  if (/aggregating dimension column/.test(d)) {
    return { cls: 'semabridge', key: 'dimension_aggregate', text: "Aggregates a grouping column, which SemaBridge doesn't translate yet." };
  }
  return { cls: 'semabridge', key: 'dax_shape', text: `A DAX shape SemaBridge doesn't translate yet${detail ? ` (${detail.replace(/^BY_DESIGN_EXCLUDED:\s*/, '')})` : ''}.` };
}

/** A column that is not a field: { cls, key, text } from the server's column reasons. */
export function classifyColumn(entry) {
  if (!entry) return { cls: 'other', key: 'not_checked', text: 'Not checked.' };
  if (entry.reason === 'not_in_source_table' || entry.reason === 'ambiguous_column') {
    return { cls: 'model', key: entry.reason, text: entry.text };
  }
  if (entry.reason === 'many_side') return { cls: 'databricks', key: entry.reason, text: entry.text };
  if (entry.reason === 'calculated_not_read') return { cls: 'semabridge', key: entry.reason, text: entry.text };
  if (entry.reason === 'table_skipped') return { cls: 'choice', key: entry.reason, text: entry.text };
  return { cls: 'column', key: entry.reason, text: entry.text };
}

function approximate(m) {
  return m?.semantic_status === 'approximate'
    || [...(m?.warnings || []), String(m?.comment || '')].some((t) => String(t).toLowerCase().includes('approximate'));
}

/**
 * Rows for the field list: [{ path, kind, name, table, occurrences, status, reason, saved, synonyms }].
 * occurrences: [{ view, name, status: in_view|approximate, note }] -- one per view.
 */
export function buildFieldRows({ plan, result = null, columnReasons = [], renames = [] }) {
  const rows = new Map();
  const row = (path, kind, name, table) => {
    if (!rows.has(path)) rows.set(path, { path, kind, name, table, occurrences: [], status: null, reason: null, saved: null, synonyms: [] });
    return rows.get(path);
  };
  const requests = new Map((plan?.name_requests || []).map((r) => [String(r.source_path), r]));
  const noteFor = (path, view) => {
    const per = (requests.get(path)?.views || []).find((v) => v.view === view);
    if (!per || per.status === 'kept') return '';
    return per.reason ? `renamed in this view: ${per.reason}` : 'renamed in this view';
  };
  (plan?.views || []).forEach((v) => {
    (v.fields || []).forEach((f) => {
      const path = fieldPath(f.dataset, f.column);
      row(path, 'column', f.column, f.dataset).occurrences.push({ view: v.name, name: f.name, status: 'in_view', note: noteFor(path, v.name) });
    });
    (v.measures || []).forEach((m) => {
      const path = measurePath(m.source_name);
      row(path, 'measure', m.source_name, '').occurrences.push({
        view: v.name, name: m.name, note: noteFor(path, v.name),
        status: m.semantic_status === 'custom' ? 'custom' : approximate(m) ? 'approximate' : 'in_view',
      });
    });
  });
  (plan?.left_out || []).forEach((lo) => {
    if (!lo?.measure) return;
    const r = row(measurePath(lo.measure), 'measure', lo.measure, '');
    if (!r.occurrences.length) r.reason = classifyLeftOut(lo);
  });
  (columnReasons || []).forEach((c) => {
    const r = row(fieldPath(c.dataset, c.column), 'column', c.column, c.dataset);
    if (!r.occurrences.length) r.reason = classifyColumn(c);
  });
  (result?.entity_mappings || result?.mappings || []).forEach((m) => {
    const path = String(m?.source_path || '');
    if (!path || !['measure', 'column', 'metric', 'dimension'].includes(String(m.entity_kind || '').toLowerCase())) return;
    const kind = ['measure', 'metric'].includes(String(m.entity_kind).toLowerCase()) ? 'measure' : 'column';
    const r = row(path, kind, m.source_name || path.split('.').pop(), m.source_table || '');
    const syn = m.synonyms || m.synonym_overrides || [];
    if (Array.isArray(syn) && syn.length) r.synonyms = syn.map(String);
  });
  const saved = new Map((renames || []).map((x) => [String(x.source_path), x]));
  for (const r of rows.values()) {
    if (saved.has(r.path)) r.saved = saved.get(r.path);
    if (r.occurrences.length) {
      r.status = r.occurrences.some((o) => o.status === 'custom') ? 'custom'
        : r.occurrences.some((o) => o.status === 'approximate') ? 'approximate' : 'in_view';
    } else if (r.reason) {
      r.status = r.kind === 'measure' ? 'left_out' : 'not_field';
    } else {
      r.status = 'not_checked';
      r.reason = { cls: 'other', key: 'not_checked', text: 'Not checked.' };
    }
  }
  return [...rows.values()].sort((a, b) => (a.table || '').localeCompare(b.table || '') || a.name.localeCompare(b.name));
}

export const FILTERS = [
  { key: 'all', label: 'All' },
  { key: 'in_view', label: 'In views' },
  { key: 'approximate', label: 'Approximate' },
  { key: 'custom', label: 'Written by you' },
  { key: 'left_out', label: 'Left out' },
  { key: 'columns', label: 'Columns' },
  { key: 'measures', label: 'Measures' },
];

export function filterRows(rows, filter = 'all', query = '') {
  const q = String(query || '').trim().toLowerCase();
  return (rows || []).filter((r) => {
    if (filter === 'in_view' && !['in_view', 'approximate', 'custom'].includes(r.status)) return false;
    if (filter === 'approximate' && r.status !== 'approximate') return false;
    if (filter === 'custom' && r.status !== 'custom') return false;
    if (filter === 'left_out' && r.status !== 'left_out' && r.status !== 'not_field') return false;
    if (filter === 'columns' && r.kind !== 'column') return false;
    if (filter === 'measures' && r.kind !== 'measure') return false;
    if (!q) return true;
    return [r.name, r.table, ...r.occurrences.map((o) => `${o.view} ${o.name}`)].join(' ').toLowerCase().includes(q);
  });
}

/** Rows not in any view, grouped by class then reason:
 *  [{ cls, label, reasons: [{ key, text, rows }] }] in a stable order. */
export function groupNotPlaced(rows) {
  const byCls = new Map();
  (rows || []).filter((r) => r.reason && !r.occurrences.length).forEach((r) => {
    const cls = CLASSES[r.reason.cls] ? r.reason.cls : 'other';
    if (!byCls.has(cls)) byCls.set(cls, new Map());
    const key = `${r.kind}:${r.reason.key}`;
    const reasons = byCls.get(cls);
    if (!reasons.has(key)) reasons.set(key, { key, kind: r.kind, text: r.reason.text, rows: [] });
    reasons.get(key).rows.push(r);
  });
  return [...byCls.entries()]
    .sort((a, b) => CLASSES[a[0]].order - CLASSES[b[0]].order)
    .map(([cls, reasons]) => ({ cls, label: CLASSES[cls].label, reasons: [...reasons.values()].sort((a, b) => b.rows.length - a.rows.length) }));
}

/** Counts for the filter chips. */
export function statusCounts(rows) {
  const c = { all: 0, in_view: 0, approximate: 0, custom: 0, left_out: 0, columns: 0, measures: 0 };
  (rows || []).forEach((r) => {
    c.all += 1;
    if (['in_view', 'approximate', 'custom'].includes(r.status)) c.in_view += 1;
    if (r.status === 'approximate') c.approximate += 1;
    if (r.status === 'custom') c.custom += 1;
    if (r.status === 'left_out' || r.status === 'not_field') c.left_out += 1;
    if (r.kind === 'column') c.columns += 1; else c.measures += 1;
  });
  return c;
}
