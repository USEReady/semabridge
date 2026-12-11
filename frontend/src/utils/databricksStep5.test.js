/**
 * Step 5 redesign: findings in three groups, the merged Tables list, and
 * readable dry-run errors.
 *
 * Run: node --test src/utils/databricksStep5.test.js   (from frontend/)
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { classifyPlanFindings, mergedTableRows, MISSING_SOURCE } from './databricksPlan.js';
import { readableDryRunError } from './dryRunErrors.js';

const PLAN = {
  blockers: [
    { code: MISSING_SOURCE, scope: 'table', table: 'Accounts', views: ['accounts_metrics'], message: 'missing' },
    { code: MISSING_SOURCE, scope: 'table', table: 'Cases', views: ['cases_metrics'], message: 'missing' },
    { code: 'name_conflict', scope: 'view', view: 'cases_metrics', message: 'two fields named x' },
  ],
  views: [
    { name: 'cases_metrics', notes: ['label clash resolved'], fields: [], measures: [
      { name: 'csat', source_name: 'CSAT', semantic_status: 'approximate' },
      { name: 'cases', source_name: 'Cases', semantic_status: 'converted' },
    ] },
  ],
  notes: ['relationship skipped: inactive'],
  definitions: [{ view: 'cases_metrics', warnings: ['format omitted'] }],
  left_out: [],
  settings: {},
  tables: [
    { dataset: 'Accounts', catalog: 'w', schema: 's', name: 'accounts', status: 'proposed_not_created' },
    { dataset: 'Owners', catalog: 'w', schema: 's', name: 'owners', status: 'bound' },
  ],
};

const BINDING = {
  tables: [
    { dataset: 'Accounts', action: 'stub', stub_columns: [{ name: 'a' }, { name: 'b' }] },
    { dataset: 'Owners', action: 'bind', table: 'w.s.owners', matched_by: 'exact name', missing_columns: ['x'] },
    { dataset: 'Extra', action: 'skip' },
  ],
  warnings: ['table w.s.owners is also used by another project'],
};

test('three groups: blockers, decisions, information', () => {
  const f = classifyPlanFindings(PLAN, BINDING);
  assert.deepEqual(f.blockers.map((b) => b.code), ['name_conflict']);           // missing sources are not hard blockers
  assert.deepEqual(f.decisions.missingTables.map((t) => t.table), ['Accounts', 'Cases']);
  assert.deepEqual(f.decisions.approximate.map((c) => c.source_name), ['CSAT']);
  assert.equal(f.info.length, 4);                                                // plan note, view note, definition note, table warning
  assert.equal(f.needsAttention, 1 + 2 + 1);
});

test('no plan: nothing to report', () => {
  const f = classifyPlanFindings(null, null);
  assert.equal(f.blockers.length + f.decisions.missingTables.length + f.decisions.approximate.length + f.info.length, 0);
});

test('merged tables keep every table-binding detail', () => {
  const rows = mergedTableRows(PLAN, BINDING);
  assert.deepEqual(rows.map((r) => r.dataset), ['Accounts', 'Extra', 'Owners']);  // tables from either source, sorted
  const acc = rows.find((r) => r.dataset === 'Accounts');
  assert.equal(acc.location, 'w.s.accounts');
  assert.equal(acc.planStatus, 'proposed_not_created');
  assert.equal(acc.action, 'stub');
  assert.equal(acc.stubColumns, 2);
  const own = rows.find((r) => r.dataset === 'Owners');
  assert.equal(own.matchedBy, 'exact name');
  assert.deepEqual(own.missingColumns, ['x']);
  assert.equal(own.boundTo, 'w.s.owners');
  assert.equal(rows.find((r) => r.dataset === 'Extra').action, 'skip');
});

test('readable dry-run errors keep the raw text as detail', () => {
  const raw = 'Dry run failed: 422 - {"success":false,"error":"Databricks live schema unavailable (workspace.x): POST /api/2.0/sql/statements failed (HTTP 400): The request could not be processed by the warehouse."}';
  const r = readableDryRunError(raw);
  assert.match(r.message, /SQL warehouse refused the query/);
  assert.equal(r.detail, raw);
  const plain = readableDryRunError('Dry run failed: 500 - {"detail":"something odd"}');
  assert.equal(plain.message, 'something odd');
  assert.equal(readableDryRunError('just text').message, 'just text');
  assert.equal(readableDryRunError('just text').detail, null);
  assert.equal(readableDryRunError('').message, '');
});
