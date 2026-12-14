// Check and plan: the "Databricks SQL" section and the model switcher.
// Everything comes from the plan the page already loaded; nothing is fetched here.

/** A model's display name without the 32-hex upload prefix and the file extension. */
export function cleanModelName(label) {
  const text = String(label || '').split(/[\\/]/).pop();
  return text.replace(/^[0-9a-f]{32}_/i, '').replace(/\.(pbix|pbit)$/i, '') || text;
}

const key = (s) => String(s || '').trim().toLowerCase();

/** A column mapping's table: its own field, else read from "datasets.<Table>.columns.<Column>". */
function mappingTable(m) {
  if (m?.source_table) return m.source_table;
  const match = /^datasets\.(.+)\.columns\.[^.]+$/.exec(String(m?.source_path || ''));
  return match ? match[1] : '';
}

/** From the check's mappings: measure DAX by name, and per column ("table.column") its
 * DAX (calculated columns), Power BI data type and synonyms. */
export function daxLookup(result) {
  const measures = new Map();
  const columns = new Map();
  const columnInfo = new Map();
  (result?.entity_mappings || result?.mappings || []).forEach((m) => {
    const dax = String(m?.source_expression || '').trim();
    const kind = key(m?.entity_kind);
    const name = m?.source_name || String(m?.source_path || '').split('.').pop();
    if (kind === 'measure' || kind === 'metric') {
      if (dax && !measures.has(key(name))) measures.set(key(name), dax);
    } else if (kind === 'column' || kind === 'dimension') {
      const k = `${key(mappingTable(m))}.${key(name)}`;
      if (dax) columns.set(k, dax);
      columnInfo.set(k, {
        type: m.source_data_type || '',
        synonyms: Array.isArray(m.synonyms) ? m.synonyms.map(String) : [],
      });
    }
  });
  return { measures, columns, columnInfo };
}

/** Lowercase-with-underscores form of a Power BI name, as Databricks names are cleaned:
 * camel case split (AccountID -> account_id), % -> pct, other symbols -> _. */
export function snakeName(text) {
  return String(text || '')
    .replace(/%/g, ' pct ')
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/([A-Z]+)([A-Z][a-z])/g, '$1_$2')
    .toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '');
}

/** Why the Databricks name differs from the Power BI name (null when it does not). */
export function nameChange(original, final, renameWhy = '') {
  if (renameWhy) return renameWhy.charAt(0).toUpperCase() + renameWhy.slice(1);
  if (!original || !final || original === final) return null;
  const snake = snakeName(original);
  if (final === snake) return 'Lowercase with underscores (Databricks naming)';
  if (snake && final.endsWith(`_${snake}`)) return 'Table name added to keep it unique in the view';
  return 'Renamed to fit Databricks naming';
}

/** The physical column a simple field reference reads (the last backticked name). */
function physicalColumn(expr) {
  const names = [...String(expr || '').matchAll(/`([^`]+)`/g)].map((m) => m[1]);
  const simple = /^\s*(source\.)?(`[^`]+`\.)*`[^`]+`\s*$/.test(String(expr || ''));
  return simple && names.length ? names[names.length - 1] : '';
}

/** The join chain a field is reached through ("source" = the view's own table). */
function joinChain(view, path) {
  const parts = String(path || 'source').split('.').filter((p) => p && p !== 'source');
  if (!parts.length) return [];
  const joins = new Map((view.joins || []).map((j) => [j.alias || j.name, j]));
  return parts.map((alias) => {
    const j = joins.get(alias);
    const rel = Array.isArray(j?.relationship) ? j.relationship : null;
    const on = rel && Array.isArray(rel[1]) ? rel[1].join(', ') : '';
    return { table: j?.dataset || alias, on };
  });
}

const TABLE_STATE = {
  bound: '',
  proposed_not_created: 'placeholder, not created yet',
  stub: 'empty placeholder table',
};

/** One entry per planned view: its measures and fields with their Databricks SQL (and the
 * Power BI DAX when the check result has it), and the full definition when present. */
export function sqlViews(plan, result = null) {
  const dax = daxLookup(result);
  const defs = new Map((plan?.definitions || []).map((d) => [d.view, d]));
  const tables = new Map((plan?.tables || []).map((t) => [t.dataset, t]));
  const renameWhy = new Map((plan?.renames || []).map((r) => [
    `${r.view}|${key(r.source_id?.table)}|${key(r.source_id?.name || r.original)}|${r.final}`, r.why || '']));
  const why = (view, table, name, final) => renameWhy.get(`${view}|${key(table)}|${key(name)}|${final}`) || '';
  return (plan?.views || []).map((v) => {
    const def = defs.get(v.name) || null;
    return {
      view: v.name,
      fqn: def?.fqn || v.name,
      measures: (v.measures || []).map((m) => {
        const source = m.source_name || m.display_name || m.name;
        return {
          name: m.name, source, expr: m.expr || '',
          dax: dax.measures.get(key(source)) || '',
          approximate: m.semantic_status === 'approximate', custom: m.semantic_status === 'custom',
          nameChange: nameChange(source, m.name, why(v.name, m.source_id?.table, m.source_id?.name || source, m.name)),
        };
      }),
      fields: (v.fields || []).map((f) => {
        const column = f.column || f.display_name || f.name;
        const k = `${key(f.dataset)}.${key(column)}`;
        const info = dax.columnInfo.get(k) || {};
        const t = tables.get(f.dataset) || null;
        const physical = physicalColumn(f.expr);
        const location = t && t.catalog && t.schema && t.name ? `${t.catalog}.${t.schema}.${t.name}` : '';
        const typed = (t?.columns || []).find((c) => key(c.name) === key(physical));
        return {
          name: f.name, source: f.display_name || column, expr: f.expr || '', table: f.dataset || '',
          dax: dax.columns.get(k) || '',
          powerBi: f.dataset ? `${f.dataset}[${column}]` : column,
          powerBiType: info.type || '',
          reads: location && physical ? `${location}.${physical}` : '',
          readsType: typed?.type || '',
          tableState: t ? (TABLE_STATE[t.status] ?? String(t.status || '').replace(/_/g, ' ')) : '',
          via: joinChain(v, f.path),
          viewTable: v.source_dataset || '',
          nameChange: nameChange(column, f.name, why(v.name, f.dataset, column, f.name)),
          synonyms: info.synonyms?.length ? info.synonyms : (f.synonyms || []).map(String),
          description: f.description || '',
        };
      }),
      createSql: def?.create_sql || '',
    };
  });
}

/** Rows whose Databricks name, Power BI name, SQL or DAX contains the query (case ignored). */
export function filterSqlRows(rows, query) {
  const q = String(query || '').trim().toLowerCase();
  if (!q) return rows;
  return rows.filter((r) => [r.name, r.source, r.expr, r.dax].some((x) => String(x || '').toLowerCase().includes(q)));
}
