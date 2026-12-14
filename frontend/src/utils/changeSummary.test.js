import test from 'node:test';
import assert from 'node:assert/strict';
import { modelSection, targetHeadline, targetLines } from './changeSummary.js';

test('nothing changed', () => {
  const t = { status: 'matches', views: Array(6).fill({ status: 'unchanged' }), removed: [], counts: { unchanged: 6 } };
  assert.deepEqual(targetHeadline(t), { tone: 'ok', text: '✓ Latest plan matches what is deployed (6 views).' });
  assert.deepEqual(targetLines(t), []);
});

test('a measure added and one deleted', () => {
  const t = { status: 'differs', counts: { unchanged: 5, changed: 1 }, removed: [], views: [
    { view: 'opportunities_metrics', status: 'changed', removed_names: ['old_margin'], added_names: ['avg_deal_size'], deployed_revision: 3 }] };
  assert.equal(targetHeadline(t).text, '5 views match · 1 changed');
  assert.deepEqual(targetLines(t), ['opportunities_metrics changed (breaking: − old_margin; + avg_deal_size)']);
  const m = modelSection({ status: 'changed', kinds: { metrics: { added: ['Avg Deal Size'], removed: ['Old Margin'], modified: [] } } });
  assert.deepEqual(m.lines, ['Measures: + Avg Deal Size, − Old Margin']);
});

test('partial deploy, destination change, removed, never deployed, history fallback', () => {
  const t = { status: 'differs', counts: { unchanged: 5, changed: 1 }, views: [{ view: 'cases_metrics', status: 'changed', deployed_revision: 2 }],
    removed: [{ fqn: 'c.old.x_metrics', elsewhere: true }], destination_change: { from: ['c.old'], to: 'c.new' } };
  const lines = targetLines(t);
  assert.equal(lines[0], 'Views would go to a different schema: c.old → c.new');
  assert.equal(lines[1], 'cases_metrics changed (last verified at an older revision)');
  assert.match(lines[2], /stays in the old schema/);
  assert.match(targetHeadline({ status: 'never_deployed', views: [{}, {}] }).text, /create 2 views/);
  assert.equal(modelSection({ status: 'unavailable', message: 'Source-model details are available from the next deploy.' }).text,
    'Source-model details are available from the next deploy.');
});
