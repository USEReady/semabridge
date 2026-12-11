/**
 * Deploy preview / run helpers (src/utils/databricksDeploy.js).
 *
 * Run: node --test src/utils/databricksDeploy.test.js   (from frontend/)
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { attention, blockingReasons, canConfirm, countsLine, previewCounts, runFinished } from './databricksDeploy.js';

const preview = {
  model_blockers: [],
  views: [
    { name: 'a', action: 'create', readiness: 'verified_structure', reasons: [] },
    { name: 'b', action: 'update', readiness: 'incomplete_unverified', reasons: [] },
    { name: 'c', action: 'unchanged', readiness: 'verified_structure', reasons: [] },
    { name: 'd', action: 'blocked', readiness: 'verified_structure',
      reasons: [{ code: 'manual_drift', message: 'changed outside SemaBridge' }] },
  ],
  stub_tables: [{ name: 'Store', action: 'create', reasons: [] }],
  sources: [{ name: 'Sales', action: 'blocked', reasons: [{ code: 'source_replaced', message: 'recreated' }] }],
};

test('preview counts', () => {
  assert.deepEqual(previewCounts(preview), { create: 1, update: 1, unchanged: 1, blocked: 1, stubs: 1, incomplete: 1 });
});

test('blocking reasons by scope', () => {
  const r = blockingReasons({ ...preview, model_blockers: [{ code: 'proof_not_valid', message: 'run probes' }] });
  assert.deepEqual(r.model.map((x) => x.code), ['proof_not_valid']);
  assert.deepEqual(r.items.map((x) => `${x.scope}:${x.code}`), ['d:manual_drift', 'Sales:source_replaced']);
});

test('confirm needs an intent and, when asked, the access acknowledgement', () => {
  assert.equal(canConfirm({ intent: null }, true), false);
  assert.equal(canConfirm({ intent: { requires_access_acknowledgement: true } }, false), false);
  assert.equal(canConfirm({ intent: { requires_access_acknowledgement: true } }, true), true);
  assert.equal(canConfirm({ intent: { requires_access_acknowledgement: false } }, false), true);
});

test('run state and attention', () => {
  assert.equal(runFinished({ status: 'running' }), false);
  assert.equal(runFinished({ status: 'partial' }), true);
  const a = attention({ status: 'uncertain', summary: { results: [
    { outcome: 'created' }, { outcome: 'applied_unverified' }, { outcome: 'failed' }] } });
  assert.equal(a.unverified.length, 1);
  assert.equal(a.failed.length, 1);
  assert.equal(a.needsReconcile, true);
});

test('run counts line names only what happened', () => {
  assert.equal(countsLine(null), '');
  assert.equal(countsLine({ verified: 2, unverified: 0, failed: 1, uncertain: 0, skipped: 0 }), '2 verified · 1 failed');
  assert.equal(countsLine({ verified: 0, unverified: 1, failed: 0, uncertain: 1, skipped: 1 }),
    '1 not verified · 1 unknown outcome · 1 skipped');
});

test('only filled SemaBridge placeholders can be confirmed as sources', async () => {
  const { confirmableTables, confirmSourceText } = await import('./databricksDeploy.js');
  const preview = { stub_tables: [
    { name: 'Accounts', fqn: 'c.s.accounts', action: 'blocked', reasons: [{ code: 'stub_has_data', message: 'has data' }] },
    { name: 'Owners', fqn: 'c.s.owners', action: 'exists_owned', reasons: [] },
    { name: 'Cases', fqn: 'c.s.cases', action: 'blocked', reasons: [{ code: 'stub_schema_changed', message: 'x' }] },
  ] };
  assert.deepEqual(confirmableTables(preview), [{ dataset: 'Accounts', fqn: 'c.s.accounts', message: 'has data' }]);
  assert.deepEqual(confirmableTables(null), []);
  const text = confirmSourceText({ dataset: 'Accounts', fqn: 'c.s.accounts' }, 'AI_SAMPLE_2');
  assert.match(text, /cannot verify/);
  assert.match(text, /Accounts/);
  assert.match(text, /undo/);
});

test('placeholders with data are summarised once, not repeated per view', async () => {
  const { viewReasonLines, otherBlockedItems, tablesWithData } = await import('./databricksDeploy.js');
  const long = 'c.s.accounts was created empty by SemaBridge but now contains data: review the binding';
  const preview = { stub_tables: [
    { name: 'Accounts', fqn: 'c.s.accounts', action: 'blocked', reasons: [{ code: 'stub_has_data', message: long }] },
    { name: 'Owners', fqn: 'c.s.owners', action: 'blocked', reasons: [{ code: 'stub_has_data', message: 'o' }] },
  ] };
  assert.deepEqual([...tablesWithData(preview)], ['Accounts', 'Owners']);
  const view = { reasons: [
    { code: 'incomplete_not_selected', message: 'this view reads empty placeholder tables' },
    { code: 'stub_table_blocked', message: `needs table Accounts: ${long}` },
    { code: 'stub_table_blocked', message: 'needs table Owners: o' },
    { code: 'stub_table_blocked', message: 'needs table Cases: c.s.cases lost its stub marker' },
  ] };
  assert.deepEqual(viewReasonLines(view, preview), [
    'reads placeholder tables that now contain data: Accounts, Owners',
    'this view reads empty placeholder tables',
    'needs table Cases: c.s.cases lost its stub marker',
  ]);
  const items = [{ scope: 'Accounts', code: 'stub_has_data' }, { scope: 'Cases', code: 'stub_marker_missing' }];
  assert.deepEqual(otherBlockedItems(preview, items), [{ scope: 'Cases', code: 'stub_marker_missing' }]);
});
