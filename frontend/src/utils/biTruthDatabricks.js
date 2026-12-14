/**
 * Pure helpers for the Databricks view of the BI-Truth page (no React).
 * Two scores per question: semantic parity (the metric view vs Power BI) and
 * Genie parity (Genie's answer vs Power BI). "SQL produced" is shown apart and
 * never counted as correctness.
 */

export const OUTCOME_LABEL = {
  pass: 'Pass',
  fail: 'Fail',
  error: 'Error',
  inconclusive: 'Inconclusive',
  not_permitted: 'Not permitted',
  no_space: 'No Genie space',
  not_in_space: 'Not in Genie space',
  not_run: 'Not run',
  no_baseline: 'No baseline',
};

export const OUTCOME_TONE = {
  pass: 'ok',
  fail: 'err',
  error: 'err',
  inconclusive: 'warn',
  not_permitted: 'n',
  no_space: 'n',
  not_in_space: 'n',
  not_run: 'n',
  no_baseline: 'n',
};

/** Regression outcomes read as "same / changed" (the metric view vs the approved baseline). */
export const REGRESSION_LABEL = { pass: 'Same', fail: 'Changed', no_baseline: 'No baseline' };

export const REFERENCES = [
  { key: 'desktop', label: 'Power BI Desktop' },
  { key: 'manual', label: 'Entered Power BI values' },
  { key: 'baseline', label: 'Approved baseline' },
];

/** Where the expected answers came from, in words, for a run record. */
export function referenceText(run) {
  const ref = run?.reference || {};
  if (ref.kind === 'baseline') return 'approved baselines (regression, not Power BI parity)';
  if (ref.kind === 'manual') return 'Power BI values entered by users';
  return ref.detail || ref.engine || 'Power BI';
}

/** Run states other than finished, for the page. */
export const RUN_STATUS_LABEL = { running: 'running', interrupted: 'interrupted (the server stopped)', failed: 'failed' };

/**
 * Entered values from text. A total: one number. A breakdown: one group per line,
 * "group = value" or "group<TAB>value" (pasted from Excel); "blank" for a blank value.
 * Returns rows for the API; throws Error with a readable reason.
 */
export function parseManualText(text, sliced) {
  const lines = String(text || '').split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  if (!lines.length) throw new Error('Enter at least one value.');
  if (!sliced) {
    if (lines.length !== 1) throw new Error('A total has exactly one value.');
    return [{ value: lines[0] }];
  }
  return lines.map((line, i) => {
    const tab = line.lastIndexOf('\t');
    const eq = line.lastIndexOf('=');
    const at = tab >= 0 ? tab : eq;
    if (at <= 0) throw new Error(`Line ${i + 1}: write "group = value".`);
    return { dim: line.slice(0, at).trim(), value: line.slice(at + 1).trim() };
  });
}

/** Stored entered values back to editable text. */
export function manualText(rows, sliced) {
  return (rows || []).map((r) => {
    const v = r.value == null ? 'blank' : String(r.value);
    return sliced ? `${r.dim} = ${v}` : v;
  }).join('\n');
}

export function staleIds(cases) {
  return (cases || []).filter((c) => c.stale && c.status !== 'retired').map((c) => c.id);
}

/** A question's meaning from the add/edit form (Power BI terms). */
export function specFromForm(f) {
  const spec = { measure_label: f.measure, kind: f.kind, view_fqn: f.view || undefined, question: f.question || undefined };
  spec.dimension = f.kind === 'slice' && f.dim ? JSON.parse(f.dim) : null;
  spec.period = f.periodField && f.start && f.end ? { ...JSON.parse(f.periodField), start: f.start, end: f.end } : null;
  return spec;
}

/** "18 / 20 pass" for one score's tally ({pass, fail, ...}). */
export function scoreText(tally) {
  const t = tally || {};
  const compared = ['pass', 'fail', 'error', 'inconclusive'].reduce((n, k) => n + (t[k] || 0), 0);
  return compared ? `${t.pass || 0} / ${compared} pass` : 'not compared';
}

/** The non-pass parts of a tally, e.g. "1 fail · 2 inconclusive". */
export function scoreBreakdown(tally) {
  const t = tally || {};
  return Object.keys(OUTCOME_LABEL)
    .filter((k) => k !== 'pass' && t[k])
    .map((k) => `${t[k]} ${OUTCOME_LABEL[k].toLowerCase()}`)
    .join(' · ');
}

/** True when a run tested a different deployed revision than the current one. */
export function isOlderDeploy(run, currentRevision) {
  const rev = run?.context?.plan_revision;
  return currentRevision != null && rev != null && String(rev) !== String(currentRevision);
}

export function draftIds(cases) {
  return (cases || []).filter((c) => c.status === 'draft').map((c) => c.id);
}

export function casesByStatus(cases, status) {
  return (cases || []).filter((c) => (c.status || 'draft') === status);
}

/** Models that have something deployed and verified (BI-Truth tests deployments). */
export function testableModels(planModels) {
  return (planModels || []).filter((m) => m && m.deployed && m.deployed.revision);
}

export const KIND_LABEL = { total: 'Total', slice: 'Breakdown', filter_slice: 'Filter check' };

/** "port 62291 · 21 / 21 measures" — whether an open Desktop file is this model. */
export function portLabel(port, matches) {
  const m = (matches || []).find((x) => x.port === Number(port));
  if (!m) return `port ${port}`;
  if (m.error) return `port ${port} · not readable`;
  return `port ${port} · ${m.found} / ${m.of} measures${m.of && m.found === m.of ? ' ✓' : ''}`;
}
