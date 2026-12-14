/**
 * Check & plan tab (Databricks projects): pure helpers -- the status line of each
 * model, the banners, the progress of a running check, and saving one "options"
 * value into the project YAML (other text untouched).
 */
import { parseDocument } from 'yaml';

export const FRESHNESS_TEXT = {
  settings_changed: 'Settings changed since the last check: run the check again.',
  replan_needed: 'Renames or planner options changed since this plan: re-plan or run the check.',
};

/** One model's status: { tone: ok|warn|n, text }. */
export function modelStatus(model) {
  const plan = model?.plan;
  if (!plan) return { tone: 'n', text: 'No current plan: run the check.' };
  if (model.freshness && FRESHNESS_TEXT[model.freshness]) return { tone: 'warn', text: FRESHNESS_TEXT[model.freshness] };
  if (plan.plan_status === 'stale') return { tone: 'warn', text: `The plan is out of date${plan.plan_error ? `: ${plan.plan_error}` : ''}.` };
  const parts = [`${plan.views || 0} view${plan.views === 1 ? '' : 's'}`, `${plan.measures_placed || 0} measures in views`];
  if (plan.measures_left_out) parts.push(`${plan.measures_left_out} left out`);
  const codes = plan.blocker_codes || [];
  const placeholders = plan.placeholder_tables || [];
  if (plan.publication_blocked && codes.length && codes.every((c) => c === MISSING_SOURCE) && placeholders.length) {
    // Only missing sources: deploy can create empty placeholder tables. A decision, not a blocker.
    const n = placeholders.length;
    return {
      tone: 'placeholder', label: 'Ready (placeholders)',
      text: `Ready · ${n} table${n === 1 ? '' : 's'} use${n === 1 ? 's' : ''} empty placeholders (no real data): ${placeholders.join(', ')} · ${parts.join(' · ')}`,
    };
  }
  if (plan.publication_blocked) return { tone: 'warn', text: 'Checked: something blocks publishing (see the plan).' };
  return { tone: 'ok', text: `Ready · ${parts.join(' · ')}` };
}

export const MISSING_SOURCE = 'source_table_missing';

/** The short label of a model's status pill. */
export function statusLabel(st) {
  if (st.label) return st.label;
  if (st.tone === 'ok') return 'Ready';
  if (st.tone === 'warn') return 'Needs attention';
  return 'Not checked';
}

/** When the model's plan was checked, in words ('' when unknown). */
export function checkedWhen(model, now = Date.now()) {
  const at = Number(model?.checked_at || 0) * 1000;
  if (!at) return '';
  const mins = Math.round((now - at) / 60000);
  if (mins < 1) return 'checked just now';
  if (mins < 60) return `checked ${mins} min ago`;
  const hours = Math.round(mins / 60);
  if (hours < 24) return `checked ${hours} h ago`;
  return `checked ${new Date(at).toLocaleDateString()}`;
}

/** Banners for the whole tab: [{ tone, text }]. */
export function checkBanners(status) {
  const out = [];
  const models = status?.models || [];
  if ((status?.deploy_running || []).length) {
    const schemas = [...new Set(status.deploy_running.map((r) => `${r.catalog}.${r.schema}`))].join(', ');
    out.push({ tone: 'info', text: `A deploy is running for ${schemas}. A check is allowed; the running deploy keeps the plan it previewed.` });
  }
  if (models.some((m) => m.freshness === 'settings_changed')) {
    out.push({ tone: 'warn', text: 'Settings changed since the last check: run the check again before deploying.' });
  }
  if (models.length && models.every((m) => !m.plan)) {
    out.push({ tone: 'n', text: 'No current plan: run the check.' });
  }
  return out;
}

/** Progress of a running check job: { running, done, total, failed, text }. */
export function jobProgress(job) {
  const files = job?.files || [];
  const total = files.length;
  const done = files.filter((f) => !['pending', 'running'].includes(f.status)).length;
  const failed = files.filter((f) => f.status === 'failed').length;
  const running = Boolean(job) && (job.status === 'running' || job.status === 'pending' || done < total);
  const text = running
    ? `Checking${total > 1 ? ` ${done} of ${total} models finished` : ''}…`
    : failed ? `Check finished: ${failed} model${failed === 1 ? '' : 's'} failed.` : 'Check finished.';
  return { running, done, total, failed, text };
}

/** Which model keys a job's files belong to (the job reports file labels and refs). */
export function jobFileForModel(job, model) {
  const files = job?.files || [];
  if (!model) return null;
  const wanted = (model.files || []).map((f) => String(f || '').replace(/\\/g, '/').toLowerCase());
  return files.find((f) => wanted.includes(String(f.source_ref || f.pbix_path || '').replace(/\\/g, '/').toLowerCase())) || null;
}

/** The project YAML with options.<key> set; everything else kept as written. */
export function setYamlOption(yamlText, key, value) {
  const doc = parseDocument(String(yamlText || ''));
  if (doc.errors?.length) throw new Error('The saved settings could not be read.');
  doc.setIn(['options', key], value);
  return doc.toString();
}

/** options.<key> of the project YAML (fallback when absent). */
export function yamlOption(yamlText, key, fallback = false) {
  try {
    const value = parseDocument(String(yamlText || '')).getIn(['options', key]);
    return value === undefined || value === null ? fallback : Boolean(value);
  } catch {
    return fallback;
  }
}

/** A 409 from a config save made with a stale base version. */
export function isConfigConflict(err) {
  const detail = err?.payload?.detail;
  return err?.status === 409 && (detail?.code === 'config_changed' || /saved elsewhere/i.test(String(err?.message || '')));
}
