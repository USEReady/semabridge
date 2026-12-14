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

// --- Update all Genie spaces ----------------------------------------------------------------

/** Views of a space left out only because they read placeholders (the option can add them). */
export function incompleteViewCount(space) {
  return (space?.left_out || []).filter((x) => x?.code === 'incomplete').length;
}

/**
 * A model's row in "Update all Genie spaces": can it be ticked, is it ticked by default,
 * and what the row says. A space edited by hand in Genie, one that can't be read, an
 * up-to-date one and one with nothing deployed and verified are shown but never ticked.
 */
export function genieRowState(space) {
  const state = space?.status?.state || '';
  const views = (space?.included || []).length;
  const incomplete = incompleteViewCount(space);
  if (state === 'edited_in_genie') {
    return { selectable: false, defaultOn: false, tone: 'warn', label: 'edited by hand in Genie', reason: 'review it and update it on its own' };
  }
  if (state === 'unreachable') {
    return { selectable: false, defaultOn: false, tone: 'err', label: 'cannot be read', reason: space?.status?.message || '' };
  }
  if (!views && !incomplete) {
    return { selectable: false, defaultOn: false, tone: 'n', label: 'nothing deployed and verified', reason: 'deploy this model first' };
  }
  if (state === 'up_to_date') return { selectable: false, defaultOn: false, tone: 'ok', label: 'up to date', reason: '' };
  // built with "Include incomplete views" and still matching: up to date, not out of date
  if (space?.incomplete_status?.state === 'up_to_date') {
    return { selectable: false, defaultOn: false, tone: 'ok', label: 'up to date', reason: 'includes incomplete views' };
  }
  const label = state === 'not_created' ? 'not created yet' : 'needs update';
  // only placeholder views: it can be updated once "include incomplete views" is ticked
  return { selectable: true, defaultOn: views > 0, tone: 'n', label, reason: views ? '' : 'only incomplete views: tick "Include incomplete views"' };
}

/** The preview request: each ticked model with ITS OWN "include incomplete" (off unless ticked). */
export function geniePreviewModels(spaces, selected, options) {
  return (spaces || [])
    .filter((s) => selected.has(s.model_key || '') && genieRowState(s).selectable)
    .map((s) => ({ model_key: s.model_key || '', include_incomplete: Boolean(options?.[s.model_key || '']) }));
}

/** The update request: exactly what each eligible model was previewed with (checksum and option). */
export function genieConfirmItems(preview) {
  return (preview?.models || [])
    .filter((m) => m.eligible && m.checksum)
    .map((m) => ({ model_key: m.model_key || '', expected_checksum: m.checksum, include_incomplete: Boolean(m.include_incomplete) }));
}

/** Copy one model's "include incomplete" choice to every other model that has such views. */
export function applyIncompleteToAll(options, spaces, fromKey) {
  const value = Boolean(options?.[fromKey]);
  const next = { ...(options || {}) };
  for (const s of spaces || []) if (incompleteViewCount(s)) next[s.model_key || ''] = value;
  return next;
}

// --- batch preview rows: one-line result ------------------------------------------------------

/** A model's result in the deploy batch preview: label, tone, one-line why, and whether
 *  it is a problem (then its details open by themselves). */
export function deployRowResult(m, deployable) {
  if (!m) return null;
  const v = m.views || {};
  if (deployable) {
    const parts = [v.create && `${v.create} to create`, v.update && `${v.update} to update`, v.unchanged && `${v.unchanged} unchanged`].filter(Boolean);
    return { label: 'will deploy', tone: 'ok', why: parts.join(' · '), problem: false };
  }
  if (m.status === 'no_op') return { label: 'nothing to change', tone: 'n', why: `${v.unchanged || 0} views unchanged`, problem: false };
  const why = (m.blockers || [])[0] || (m.consequences || []).find((c) => /left out|don't exist/.test(c)) || 'see the details';
  return { label: 'blocked: left out', tone: 'err', why, problem: true };
}

/** A space's result in the Genie batch preview, the same way. */
export function genieRowResult(m) {
  if (!m) return null;
  if (!m.eligible) return { label: 'left out', tone: 'err', why: m.reason || 'see the details', problem: true };
  const views = (m.included || []).length;
  return {
    label: m.status?.state === 'not_created' ? 'will create' : 'will update', tone: 'ok',
    why: m.change_reason || `${views} view${views === 1 ? '' : 's'}`, problem: false,
  };
}

/** The "what changed" note on a Deploy all models row, from the same view-by-view
 *  comparison as Check and plan (``target`` from the check/changes call). Without that
 *  comparison it falls back to plan numbers, and says so -- a new plan number alone
 *  does not mean the views changed. ``changed`` decides the default tick. */
export function deployChangeLabel(m, target) {
  if (!m?.plan) return { text: 'no plan yet', changed: false };
  if (m.plan.plan_status === 'stale') return { text: 'plan out of date: re-plan first', changed: false };
  const views = `${m.plan.views} view${m.plan.views === 1 ? '' : 's'}`;
  const status = target?.status;
  if (status === 'matches') return { text: `${views} · up to date`, changed: false };
  if (status === 'never_deployed' || (!status && !m.deployed?.revision)) return { text: `${views} · not deployed yet`, changed: true };
  if (status === 'differs') {
    const c = target.counts || {};
    const parts = [c.changed && `${c.changed} changed`, c.new && `${c.new} new`, c.not_verified && `${c.not_verified} not verified`,
      (target.removed || []).length && `${target.removed.length} no longer planned`].filter(Boolean);
    return { text: `${views} · ${parts.join(' · ') || 'differs from what is deployed'}`, changed: true };
  }
  if (m.deployed?.revision === m.plan.plan_revision) return { text: `${views} · up to date`, changed: false };
  return { text: `${views} · new plan (views not compared yet)`, changed: true };
}
