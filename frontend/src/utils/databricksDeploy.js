/**
 * Reading a Databricks deploy preview and run on the screen (Phase 3.8b).
 * Pure helpers; the server decides everything -- these only summarise.
 */

export const ACTION_LABEL = {
  create: 'will be created',
  update: 'will be updated (ALTER, grants kept)',
  unchanged: 'unchanged',
  blocked: 'blocked',
  exists_owned: 'exists (ours, empty)',
  ok: 'ok',
  pending: 'pending',
};

export const OUTCOME_LABEL = {
  created: 'created ✓',
  updated: 'updated ✓',
  unchanged: 'unchanged ✓',
  verified: 'verified ✓',
  applied_unverified: 'applied — NOT verified',
  failed: 'failed',
  skipped: 'skipped',
};

export const RUN_STATUS_LABEL = {
  running: 'Deploying…',
  succeeded: 'Deployed',
  partial: 'Partly deployed',
  failed: 'Failed',
  no_op: 'Nothing to change',
  uncertain: 'Stopped: outcome unknown — run Reconcile',
  superseded: 'Not run: something changed since the preview — preview again',
};

/** Counts of views by action, for the preview headline. */
export function previewCounts(preview) {
  const out = { create: 0, update: 0, unchanged: 0, blocked: 0 };
  for (const v of preview?.views || []) {
    if (v.action in out) out[v.action] += 1;
  }
  out.stubs = (preview?.stub_tables || []).filter((t) => t.action === 'create').length;
  out.incomplete = (preview?.views || []).filter(
    (v) => v.readiness === 'incomplete_unverified' && (v.action === 'create' || v.action === 'update'),
  ).length;
  return out;
}

/** Whether Confirm may be pressed (the server checks again). */
export function canConfirm(result, acknowledged) {
  const intent = result?.intent;
  if (!intent) return false;
  if (intent.requires_access_acknowledgement && !acknowledged) return false;
  return true;
}

/** Problems the user must fix before a deploy (model-wide), plus per-object blocks. */
export function blockingReasons(preview) {
  const model = (preview?.model_blockers || []).map((b) => ({ scope: 'deploy', code: b.code, message: b.message }));
  const items = [];
  for (const group of ['views', 'stub_tables', 'sources']) {
    for (const it of preview?.[group] || []) {
      if (it.action !== 'blocked') continue;
      for (const r of it.reasons || []) items.push({ scope: it.name, code: r.code, message: r.message });
    }
  }
  return { model, items };
}

export function runFinished(run) {
  return Boolean(run && run.status && run.status !== 'running');
}

/** Results needing attention after a run. */
/** "3 verified · 1 not verified · 1 failed · 1 unknown outcome" for a run summary's counts. */
export function countsLine(counts) {
  if (!counts) return '';
  return [
    [counts.verified, 'verified'], [counts.unverified, 'not verified'], [counts.failed, 'failed'],
    [counts.uncertain, 'unknown outcome'], [counts.skipped, 'skipped'],
  ].filter(([n]) => n > 0).map(([n, label]) => `${n} ${label}`).join(' · ');
}

export function attention(run) {
  const results = run?.summary?.results || [];
  return {
    unverified: results.filter((r) => r.outcome === 'applied_unverified'),
    failed: results.filter((r) => r.outcome === 'failed' || r.outcome === 'skipped'),
    needsReconcile: run?.status === 'uncertain',
  };
}

/**
 * Empty tables SemaBridge created that now hold data (blocked with stub_has_data):
 * the ones a user may confirm as the real source. [{dataset, fqn, message}]
 */
export function confirmableTables(preview) {
  return (preview?.stub_tables || [])
    .filter((t) => t.action === 'blocked' && (t.reasons || []).slice(-1)[0]?.code === 'stub_has_data')
    .map((t) => ({ dataset: t.name, fqn: t.fqn, message: (t.reasons || []).slice(-1)[0]?.message || '' }));
}

/** The text a user must confirm before a placeholder with data becomes a real source. */
export function confirmSourceText(table, modelLabel) {
  return `SemaBridge created ${table.fqn} empty. It now holds data that SemaBridge did not load and cannot verify.\n\n`
    + `Use it as the real source for "${table.dataset}"${modelLabel ? ` in model ${modelLabel}` : ''}?\n\n`
    + 'Its views will be labelled "source confirmed by user" (not verified). Every deploy re-checks the table; '
    + 'you can undo this at any time.';
}

/** Model tables whose SemaBridge placeholder now holds data (stub_has_data). */
export function tablesWithData(preview) {
  return new Set((preview?.stub_tables || [])
    .filter((t) => t.action === 'blocked' && (t.reasons || []).slice(-1)[0]?.code === 'stub_has_data')
    .map((t) => t.name));
}

/**
 * A view's reasons as short lines: the long "needs table X: ... now contains data ..." messages
 * (one per table) become one line naming the tables; every other reason is kept as it is.
 */
export function viewReasonLines(view, preview) {
  const withData = tablesWithData(preview);
  const grouped = [];
  const lines = [];
  for (const r of view?.reasons || []) {
    const hit = r.code === 'stub_table_blocked'
      && [...withData].find((ds) => String(r.message || '').startsWith(`needs table ${ds}:`));
    if (hit) grouped.push(hit); else lines.push(r.message);
  }
  if (grouped.length) {
    lines.unshift(`reads placeholder table${grouped.length === 1 ? '' : 's'} that now contain data: ${grouped.join(', ')}`);
  }
  return lines;
}

/** Blocked items to list at the end: placeholders with data are shown in their own box instead. */
export function otherBlockedItems(preview, items) {
  const withData = tablesWithData(preview);
  return (items || []).filter((b) => !(b.code === 'stub_has_data' && withData.has(b.scope)));
}
