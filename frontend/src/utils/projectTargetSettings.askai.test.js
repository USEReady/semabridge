/**
 * Ask AI (Genie) fields of the Databricks target settings.
 * Run: node --test src/utils/projectTargetSettings.askai.test.js   (from frontend/)
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { applyDatabricksTarget, databricksFields, parseSpaceIds } from './projectTargetSettings.js';

test('missing settings read as off / empty', () => {
  const f = databricksFields({ target: { type: 'databricks', catalog: 'c', schema: 's' } });
  assert.equal(f.target_ask_ai_enabled, false);
  assert.equal(f.target_ask_ai_users, '');
  assert.equal(f.target_genie_space_ids, '');
});

test('round trip: enabled, users and space ids', () => {
  const tree = { target: { type: 'databricks', catalog: 'c', schema: 's' } };
  const form = { ...databricksFields(tree), target_ask_ai_enabled: true, target_ask_ai_users: 'u1, u2',
    target_genie_space_ids: 'sales=abc, def' };
  const out = applyDatabricksTarget(tree, form).target;
  assert.equal(out.ask_ai_enabled, true);
  assert.deepEqual(out.ask_ai_users, ['u1', 'u2']);
  assert.deepEqual(out.genie_space_ids, { sales: 'abc', '': 'def' });
  const back = databricksFields({ target: out });
  assert.equal(back.target_ask_ai_enabled, true);
  assert.equal(back.target_genie_space_ids, 'sales=abc, def');
});

test('switching off removes the keys (missing = off)', () => {
  const tree = { target: { type: 'databricks', ask_ai_enabled: true, ask_ai_users: ['u1'], genie_space_ids: { '': 'x' } } };
  const out = applyDatabricksTarget(tree, { ...databricksFields(tree), target_ask_ai_enabled: false,
    target_ask_ai_users: '', target_genie_space_ids: '' }).target;
  assert.equal('ask_ai_enabled' in out, false);
  assert.equal('ask_ai_users' in out, false);
  assert.equal('genie_space_ids' in out, false);
});

test('a form without Ask AI fields leaves them as they are', () => {
  const tree = { target: { type: 'databricks', ask_ai_enabled: true, ask_ai_users: ['u1'] } };
  const out = applyDatabricksTarget(tree, { target_catalog: 'c', target_schema: 's' }).target;
  assert.equal(out.ask_ai_enabled, true);
  assert.deepEqual(out.ask_ai_users, ['u1']);
});

test('parseSpaceIds', () => {
  assert.deepEqual(parseSpaceIds(''), {});
  assert.deepEqual(parseSpaceIds('abc'), { '': 'abc' });
  assert.deepEqual(parseSpaceIds('a=1, b = 2, c='), { a: '1', b: '2' });
});
