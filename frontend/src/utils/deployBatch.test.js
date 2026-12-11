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
