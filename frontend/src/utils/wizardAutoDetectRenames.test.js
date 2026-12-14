// Report-only check (no wizard change): does "Auto-Detect Again" then Save lose saved
// Databricks renames? The rows of a new check carry override_origin from the server
// whatever the mapping mode, so the save keeps them; with no check (no rows) the YAML
// has no mappings_overrides key and the server keeps the saved table (backend test).
import test from 'node:test';
import assert from 'node:assert/strict';
import { collectMappingOverrides } from './multiFileDryRunReadiness.js';

test('auto-detect then re-check then save keeps saved renames (single model)', () => {
  const rows = [
    { source_path: 'metrics.Revenue', target_field: 'revenue_usd', override_origin: 'user', saved_target_name: 'revenue_usd', status: 'auto' },
    { source_path: 'metrics.Cost', target_field: 'cost_x', override_origin: 'unmarked', saved_target_name: 'cost_x', status: 'auto' },
    { source_path: 'metrics.Margin', target_field: 'margin', status: 'auto' },          // automatic: planner names it
  ];
  const out = collectMappingOverrides({ rows, targetType: 'databricks' });
  assert.deepEqual(out.map((o) => [o.source_path, o.origin || '']), [['metrics.Revenue', 'user'], ['metrics.Cost', '']]);
});

test('auto-detect then re-check then save keeps saved renames (several models)', () => {
  const sections = [{ sourceRef: 'C:/f/Sales.pbix', rows: [
    { source_path: 'metrics.Revenue', target_field: 'revenue_usd', override_origin: 'user', saved_target_name: 'revenue_usd' }] }];
  const out = collectMappingOverrides({ sections, targetType: 'databricks' });
  assert.deepEqual(out, [{ model: 'C:/f/Sales.pbix', source_path: 'metrics.Revenue', target_name: 'revenue_usd', origin: 'user' }]);
});

test('auto-detect then save without a check writes no overrides key (nothing to replace)', () => {
  assert.deepEqual(collectMappingOverrides({ rows: [], targetType: 'databricks' }), []);
});
