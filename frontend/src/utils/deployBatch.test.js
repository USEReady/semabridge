import test from 'node:test';
import assert from 'node:assert/strict';

import {
  batchConfirmItems, batchIsOpen, batchNeedsAcknowledgement, batchReaders, batchSelectable, defaultBatchSelection,
} from './deployBatch.js';

const MODELS = [
  { model_key: 'A', plan: { model_subdir: 'A', plan_status: 'valid', plan_revision: 2 }, deployed: { revision: 1 } },
  { model_key: 'B', plan: { model_subdir: 'B', plan_status: 'valid', plan_revision: 5 }, deployed: { revision: 5 } },
  { model_key: 'C', plan: { model_subdir: 'C', plan_status: 'stale', plan_revision: 9 } },
  { model_key: 'D', plan: { model_subdir: 'D', plan_status: 'valid', plan_revision: 3 } },
  { model_key: 'E' },
];

test('default selection: current plans that are new or changed', () => {
  assert.deepEqual(defaultBatchSelection(MODELS), ['A', 'D']);
  assert.equal(batchSelectable(MODELS[2]), false);
  assert.equal(batchSelectable(MODELS[4]), false);
});

test('confirm items: only the deployable models, with their own intents', () => {
  const preview = {
    deployable: ['A'],
    models: [
      { model_key: 'A', intent: { intent_id: 'iA', requires_access_acknowledgement: true },
        destination_access: [{ principal: 'nimish', via: 'schema owner' }, { principal: 'boniface', via: 'catalog owner' }] },
      { model_key: 'B', intent: { intent_id: 'iB' }, destination_access: [{ principal: 'eve', via: 'x' }] },
    ],
  };
  assert.deepEqual(batchConfirmItems(preview), [{ model_subdir: 'A', intent_id: 'iA', cache_project_id: null }]);
  assert.deepEqual(batchReaders(preview).map((r) => r.principal), ['nimish', 'boniface']);   // B excluded
  assert.equal(batchNeedsAcknowledgement(preview), true);
  assert.equal(batchIsOpen({ status: 'running' }), true);
  assert.equal(batchIsOpen({ status: 'stopped' }), false);
});

test('Genie update offered only for models whose deploy left verified views', async () => {
  const { batchDeployedModels } = await import('./deployBatch.js');
  const batch = { items: [{ model_key: 'A', status: 'verified' }, { model_key: 'B', status: 'failed' },
    { model_key: 'C', status: 'partial' }, { model_key: 'D', status: 'uncertain' }, { model_key: 'E', status: 'skipped' }] };
  assert.deepEqual(batchDeployedModels(batch), ['A', 'C']);
});

test('per-model options: only placeholder models, off unless ticked, apply to all', async () => {
  const { needsPlaceholderOptions, placeholderHint, applyOptionsToAll, previewModels, modelName } = await import('./deployBatch.js');
  const keyOf = (m) => m.plan?.model_subdir || m.model_key || '';
  const models = [
    { model_key: 'AI', source_name: 'Artificial Intelligence Sample 2', plan: { model_subdir: 'AI', placeholder_tables: [] } },
    { model_key: 'SS', plan: { model_subdir: 'SS', cache_project_id: 'c1', placeholder_tables: ['Sales', 'Store'], placeholder_views: ['a', 'b', 'c'] } },
    { model_key: 'HR', plan: { model_subdir: 'HR', placeholder_tables: ['BU'], placeholder_views: ['x'] } },
  ];
  assert.equal(modelName(models[0]), 'Artificial Intelligence Sample 2');
  assert.equal(modelName(models[1]), 'SS');
  assert.equal(needsPlaceholderOptions(models[0]), false);
  assert.equal(needsPlaceholderOptions(models[1]), true);
  assert.equal(placeholderHint(models[1]), '3 views read empty placeholder tables (2 tables with no real source)');
  assert.equal(placeholderHint(models[2]), '1 view reads empty placeholder tables (1 table with no real source)');
  assert.equal(placeholderHint(models[0]), '');

  let opts = { SS: { create_stubs: true, publish_incomplete: true } };
  opts = applyOptionsToAll(opts, models, 'SS', keyOf);
  assert.deepEqual(Object.keys(opts).sort(), ['HR', 'SS']);          // AI needs no options: untouched
  assert.deepEqual(opts.HR, { create_stubs: true, publish_incomplete: true });

  const req = previewModels(models, new Set(['AI', 'SS']), { AI: { create_stubs: true }, SS: { publish_incomplete: true } }, keyOf);
  assert.deepEqual(req, [
    { model_subdir: 'AI', cache_project_id: null, create_stubs: false, publish_incomplete: false },   // ignored: no placeholders
    { model_subdir: 'SS', cache_project_id: 'c1', create_stubs: false, publish_incomplete: true },
  ]);
});

