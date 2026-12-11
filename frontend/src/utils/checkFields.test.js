import test from 'node:test';
import assert from 'node:assert/strict';
import { buildFieldRows, classifyColumn, classifyLeftOut, filterRows, groupNotPlaced, statusCounts } from './checkFields.js';

test('missing column is a model issue and never claims Power BI is broken', () => {
  for (const detail of [
    'not applicable: the Power BI measure refers to column(s) missing from the source model, so it is broken in Power BI too: Indicators[Life]',
    'not applicable: the Power BI measure refers to column(s) SemaBridge did not find in the model: Indicators[Life]. They may be renamed or removed in Power BI, or read differently; check the measure',
  ]) {
    const r = classifyLeftOut({ reason: 'conversion_failed', detail });
    assert.equal(r.cls, 'model');
    assert.match(r.text, /Indicators\[Life\]/);
    assert.doesNotMatch(r.text, /broken in Power BI/);
  }
});

test('reasons are classified by who limits them', () => {
  assert.equal(classifyLeftOut({ reason: 'conversion_failed', detail: 'not applicable: needs window metric' }).cls, 'databricks');
  assert.equal(classifyLeftOut({ reason: 'filter_removal_unsupported', detail: '' }).cls, 'databricks');
  assert.equal(classifyLeftOut({ reason: 'unrecognised_pattern', detail: 'function SELECTEDVALUE' }).text,
    "Uses SELECTEDVALUE, which SemaBridge doesn't translate yet.");
  assert.equal(classifyLeftOut({ reason: 'count_attribution_ambiguous' }).cls, 'semabridge');
  assert.equal(classifyLeftOut({ reason: 'depends_on', detail: 'depends on [Forecast Adjustment Value]' }).text,
    'Built on a measure that was left out: Forecast Adjustment Value.');
  assert.equal(classifyLeftOut({ reason: 'user_excluded' }).cls, 'choice');
  const unknown = classifyLeftOut({ reason: 'brand_new_code', detail: 'some text' });
  assert.deepEqual([unknown.cls, unknown.text], ['other', 'some text']);
});

test('column reasons', () => {
  assert.equal(classifyColumn({ reason: 'many_side', text: 't' }).cls, 'databricks');
  assert.equal(classifyColumn({ reason: 'hidden', text: 't' }).cls, 'column');
  assert.equal(classifyColumn({ reason: 'not_in_source_table', text: 't' }).cls, 'model');
});

const PLAN = {
  views: [
    { name: 'accounts_metrics', fields: [{ dataset: 'Accounts', column: 'Account Name', name: 'account_name' }],
      measures: [{ source_name: 'Revenue', name: 'revenue', semantic_status: 'exact' }] },
    { name: 'cases_metrics', fields: [{ dataset: 'Accounts', column: 'Account Name', name: 'account_name_2' }],
      measures: [{ source_name: 'Margin', name: 'margin', semantic_status: 'approximate' }] },
  ],
  left_out: [{ measure: 'Rank X', reason: 'conversion_failed', detail: 'needs window metric' }],
  name_requests: [{ source_path: 'datasets.Accounts.columns.Account Name', views: [
    { view: 'accounts_metrics', final: 'account_name', status: 'kept' },
    { view: 'cases_metrics', final: 'account_name_2', status: 'changed', reason: 'name taken' }] }],
};

test('one row per field, one line per occurrence with its own name and status', () => {
  const rows = buildFieldRows({
    plan: PLAN,
    columnReasons: [{ dataset: 'Contacts', column: 'Email', reason: 'many_side', text: 'many side' }],
    renames: [{ source_path: 'metrics.Revenue', target_name: 'revenue', model: null }],
  });
  const acct = rows.find((r) => r.name === 'Account Name');
  assert.equal(acct.occurrences.length, 2);
  assert.deepEqual(acct.occurrences.map((o) => o.name), ['account_name', 'account_name_2']);
  assert.equal(acct.occurrences[1].note, 'renamed in this view: name taken');
  assert.equal(acct.occurrences[0].note, '');
  assert.equal(rows.find((r) => r.name === 'Margin').status, 'approximate');
  assert.equal(rows.find((r) => r.name === 'Rank X').status, 'left_out');
  assert.equal(rows.find((r) => r.name === 'Email').status, 'not_field');
  assert.equal(rows.find((r) => r.name === 'Revenue').saved.target_name, 'revenue');
});

test('filters, counts and grouping', () => {
  const rows = buildFieldRows({ plan: PLAN, columnReasons: [{ dataset: 'Contacts', column: 'Email', reason: 'many_side', text: 'm' }] });
  const c = statusCounts(rows);
  assert.deepEqual([c.all, c.in_view, c.approximate, c.left_out, c.columns, c.measures], [5, 3, 1, 2, 2, 3]);
  assert.deepEqual(filterRows(rows, 'approximate').map((r) => r.name), ['Margin']);
  assert.deepEqual(filterRows(rows, 'all', 'cases').map((r) => r.name).sort(), ['Account Name', 'Margin']);
  const groups = groupNotPlaced(rows);
  assert.deepEqual(groups.map((g) => g.cls), ['databricks']);
  assert.equal(groups[0].reasons.length, 2);         // window (measure) and many side (column)
});

test('a field only in the check result is not checked, not broken', () => {
  const rows = buildFieldRows({ plan: { views: [] }, result: { entity_mappings: [{ source_path: 'metrics.New', entity_kind: 'measure', source_name: 'New' }] } });
  assert.equal(rows[0].status, 'not_checked');
});

test('a measure left out by Strict mode is your choice', () => {
  const r = classifyLeftOut({ reason: 'filter_semantics_differ', detail: 'CALCULATE filters may give a different result under slicers (strict mode)' });
  assert.equal(r.cls, 'choice');
  assert.match(r.text, /Strict mode/);
  assert.equal(classifyLeftOut({ reason: 'constant_zero_row', detail: 'MAX(c) returns NULL … (strict mode)' }).cls, 'choice');
  assert.equal(classifyLeftOut({ reason: 'filter_semantics_differ', detail: 'other' }).cls, 'databricks');
});

test('custom expressions have their own status and filter', () => {
  const plan = { views: [{ name: 'v', fields: [], measures: [
    { source_name: 'Mine', name: 'mine', semantic_status: 'custom' },
    { source_name: 'Theirs', name: 'theirs', semantic_status: 'approximate' }] }],
  left_out: [{ measure: 'Held', reason: 'custom_dependency', detail: 'built on [Mine], which you rewrote' }] };
  const rows = buildFieldRows({ plan });
  assert.equal(rows.find((r) => r.name === 'Mine').status, 'custom');
  assert.deepEqual(filterRows(rows, 'custom').map((r) => r.name), ['Mine']);
  assert.equal(statusCounts(rows).custom, 1);
  assert.equal(rows.find((r) => r.name === 'Held').reason.cls, 'depends');
});
