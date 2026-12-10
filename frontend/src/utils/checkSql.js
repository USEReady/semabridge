// Check & plan: the "Databricks SQL" section and the model switcher.
// Everything comes from the plan the page already loaded; nothing is fetched here.

/** A model's display name without the 32-hex upload prefix and the file extension. */
export function cleanModelName(label) {
  const text = String(label || '').split(/[\\/]/).pop();
  return text.replace(/^[0-9a-f]{32}_/i, '').replace(/\.(pbix|pbit)$/i, '') || text;
}

const key = (s) => String(s || '').trim().toLowerCase();

/** Power BI formulas from the check's mappings: {measures: name -> DAX, columns: "table.column" -> DAX}. */
export function daxLookup(result) {
  const measures = new Map();
  const columns = new Map();
  (result?.entity_mappings || result?.mappings || []).forEach((m) => {
    const dax = String(m?.source_expression || '').trim();
    if (!dax) return;
    const kind = key(m.entity_kind);
    const name = m.source_name || String(m.source_path || '').split('.').pop();
    if (kind === 'measure' || kind === 'metric') {
      if (!measures.has(key(name))) measures.set(key(name), dax);
    } else if (kind === 'column' || kind === 'dimension') {
      columns.set(`${key(m.source_table)}.${key(name)}`, dax);
    }
  });
  return { measures, columns };
}

/** One entry per planned view: its measures and fields with their Databricks SQL (and the
 * Power BI DAX when the check result has it), and the full definition when present. */
export function sqlViews(plan, result = null) {
  const dax = daxLookup(result);
  const defs = new Map((plan?.definitions || []).map((d) => [d.view, d]));
  return (plan?.views || []).map((v) => {
    const def = defs.get(v.name) || null;
    return {
      view: v.name,
      fqn: def?.fqn || v.name,
      measures: (v.measures || []).map((m) => ({
        name: m.name, source: m.source_name || m.display_name || m.name, expr: m.expr || '',
        dax: dax.measures.get(key(m.source_name || m.display_name || m.name)) || '',
        approximate: m.semantic_status === 'approximate', custom: m.semantic_status === 'custom',
      })),
      fields: (v.fields || []).map((f) => ({
        name: f.name, source: f.display_name || f.column || f.name, expr: f.expr || '', table: f.dataset || '',
        dax: dax.columns.get(`${key(f.dataset)}.${key(f.column || f.display_name)}`) || '',
      })),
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
