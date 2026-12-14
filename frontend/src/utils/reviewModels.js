// Step 4 (Ontology Review) model selector -- Databricks reviews only.
// A Databricks analysis lists its models (`analysis.models`) and tags every finding
// with `model_id`; any other analysis has no `models`, so nothing here changes it.

export const ALL_MODELS = '';

/** The selector's choices: [] (no selector) unless the analysis has 2+ models. */
export function reviewModelOptions(analysis) {
  const models = Array.isArray(analysis?.models) ? analysis.models : [];
  if (models.length < 2) return [];
  return [
    { id: ALL_MODELS, name: 'All models' },
    ...models.map(m => ({ id: m.id, name: m.name || m.id })),
  ];
}

/** The analysis as shown for one model (or unchanged for "all" / unknown / no models). */
export function filterReviewByModel(analysis, modelId) {
  const full = {
    summary: analysis?.summary || null,
    duplicates: analysis?.duplicates || [],
    conflicts: analysis?.conflicts || [],
    glossary_gaps: analysis?.glossary_gaps || [],
    unassigned: analysis?.unassigned || [],
  };
  if (!modelId) return full;
  const model = (analysis?.models || []).find(m => m.id === modelId);
  if (!model) return full;
  const mine = list => list.filter(x => x?.model_id === modelId);
  return {
    summary: model.summary || full.summary,
    duplicates: mine(full.duplicates),
    conflicts: mine(full.conflicts),
    glossary_gaps: mine(full.glossary_gaps),
    unassigned: model.unassigned || [],
  };
}

/** Every dictionary id a step-4 save returned: a multi-model save lists them all in
 *  `domains`, a single-model save has only `id`. Unique, in order. */
export function reviewedDomainIds(saved) {
  const ids = [
    ...(Array.isArray(saved?.domains) ? saved.domains.map((d) => d?.id) : []),
    saved?.id,
  ].filter((id) => typeof id === 'string' && id);
  return [...new Set(ids)];
}

/** Claim results that did NOT end up linked to a model (needs a model, not yours, ...). */
export function unlinkedClaims(results) {
  const ok = new Set(['attached_to_model', 'already_linked']);
  return (Array.isArray(results) ? results : []).filter((r) => r && !ok.has(r.status));
}
