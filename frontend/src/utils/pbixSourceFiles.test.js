/**
 * Run: node --test src/utils/pbixSourceFiles.test.js   (from frontend/)
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { pbixFileRows, showsPbixFileList } from './pbixSourceFiles.js';

test('rows: one per model, missing files flagged, rows without a model dropped', () => {
  const rows = pbixFileRows([
    { model_key: 'SALES', file_name: 'Sales.pbix', exists: true, uploaded_at: '2026-12-02T10:00:00Z' },
    { model_key: 'AI', file_name: 'AI.pbix', exists: false },
    { file_name: 'nokey.pbix' },
  ]);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].modelKey, 'SALES');
  assert.match(rows[0].uploaded, /^uploaded /);
  assert.equal(rows[1].missing, true);
  assert.deepEqual(pbixFileRows(null), []);
});

test('the list shows only for Databricks projects with several pbix files', () => {
  const base = { source_type: 'pbix', target_type: 'databricks', pbix_models: ['a.pbix', 'b.pbix'] };
  assert.equal(showsPbixFileList(base), true);
  assert.equal(showsPbixFileList({ ...base, target_type: 'snowflake' }), false);   // Snowflake unchanged
  assert.equal(showsPbixFileList({ ...base, pbix_models: [] }), false);             // single pbix: today's field
  assert.equal(showsPbixFileList({ ...base, source_type: 'fabric' }), false);       // Fabric: no files
});
