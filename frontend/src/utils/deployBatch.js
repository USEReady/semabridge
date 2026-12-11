// "Deploy all models" (Databricks): pure helpers for the batch panel.

/** Models ticked by default: a current (not stale) plan that is new or differs from what is deployed. */
export function defaultBatchSelection(models) {
  return (Array.isArray(models) ? models : [])
    .filter((m) => m?.plan && m.plan.plan_status !== 'stale')
    .filter((m) => !m.deployed?.revision || m.deployed.revision !== m.plan.plan_revision)
    .map((m) => m.plan.model_subdir || m.model_key || '');
}

/** Can a model be selected at all (it needs a current plan)? */
export function batchSelectable(model) {
  return Boolean(model?.plan && model.plan.plan_status !== 'stale');
}

export const ITEM_LABELS = {
  queued: 'Queued', running: 'Deploying…', verified: 'Verified', partial: 'Partly deployed',
  failed: 'Failed', blocked: 'Blocked', skipped: 'Skipped', uncertain: 'Uncertain: run Reconcile',
};

export const BATCH_LABELS = {
  queued: 'Starting', running: 'Deploying', finished: 'Finished', stopped: 'Stopped',
  cancelled: 'Cancelled', interrupted: 'Interrupted: the server stopped',
};

export function itemTone(status) {
  if (status === 'verified') return 'ok';
  if (status === 'failed' || status === 'uncertain') return 'err';
  if (status === 'partial' || status === 'blocked') return 'warn';
  return 'neutral';
}

/** Still moving on the server (keep polling)? */
export function batchIsOpen(batch) {
  return ['queued', 'running'].includes(batch?.status);
}

/** The confirm request for the models the preview found deployable, in the order shown. */
export function batchConfirmItems(preview) {
  const ok = new Set(preview?.deployable || []);
  return (preview?.models || [])
    .filter((m) => ok.has(m.model_key) && m.intent?.intent_id)
    .map((m) => ({ model_subdir: m.model_key, intent_id: m.intent.intent_id, cache_project_id: m.cache_project_id || null }));
}

/** Everyone who can read the incomplete views, across the deployable models (one confirmation). */
export function batchReaders(preview) {
  const ok = new Set(preview?.deployable || []);
  const seen = new Map();
  for (const m of preview?.models || []) {
    if (!ok.has(m.model_key)) continue;
    for (const a of m.destination_access || []) {
      const key = `${a.principal}|${a.via || a.source || ''}`;
      if (!seen.has(key)) seen.set(key, a);
    }
  }
  return [...seen.values()];
}

export function batchNeedsAcknowledgement(preview) {
  const ok = new Set(preview?.deployable || []);
  return (preview?.models || []).some((m) => ok.has(m.model_key) && m.intent?.requires_access_acknowledgement);
}

/** Models whose deploy in this batch left verified views (the only ones a Genie update may use). */
export function batchDeployedModels(batch) {
  return (batch?.items || []).filter((it) => it.status === 'verified' || it.status === 'partial').map((it) => it.model_key);
}

/** The model's readable name (its .pbix / Fabric name), else its key. */
export function modelName(model) {
  return model?.source_name || model?.display_name || model?.model_key || 'Model';
}

/** Does this model read empty placeholder tables (so the two options matter for it)? */
export function needsPlaceholderOptions(model) {
  return (model?.plan?.placeholder_tables || []).length > 0;
}

/** One-line reason shown under a model that needs the options. */
export function placeholderHint(model) {
  const views = (model?.plan?.placeholder_views || []).length;
  const tables = (model?.plan?.placeholder_tables || []).length;
  if (!tables) return '';
  const v = views ? `${views} view${views === 1 ? '' : 's'}` : 'Some views';
  return `${v} read${views === 1 ? 's' : ''} empty placeholder tables (${tables} table${tables === 1 ? '' : 's'} with no real source)`;
}

export const NO_OPTIONS = Object.freeze({ create_stubs: false, publish_incomplete: false });

/** Copy one model's choices to every other model that needs the options. */
export function applyOptionsToAll(options, models, fromKey, keyOf) {
  const chosen = { ...NO_OPTIONS, ...(options?.[fromKey] || {}) };
  const next = { ...(options || {}) };
  for (const m of models || []) {
    if (needsPlaceholderOptions(m)) next[keyOf(m)] = { ...chosen };
  }
  return next;
}

/** The preview request's models: each with ITS OWN options (off unless ticked). */
export function previewModels(models, selected, options, keyOf) {
  return (models || [])
    .filter((m) => selected.has(keyOf(m)))
    .map((m) => ({
      model_subdir: keyOf(m),
      cache_project_id: m.plan?.cache_project_id || null,
      ...NO_OPTIONS,
      ...(needsPlaceholderOptions(m) ? (options?.[keyOf(m)] || {}) : {}),
    }));
}
