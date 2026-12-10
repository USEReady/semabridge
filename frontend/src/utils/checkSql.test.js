import test from 'node:test';
import assert from 'node:assert/strict';

import { cleanModelName, daxLookup, filterSqlRows, sqlViews } from './checkSql.js';

const plan = {
  views: [{
    name: 'store_sales_sales_metrics',
    measures: [
      { name: 'test_measure', source_name: 'Test Measure', expr: 'SUM(source.`units`) * 2', semantic_status: 'approximate' },
      { name: 'total_sales', source_name: 'TotalSales', expr: 'SUM(source.`amount`)' },
    ],
    fields: [{ name: 'segment', display_name: 'Segment', dataset: 'Item', expr: '`item`.`segment`' }],
  }, { name: 'store_sales_time_metrics', measures: [], fields: [] }],
  definitions: [{ view: 'store_sales_sales_metrics', fqn: 'c.s.store_sales_sales_metrics', create_sql: 'CREATE VIEW x' }],
};

test('views carry measure and field SQL and the full definition when present', () => {
  const [sales, time] = sqlViews(plan);
  assert.equal(sales.fqn, 'c.s.store_sales_sales_metrics');
  assert.equal(sales.createSql, 'CREATE VIEW x');
  assert.deepEqual(sales.measures.map((m) => [m.name, m.source, m.approximate]),
    [['test_measure', 'Test Measure', true], ['total_sales', 'TotalSales', false]]);
  assert.deepEqual(sales.fields[0], { name: 'segment', source: 'Segment', expr: '`item`.`segment`', table: 'Item', dax: '' });
  assert.equal(time.createSql, '');
  assert.deepEqual(sqlViews(null), []);
});

test('search matches Databricks name, Power BI name or SQL', () => {
  const rows = sqlViews(plan)[0].measures;
  assert.deepEqual(filterSqlRows(rows, 'totalsales').map((r) => r.name), ['total_sales']);
  assert.deepEqual(filterSqlRows(rows, '* 2').map((r) => r.name), ['test_measure']);
  assert.equal(filterSqlRows(rows, '  ').length, 2);
});

test('model names lose the upload prefix and extension', () => {
  assert.equal(cleanModelName('72623f407e2c4eafac5ac235e2c76153_Artificial Intelligence Sample 2'), 'Artificial Intelligence Sample 2');
  assert.equal(cleanModelName('uploads/1d74c439629243c897c6b1de899677cf_Store_Sales.pbix'), 'Store_Sales');
  assert.equal(cleanModelName('Sales'), 'Sales');
});

test('DAX comes from the check result, matched by Power BI name', () => {
  const result = { entity_mappings: [
    { entity_kind: 'measure', source_name: 'TotalSales', source_expression: 'SUM(Sales[Amount])' },
    { entity_kind: 'measure', source_name: 'Test Measure', source_expression: '' },
    { entity_kind: 'column', source_table: 'Item', source_name: 'Segment', source_expression: 'UPPER(Item[Seg])' },
  ] };
  const [sales] = sqlViews(plan, result);
  assert.deepEqual(sales.measures.map((m) => m.dax), ['', 'SUM(Sales[Amount])']);
  assert.equal(sales.fields[0].dax, 'UPPER(Item[Seg])');
  assert.equal(daxLookup(null).measures.size, 0);
});
