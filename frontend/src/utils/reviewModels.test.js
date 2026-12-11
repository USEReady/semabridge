import test from 'node:test';
import assert from 'node:assert/strict';

import { ALL_MODELS, filterReviewByModel, reviewModelOptions, reviewedDomainIds, unlinkedClaims } from './reviewModels.js';

const analysis = {
  summary: { measures_found: 3, conflicts: 2 },
  models: [
    { id: 'store_sales', name: 'Store_Sales', summary: { measures_found: 2, conflicts: 1 }, unassigned: ['A', 'B'] },
    { id: 'ai_sample', name: 'AI Sample', summary: { measures_found: 1, conflicts: 1 }, unassigned: ['C'] },
  ],
  duplicates: [{ id: 'dup_1', model_id: 'store_sales' }],
  conflicts: [{ id: 'conf_1', model_id: 'store_sales' }, { id: 'conf_2', model_id: 'ai_sample' }],
  glossary_gaps: [{ name: 'A', model_id: 'store_sales' }, { name: 'C', model_id: 'ai_sample' }],
  unassigned: ['A', 'B', 'C'],
};

test('selector only for an analysis with two or more models', () => {
  assert.deepEqual(reviewModelOptions(analysis).map(o => o.id), [ALL_MODELS, 'store_sales', 'ai_sample']);
  assert.deepEqual(reviewModelOptions({ ...analysis, models: [analysis.models[0]] }), []);
  assert.deepEqual(reviewModelOptions({ summary: {} }), []);           // Snowflake: no models, no selector
  assert.deepEqual(reviewModelOptions(null), []);
});

test('one model shows only its own findings and counts', () => {
  const v = filterReviewByModel(analysis, 'ai_sample');
  assert.deepEqual(v.conflicts.map(c => c.id), ['conf_2']);
  assert.deepEqual(v.duplicates, []);
  assert.deepEqual(v.glossary_gaps.map(g => g.name), ['C']);
  assert.deepEqual(v.unassigned, ['C']);
  assert.equal(v.summary.measures_found, 1);
});

test('all models, an unknown model or an analysis without models is shown unchanged', () => {
  for (const [a, id] of [[analysis, ALL_MODELS], [analysis, 'gone'], [{ conflicts: [{ id: 'x' }], summary: { n: 1 } }, 'store_sales']]) {
    const v = filterReviewByModel(a, id);
    assert.equal(v.conflicts, a.conflicts);
    assert.equal(v.summary, a.summary);
  }
});

test('reviewedDomainIds: every saved dictionary, unique, in order', () => {
  assert.deepEqual(reviewedDomainIds({ id: 'p__a', domains: [{ id: 'p__a' }, { id: 'p__b' }] }), ['p__a', 'p__b']);
  assert.deepEqual(reviewedDomainIds({ id: 'single' }), ['single']);
  assert.deepEqual(reviewedDomainIds(null), []);
  assert.deepEqual(reviewedDomainIds({ domains: [{}, { id: '' }] }), []);
});

test('unlinkedClaims: everything not linked to a model is reported', () => {
  const res = [
    { id: 'a', status: 'attached_to_model' }, { id: 'b', status: 'already_linked' },
    { id: 'c', status: 'needs_model' }, { id: 'd', status: 'not_yours' },
  ];
  assert.deepEqual(unlinkedClaims(res).map((r) => r.id), ['c', 'd']);
  assert.deepEqual(unlinkedClaims(undefined), []);
});
