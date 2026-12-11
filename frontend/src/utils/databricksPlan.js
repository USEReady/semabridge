/**
 * databricksPlan -- reading the backend's Databricks metric-view plan
 * (databricks_view_plan) on the screen. The planner is authoritative for
 * final names and clashes: nothing here derives a name; it only matches plan
 * entries to dry-run rows by source identity (table + column, or measure).
 */
import { collectMappingOverrides } from './multiFileDryRunReadiness.js';

const fieldPath = (dataset, column) => `datasets.${dataset}.columns.${column}`;
const measurePath = (name) => `metrics.${name}`;

/** Map source_path -> [{ view, name, kind }] (a field can be in several views). */
export function plannedNamesBySourcePath(plan) {
  const out = new Map();
  const add = (path, entry) => {
    if (!out.has(path)) out.set(path, []);
    out.get(path).push(entry);
  };
  (plan?.views || []).forEach((view) => {
    (view.fields || []).forEach((f) => add(fieldPath(f.dataset, f.column), { view: view.name, name: f.name, kind: 'field' }));
    (view.measures || []).forEach((m) => add(measurePath(m.source_name), { view: view.name, name: m.name, kind: 'measure' }));
  });
  return out;
}

/** source_path -> { placements: [{view, name, expr, approximate}], leftOut: {reason, detail} | null }:
 * the planner's CURRENT planned expression per metric view (the final SQL that
 * deploys, not the intermediate converted SQL) and, for a measure that was not
 * placed, why. Read-only view of the plan. */
export function plannedDetailsBySourcePath(plan) {
  const out = new Map();
  const get = (path) => {
    if (!out.has(path)) out.set(path, { placements: [], leftOut: null });
    return out.get(path);
  };
  const approx = (m) => [...(m.warnings || []), String(m.comment || '')]
    .some((t) => String(t).toLowerCase().includes('approximate'));
  (plan?.views || []).forEach((view) => {
    (view.fields || []).forEach((f) => get(fieldPath(f.dataset, f.column)).placements.push(
      { view: view.name, name: f.name, expr: f.expr || null, approximate: false }));
    (view.measures || []).forEach((m) => get(measurePath(m.source_name)).placements.push(
      { view: view.name, name: m.name, expr: m.expr || null, approximate: approx(m) }));
  });
  (plan?.left_out || []).forEach((lo) => {
    if (lo?.measure) get(measurePath(lo.measure)).leftOut = { reason: lo.reason || null, detail: lo.detail || null };
  });
  return out;
}

/** source_path -> the plan's outcome for a saved name (name_requests). */
export function nameRequestsBySourcePath(plan) {
  const out = new Map();
  (plan?.name_requests || []).forEach((r) => out.set(String(r.source_path), r));
  return out;
}

/** Measures the user can untick: every approximate placed measure, plus the
 * ones already excluded (so they can be ticked back). */
export function approximateMeasureChoices(plan) {
  const excluded = new Set(plan?.settings?.excluded_measures || []);
  const items = [];
  (plan?.views || []).forEach((view) => (view.measures || []).forEach((m) => {
    if (m.semantic_status === 'approximate') {
      items.push({ source_name: m.source_name, name: m.name, view: view.name, comment: m.comment || '', excluded: false });
    }
  }));
  (plan?.left_out || []).forEach((lo) => {
    if (excluded.has(lo.measure)) items.push({ source_name: lo.measure, name: '', view: '', comment: lo.detail || '', excluded: true });
  });
  return items.sort((a, b) => a.source_name.localeCompare(b.source_name));
}

/** Measures left out only because a measure they depend on was unticked. */
export function excludedDependents(plan) {
  const excluded = new Set(plan?.settings?.excluded_measures || []);
  return (plan?.left_out || []).filter((lo) => !excluded.has(lo.measure)
    && (lo.reason === 'depends_on' || lo.reason === 'user_excluded') && (lo.root_cause || lo.detail));
}

export function planStatus(plan) {
  const meta = plan?.meta || {};
  return { status: meta.status || 'valid', revision: Number(meta.revision || 0), error: meta.error || '',
    basis: meta.basis || {}, cacheRef: meta.cache_ref || null };
}

/** Body for POST /projects/{id}/databricks/replan. */
export function buildReplanBody({ plan, rows = [], sections = null, planner = null, revision = Date.now(), savedOnly = false }) {
  const ref = plan?.meta?.cache_ref || {};
  if (savedOnly) {
    // Project page: the server re-plans from the SAVED renames and planner options.
    return { cache_project_id: ref.project_id || undefined, model_subdir: ref.model_subdir || undefined, revision };
  }
  return {
    cache_project_id: ref.project_id || undefined,
    model_subdir: ref.model_subdir || undefined,
    mappings_overrides: collectMappingOverrides(sections ? { sections, targetType: 'databricks' } : { rows, targetType: 'databricks' }),
    ...(planner ? { planner } : {}),
    revision,
  };
}

