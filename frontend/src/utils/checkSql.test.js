import test from 'node:test';
import assert from 'node:assert/strict';

import { cleanModelName, daxLookup, filterSqlRows, nameChange, snakeName, sqlViews } from './checkSql.js';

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
  const seg = sales.fields[0];
  assert.deepEqual([seg.name, seg.source, seg.expr, seg.table, seg.dax], ['segment', 'Segment', '`item`.`segment`', 'Item', '']);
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

const joined = {
  views: [{
    name: 'opps_metrics', source_dataset: 'Opportunities',
    joins: [
      { name: 'accounts', alias: 'accounts', dataset: 'Accounts', relationship: ['Opportunities', ['AccountSeq'], 'Accounts', ['AccountSeq']] },
      { name: 'industries', alias: 'industries', dataset: 'Industries', relationship: ['Accounts', ['Industry'], 'Industries', ['Industry']] },
    ],
    measures: [{ name: 'revenue_won', source_name: 'Revenue Won', source_id: { table: 'Opportunities', name: 'Revenue Won' } }],
    fields: [
      { name: 'budget', display_name: 'Budget', dataset: 'Opportunities', column: 'Budget', path: 'source', expr: 'source.`budget`', synonyms: ['Budget'] },
      { name: 'industries_industry', display_name: 'Industry', dataset: 'Industries', column: 'Industry', path: 'accounts.industries',
        expr: '`accounts`.`industries`.`industry`' },
      { name: 'calc', display_name: 'Calc', dataset: 'Opportunities', column: 'Calc', path: 'source', expr: 'source.`a` + 1' },
    ],
  }],
  tables: [
    { dataset: 'Opportunities', status: 'bound', catalog: 'c', schema: 's', name: 'opps', columns: [{ name: 'budget', type: 'DOUBLE' }] },
    { dataset: 'Industries', status: 'stub', catalog: 'c', schema: 's', name: 'ind', columns: [{ name: 'industry', type: 'STRING' }] },
  ],
  renames: [{ view: 'opps_metrics', kind: 'field', original: 'Industry', final: 'industries_industry', why: 'kept the name already deployed',
    source_id: { table: 'Industries', name: 'Industry' } }],
};
const joinedResult = { entity_mappings: [
  { entity_kind: 'column', source_name: 'Budget', source_path: 'datasets.Opportunities.columns.Budget', source_data_type: 'double',
    synonyms: ['budget', 'spend'] },
] };

test('a column shows its Power BI name, the real Databricks column and why the name changed', () => {
  const [v] = sqlViews(joined, joinedResult);
  const [budget, industry, calc] = v.fields;
  assert.equal(budget.powerBi, 'Opportunities[Budget]');
  assert.equal(budget.powerBiType, 'double');
  assert.equal(budget.reads, 'c.s.opps.budget');
  assert.equal(budget.readsType, 'DOUBLE');
  assert.equal(budget.tableState, '');
  assert.deepEqual(budget.via, []);
  assert.equal(budget.nameChange, 'Lowercase with underscores (Databricks naming)');
  assert.deepEqual(budget.synonyms, ['budget', 'spend']);                 // check result wins over the plan
  assert.deepEqual(industry.via, [{ table: 'Accounts', on: 'AccountSeq' }, { table: 'Industries', on: 'Industry' }]);
  assert.equal(industry.reads, 'c.s.ind.industry');
  assert.equal(industry.tableState, 'empty placeholder table');
  assert.equal(industry.nameChange, 'Kept the name already deployed');    // the plan's own reason
  assert.equal(calc.reads, '');                                            // not a plain column: no guess
  assert.equal(v.measures[0].nameChange, 'Lowercase with underscores (Databricks naming)');
});

test('name change reasons', () => {
  assert.equal(snakeName('Probability (raw)'), 'probability_raw');
  assert.equal(nameChange('City', 'City'), null);
  assert.equal(nameChange('Campaign Name', 'campaigns_campaign_name'), 'Table name added to keep it unique in the view');
  assert.equal(snakeName('AccountID'), 'account_id');
  assert.equal(snakeName('DaysToClose'), 'days_to_close');
  assert.equal(nameChange('Cases MoM%', 'cases_mo_m_pct'), 'Lowercase with underscores (Databricks naming)');
  assert.equal(nameChange('Close %', 'close_pct'), 'Lowercase with underscores (Databricks naming)');
  assert.equal(nameChange('Revenue', 'income'), 'Renamed to fit Databricks naming');
  assert.equal(nameChange('A', 'b', 'your saved name'), 'Your saved name');
});

test('column DAX is found from the mapping path when the table field is absent', () => {
  const r = { entity_mappings: [{ entity_kind: 'column', source_name: 'Calc', source_path: 'datasets.Opportunities.columns.Calc',
    source_expression: '[A] + 1' }] };
  assert.equal(sqlViews(joined, r)[0].fields[2].dax, '[A] + 1');
});