test('Update all Genie spaces: row rules, per-model option, exact confirm items', async () => {
  const { genieRowState, geniePreviewModels, genieConfirmItems, applyIncompleteToAll, incompleteViewCount } = await import('./deployBatch.js');
  const spaces = [
    { model_key: 'A', status: { state: 'needs_update' }, included: ['v1', 'v2'], left_out: [] },
    { model_key: 'B', status: { state: 'not_created' }, included: [], left_out: [{ code: 'incomplete' }, { code: 'incomplete' }] },
    { model_key: 'C', status: { state: 'up_to_date' }, included: ['v'], left_out: [] },
    { model_key: 'D', status: { state: 'edited_in_genie' }, included: ['v'], left_out: [] },
    { model_key: 'E', status: { state: 'unreachable', message: 'no connection' }, included: ['v'], left_out: [] },
    { model_key: 'F', status: { state: 'needs_update' }, included: [], left_out: [{ code: 'space_limit' }] },
  ];
  const st = Object.fromEntries(spaces.map((s) => [s.model_key, genieRowState(s)]));
  assert.deepEqual([st.A.selectable, st.A.defaultOn], [true, true]);
  assert.deepEqual([st.B.selectable, st.B.defaultOn, st.B.label], [true, false, 'not created yet']);   // only incomplete views
  assert.equal(st.C.selectable, false);
  assert.equal(st.D.selectable, false);            // hand edits are never overwritten in a batch
  assert.equal(st.E.reason, 'no connection');
  assert.equal(st.F.selectable, false);            // nothing verified to put in it
  assert.equal(incompleteViewCount(spaces[1]), 2);
  // built with incomplete views and still matching: up to date, not ticked
  const G = genieRowState({ status: { state: 'needs_update' }, incomplete_status: { state: 'up_to_date' }, included: [], left_out: [{ code: 'incomplete' }] });
  assert.deepEqual([G.selectable, G.defaultOn, G.label, G.reason], [false, false, 'up to date', 'includes incomplete views']);
  const H = genieRowState({ status: { state: 'needs_update' }, incomplete_status: { state: 'needs_update' }, included: [], left_out: [{ code: 'incomplete' }] });
  assert.equal(H.label, 'needs update');

  const req = geniePreviewModels(spaces, new Set(['A', 'B', 'D']), { B: true, A: false });
  assert.deepEqual(req, [{ model_key: 'A', include_incomplete: false }, { model_key: 'B', include_incomplete: true }]);   // D refused
  assert.deepEqual(applyIncompleteToAll({ B: true }, spaces, 'B'), { B: true });

  const items = genieConfirmItems({ models: [
    { model_key: 'A', eligible: true, checksum: 'cA', include_incomplete: false },
    { model_key: 'B', eligible: true, checksum: 'cB', include_incomplete: true },
    { model_key: 'C', eligible: false, checksum: 'cC' }] });
  assert.deepEqual(items, [
    { model_key: 'A', expected_checksum: 'cA', include_incomplete: false },
    { model_key: 'B', expected_checksum: 'cB', include_incomplete: true }]);
});

test('batch preview rows: one-line result; problems are flagged so their details open', async () => {
  const { deployRowResult, genieRowResult } = await import('./deployBatch.js');
  assert.deepEqual(deployRowResult({ views: { create: 1, update: 2, unchanged: 3 } }, true),
    { label: 'will deploy', tone: 'ok', why: '1 to create · 2 to update · 3 unchanged', problem: false });
  assert.deepEqual(deployRowResult({ status: 'no_op', views: { unchanged: 6 } }, false),
    { label: 'nothing to change', tone: 'n', why: '6 views unchanged', problem: false });
  const blocked = deployRowResult({ status: 'blocked', views: {}, blockers: [], consequences: ['3 view(s) left out: publishing incomplete views not chosen'] }, false);
  assert.equal(blocked.problem, true);
  assert.match(blocked.why, /left out/);
  assert.deepEqual(genieRowResult({ eligible: true, status: { state: 'needs_update' }, included: ['a'], change_reason: 'the Genie dictionary is now on: it changes the sample questions' }),
    { label: 'will update', tone: 'ok', why: 'the Genie dictionary is now on: it changes the sample questions', problem: false });
  assert.equal(genieRowResult({ eligible: true, status: { state: 'not_created' }, included: ['a', 'b'] }).why, '2 views');
  assert.deepEqual(genieRowResult({ eligible: false, reason: 'edited by hand in Genie' }),
    { label: 'left out', tone: 'err', why: 'edited by hand in Genie', problem: true });
  assert.equal(deployRowResult(null), null);
});

test('deploy row label uses the view-by-view comparison, not plan numbers', async () => {
  const { deployChangeLabel } = await import('./deployBatch.js');
  const m = { plan: { views: 6, plan_revision: 'B' }, deployed: { revision: 'A' } };       // plan number moved
  assert.deepEqual(deployChangeLabel(m, { status: 'matches' }), { text: '6 views · up to date', changed: false });
  assert.deepEqual(deployChangeLabel(m, { status: 'differs', counts: { unchanged: 4, changed: 1, new: 1 }, removed: [] }),
    { text: '6 views · 1 changed · 1 new', changed: true });
  assert.deepEqual(deployChangeLabel(m, { status: 'differs', counts: {}, removed: [{ fqn: 'x' }] }),
    { text: '6 views · 1 no longer planned', changed: true });
  assert.deepEqual(deployChangeLabel({ plan: { views: 1 } }, { status: 'never_deployed' }), { text: '1 view · not deployed yet', changed: true });
  // no comparison available: falls back to plan numbers and says the views were not compared
  assert.deepEqual(deployChangeLabel(m, undefined), { text: '6 views · new plan (views not compared yet)', changed: true });
  assert.deepEqual(deployChangeLabel({ ...m, deployed: { revision: 'B' } }, undefined), { text: '6 views · up to date', changed: false });
  assert.deepEqual(deployChangeLabel({ plan: { views: 3 } }, undefined), { text: '3 views · not deployed yet', changed: true });
  assert.equal(deployChangeLabel({}, null).text, 'no plan yet');
  assert.equal(deployChangeLabel({ plan: { plan_status: 'stale' } }, null).text, 'plan out of date: re-plan first');
});