/** The project id to address a plan request to: the real project, else the wizard ("preview"). */
export function planRequestProjectId(projectId) {
  const id = String(projectId || '').trim();
  return !id || id === 'preview' || id.startsWith('preview-') ? 'preview' : id;
}

/** Keeps only the newest response: an older revision never replaces a newer plan. */
export function newerPlan(current, incoming) {
  if (!incoming) return current;
  if (!current) return incoming;
  return Number(incoming?.meta?.revision || 0) >= Number(current?.meta?.revision || 0) ? incoming : current;
}

/** Blocker code the deploy can resolve by creating empty placeholder tables
 * (backend: deploy/prepare.py STUB_RESOLVABLE). A decision, not a hard stop. */
export const MISSING_SOURCE = 'source_table_missing';

/**
 * Step 5 findings in three visibly different groups:
 *  - blockers  : stop publication until fixed;
 *  - decisions : need a choice -- tables with no source (decided at deploy:
 *                create empty tables?) and approximate measures (keep / leave out);
 *  - info      : notes only (skipped relationships, view and definition notes,
 *                table-binding warnings).
 */
export function classifyPlanFindings(plan, bindingPlan = null) {
  const all = plan?.blockers || [];
  const blockers = all.filter((b) => b.code !== MISSING_SOURCE);
  const missingTables = all.filter((b) => b.code === MISSING_SOURCE).map((b) => ({
    table: b.table || '', views: b.views || [], message: b.message || '',
  }));
  const approximate = approximateMeasureChoices(plan);
  const info = [];
  (plan?.notes || []).forEach((n) => info.push({ source: 'plan', text: String(n) }));
  (plan?.views || []).forEach((v) => (v.notes || []).forEach((n) => info.push({ source: v.name, text: String(n) })));
  (plan?.definitions || []).forEach((d) => (d.warnings || []).forEach((w) => info.push({ source: d.view, text: String(w) })));
  (bindingPlan?.warnings || []).forEach((w) => {
    const text = typeof w === 'string' ? w : w?.message;
    if (text) info.push({ source: 'tables', text });
  });
  return { blockers, decisions: { missingTables, approximate }, info,
    needsAttention: blockers.length + missingTables.length + approximate.length };
}

/**
 * One row per Power BI table for the merged Tables tab: the planner's location
 * and status, plus everything the table-binding check reported (how it was
 * matched, missing columns, placeholder columns, skipped).
 */
export function mergedTableRows(plan, bindingPlan = null) {
  const byDataset = new Map();
  (plan?.tables || []).forEach((t) => {
    byDataset.set(t.dataset, {
      dataset: t.dataset,
      location: [t.catalog, t.schema, t.name].filter(Boolean).join('.'),
      planStatus: t.status || '',
    });
  });
  (bindingPlan?.tables || []).forEach((t) => {
    const row = byDataset.get(t.dataset) || { dataset: t.dataset, location: '', planStatus: '' };
    row.action = t.action || '';
    row.boundTo = t.table || '';
    row.matchedBy = t.matched_by || '';
    row.missingColumns = Array.isArray(t.missing_columns) ? t.missing_columns : [];
    row.stubColumns = Array.isArray(t.stub_columns) ? t.stub_columns.length : null;
    byDataset.set(t.dataset, row);
  });
  return [...byDataset.values()].sort((a, b) => a.dataset.localeCompare(b.dataset));
}

/** Where the metric views go ("catalog.schema"): the plan's output location, else the
 *  first model plan that has one (multi-model check). Never a field name. */
export function databricksDestination(plan, sections = []) {
  const fromPlan = plan?.settings?.output_location;
  if (fromPlan) return fromPlan;
  for (const section of sections || []) {
    const location = section?.result?.databricks_view_plan?.settings?.output_location;
    if (location) return location;
  }
  return '<catalog>.<schema>';
}

/** Measures the plan left out only because of Strict mode (their reason says so). */
export function strictModeLeftOut(plan) {
  return (plan?.left_out || [])
    .filter((lo) => /strict mode/i.test(String(lo?.detail || '')))
    .map((lo) => lo.measure)
    .filter(Boolean)
    .sort((a, b) => a.localeCompare(b));
}
