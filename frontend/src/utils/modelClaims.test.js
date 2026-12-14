import test from 'node:test';
import assert from 'node:assert/strict';
import { claimForModel, claimLine, destinationWarning } from './modelClaims.js';

const claims = [
  { model: 'Store_Sales', model_key: 'STORE_SALES', state: 'held', catalog: 'semabridge_dev', schema: 'semantic_schema' },
  { model: 'AI Sample', model_key: 'AI', state: 'conflict', catalog: 'semabridge_dev', schema: 'semantic_schema' },
];

test('claimForModel matches the plan key, case-insensitive; single-model key ""', () => {
  assert.equal(claimForModel(claims, 'store_sales').model, 'Store_Sales');
  assert.equal(claimForModel(claims, 'missing'), null);
  assert.equal(claimForModel([{ model: 'HR', model_key: '', state: 'held' }], '').model, 'HR');
  assert.equal(claimForModel(null, ''), null);
});

test('claimLine explains held and conflict claims', () => {
  assert.equal(claimLine(claims[0]), 'Held by this project in semabridge_dev.semantic_schema: it can only be deployed there.');
  assert.match(claimLine(claims[1]), /more than one project or schema/);
  assert.equal(claimLine(null), '');
});

test('destinationWarning only when a held model would move schema', () => {
  assert.equal(destinationWarning(claims, 'semabridge_dev', 'semantic_schema'), '');
  assert.equal(destinationWarning(claims, 'SEMABRIDGE_DEV', 'Semantic_Schema'), '');       // case-insensitive
  assert.match(destinationWarning(claims, 'semabridge_dev', 'other'), /^Store_Sales is already on Databricks in semabridge_dev\.semantic_schema/);
  assert.equal(destinationWarning(claims, 'semabridge_dev', ''), '');                       // nothing typed yet
  assert.equal(destinationWarning([], 'x', 'y'), '');
  assert.equal(destinationWarning([claims[1]], 'x', 'y'), '');                              // conflicts are not "held here"
});
