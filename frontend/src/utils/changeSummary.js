/**
 * F2 (display only): plain-language lines for "what changed since the last deploy".
 * Target changes (what a deploy would do) and source-model changes are kept apart.
 */

const KIND_LABEL = {
  metrics: 'Measures', dimensions: 'Fields', relationships: 'Relationships', tables: 'Tables', verified_queries: 'Verified queries',
};

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

/** One line for the whole target side: { tone: ok|warn|n, text }. */
export function targetHeadline(target) {
  if (!target) return { tone: 'n', text: '' };
  const views = target.views || [];
  if (target.status === 'no_definitions') return { tone: 'warn', text: target.message || 'No view definitions: run the check again.' };
  if (target.status === 'never_deployed') return { tone: 'n', text: `Nothing deployed yet: a deploy would create ${plural(views.length, 'view')}.` };
  if (target.status === 'matches') return { tone: 'ok', text: `✓ Latest plan matches what is deployed (${plural(views.length, 'view')}).` };
  const c = target.counts || {};
  const parts = [];
  if (c.unchanged) parts.push(`${plural(c.unchanged, 'view')} match`);
  if (c.changed) parts.push(`${c.changed} changed`);
  if (c.new) parts.push(`${c.new} new`);
  if (c.not_verified) parts.push(`${c.not_verified} not verified`);
  if ((target.removed || []).length) parts.push(`${target.removed.length} not in the plan any more`);
  return { tone: 'warn', text: parts.join(' · ') || 'The plan differs from what is deployed.' };
}

/** Per-view lines worth showing (everything except unchanged). */
export function targetLines(target) {
  const out = [];
  if (target?.destination_change) {
    out.push(`Views would go to a different schema: ${target.destination_change.from.join(', ')} → ${target.destination_change.to}`);
  }
  (target?.views || []).forEach((v) => {
    if (v.status === 'changed') {
      const bits = [];
      if ((v.removed_names || []).length) bits.push(`breaking: ${v.removed_names.map((n) => `− ${n}`).join(', ')}`);
      if ((v.added_names || []).length) bits.push(v.added_names.map((n) => `+ ${n}`).join(', '));
      const last = v.deployed_revision ? `last verified at an older revision` : '';
      out.push(`${v.view} changed${bits.length ? ` (${bits.join('; ')})` : ''}${last && !bits.length ? ` (${last})` : ''}`);
    } else if (v.status === 'new') {
      out.push(`${v.view}: new`);
    } else if (v.status === 'not_verified') {
      out.push(`${v.view}: last deploy not verified (deploy or re-verify)`);
    } else if (v.status === 'unreadable') {
      out.push(`${v.view}: definition unreadable (run the check again)`);
    }
  });
  (target?.removed || []).forEach((r) => {
    out.push(r.elsewhere ? `${r.fqn}: stays in the old schema (not part of this plan)` : `${r.fqn}: not in the plan any more (deploy leaves it as it is)`);
  });
  return out;
}

/** Source-model section: { text, lines } -- never presented as deploy changes. */
export function modelSection(model) {
  if (!model) return { text: '', lines: [] };
  if (model.status === 'never_deployed') return { text: '', lines: [] };
  if (model.status === 'unavailable') return { text: model.message || 'Source-model details are available from the next deploy.', lines: [] };
  if (model.status === 'unchanged') return { text: 'No changes in the Power BI model since the last deploy.', lines: [] };
  const lines = [];
  Object.entries(model.kinds || {}).forEach(([kind, b]) => {
    const label = KIND_LABEL[kind] || kind;
    const items = [
      ...(b.added || []).map((n) => `+ ${n}`),
      ...(b.removed || []).map((n) => `− ${n}`),
      ...(b.modified || []).map((n) => `~ ${n}`),
    ];
    if (items.length) lines.push(`${label}: ${items.join(', ')}`);
  });
  return { text: 'Changed in the Power BI model since the last deploy:', lines };
}
