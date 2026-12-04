/**
 * Databricks BI-Truth view helpers.
 * Run: node --test src/utils/biTruthDatabricks.test.js   (from frontend/)
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { casesByStatus, draftIds, isOlderDeploy, scoreBreakdown, scoreText, testableModels } from './biTruthDatabricks.js';

test('scores count only compared outcomes; not-run reasons are listed apart', () => {
  assert.equal(scoreText({ pass: 18, fail: 1, inconclusive: 1 }), '18 / 20 pass');
  assert.equal(scoreText({ not_permitted: 20 }), 'not compared');
  assert.equal(scoreText(undefined), 'not compared');
  assert.equal(scoreBreakdown({ pass: 3, fail: 1, error: 2, no_space: 4 }), '1 fail · 2 error · 4 no genie space');
});

test('a run from another deployed revision is flagged', () => {
  assert.equal(isOlderDeploy({ context: { plan_revision: 1 } }, 2), true);
  assert.equal(isOlderDeploy({ context: { plan_revision: 2 } }, '2'), false);
  assert.equal(isOlderDeploy({ context: {} }, 2), false);
  assert.equal(isOlderDeploy({ context: { plan_revision: 1 } }, null), false);
});

test('drafts, statuses and testable models', () => {
  const cases = [{ id: 'a', status: 'draft' }, { id: 'b', status: 'approved' }, { id: 'c' }];
  assert.deepEqual(draftIds(cases), ['a']);
  assert.deepEqual(casesByStatus(cases, 'draft').map((c) => c.id), ['a', 'c']);
  assert.deepEqual(testableModels([{ model_key: '', deployed: { revision: 5 } }, { model_key: 'x', deployed: null }])
    .map((m) => m.model_key), ['']);
});

test('entered values: a total is one number; a breakdown is "group = value" or tab-separated', async () => {
  const { parseManualText, manualText } = await import('./biTruthDatabricks.js');
  assert.deepEqual(parseManualText(' 1,234 ', false), [{ value: '1,234' }]);
  assert.throws(() => parseManualText('1\n2', false), /exactly one/);
  assert.throws(() => parseManualText('', true), /at least one/);
  assert.deepEqual(parseManualText('East = 100\nO\'Reilly, Inc\t200\nWest = blank', true),
    [{ dim: 'East', value: '100' }, { dim: "O'Reilly, Inc", value: '200' }, { dim: 'West', value: 'blank' }]);
  assert.throws(() => parseManualText('East 100', true), /Line 1/);
  assert.equal(manualText([{ dim: 'East', value: 100 }, { dim: 'West', value: null }], true), 'East = 100\nWest = blank');
  assert.equal(manualText([{ value: 5 }], false), '5');
});

test('ports, references, stale questions and the question form', async () => {
  const { portLabel, referenceText, staleIds, specFromForm } = await import('./biTruthDatabricks.js');
  const matches = [{ port: 1, found: 21, of: 21 }, { port: 2, found: 3, of: 21 }, { port: 3, error: 'x' }];
  assert.equal(portLabel(1, matches), 'port 1 · 21 / 21 measures ✓');
  assert.equal(portLabel(2, matches), 'port 2 · 3 / 21 measures');
  assert.equal(portLabel(3, matches), 'port 3 · not readable');
  assert.equal(referenceText({ reference: { kind: 'baseline' } }), 'approved baselines (regression, not Power BI parity)');
  assert.equal(referenceText({ reference: { kind: 'manual' } }), 'Power BI values entered by users');
  assert.deepEqual(staleIds([{ id: 'a', stale: 'gone' }, { id: 'b', stale: 'gone', status: 'retired' }, { id: 'c' }]), ['a']);
  const dim = JSON.stringify({ dataset: 'Accounts', column: 'Region' });
  const per = JSON.stringify({ dataset: 'Opps', column: 'Close Date' });
  assert.deepEqual(specFromForm({ measure: 'Revenue Won', kind: 'slice', dim, periodField: per, start: '2025-01-01', end: '2025-06-30', view: 'v', question: '' }),
    { measure_label: 'Revenue Won', kind: 'slice', view_fqn: 'v', question: undefined,
      dimension: { dataset: 'Accounts', column: 'Region' },
      period: { dataset: 'Opps', column: 'Close Date', start: '2025-01-01', end: '2025-06-30' } });
  assert.equal(specFromForm({ measure: 'M', kind: 'total', dim, periodField: per, start: '', end: '' }).period, null);
  assert.equal(specFromForm({ measure: 'M', kind: 'total', dim }).dimension, null);
});
