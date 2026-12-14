import test from 'node:test';
import assert from 'node:assert/strict';
import {
  checkBanners, checkedWhen, isConfigConflict, jobFileForModel, jobProgress, modelStatus, setYamlOption, yamlOption,
} from './projectCheck.js';

test('model status: no plan, settings changed, re-plan, ready', () => {
  assert.equal(modelStatus({ plan: null }).text, 'No current plan: run the check.');
  assert.equal(modelStatus({ plan: { views: 2 }, freshness: 'settings_changed' }).tone, 'warn');
  assert.match(modelStatus({ plan: { views: 2 }, freshness: 'replan_needed' }).text, /re-plan/);
  const ok = modelStatus({ plan: { views: 6, measures_placed: 37, measures_left_out: 3 } });
  assert.equal(ok.tone, 'ok');
  assert.equal(ok.text, 'Ready · 6 views · 37 measures in views · 3 left out');
  assert.equal(modelStatus({ plan: { plan_status: 'stale', plan_error: 'x' } }).text, 'The plan is out of date: x.');
});

test('checked when', () => {
  const now = 1_000_000_000_000;
  assert.equal(checkedWhen({ checked_at: now / 1000 - 20 }, now), 'checked just now');
  assert.equal(checkedWhen({ checked_at: now / 1000 - 600 }, now), 'checked 10 min ago');
  assert.equal(checkedWhen({}, now), '');
});

test('banners: running deploy, settings changed, nothing checked', () => {
  const b = checkBanners({
    models: [{ plan: null }, { plan: null, freshness: 'settings_changed' }],
    deploy_running: [{ catalog: 'c', schema: 's' }],
  });
  assert.equal(b.length, 3);
  assert.match(b[0].text, /c\.s/);
  assert.deepEqual(checkBanners({ models: [{ plan: { views: 1 } }], deploy_running: [] }), []);
});

test('job progress', () => {
  assert.equal(jobProgress({ status: 'running', files: [{ status: 'success' }, { status: 'running' }] }).text,
    'Checking 1 of 2 models finished…');
  const done = jobProgress({ status: 'partial', files: [{ status: 'success' }, { status: 'failed' }] });
  assert.equal(done.running, false);
  assert.equal(done.failed, 1);
});

test('job file of a model matches by saved path', () => {
  const job = { files: [{ file_id: 'a', source_ref: 'C:\\f\\Sales.pbix' }, { file_id: 'b', source_ref: 'C:/f/HR.pbix' }] };
  assert.equal(jobFileForModel(job, { files: ['C:/f/sales.pbix'] }).file_id, 'a');
  assert.equal(jobFileForModel(job, { files: ['C:/f/Other.pbix'] }), null);
});

test('yaml option set keeps the rest of the text', () => {
  const text = '# my comment\nsource:\n  type: pbix\noptions:\n  auto_relationships: true\n';
  const out = setYamlOption(text, 'generate_descriptions', false);
  assert.match(out, /# my comment/);
  assert.equal(yamlOption(out, 'generate_descriptions', true), false);
  assert.equal(yamlOption(out, 'auto_relationships', false), true);
  assert.equal(yamlOption('source: {}', 'auto_relationships', true), true);
});

test('config conflict detection', () => {
  assert.equal(isConfigConflict({ status: 409, payload: { detail: { code: 'config_changed' } } }), true);
  assert.equal(isConfigConflict({ status: 409, payload: { detail: { code: 'other' } } }), false);
  assert.equal(isConfigConflict({ status: 500 }), false);
});

test('a model that only lacks source tables is ready with placeholders, not blocked', async () => {
  const { modelStatus, statusLabel } = await import('./projectCheck.js');
  const only = modelStatus({ plan: { views: 3, measures_placed: 35, publication_blocked: true,
    blocker_codes: ['source_table_missing'], placeholder_tables: ['District', 'Item'] } });
  assert.equal(only.tone, 'placeholder');
  assert.equal(statusLabel(only), 'Ready (placeholders)');
  assert.match(only.text, /^Ready · 2 tables use empty placeholders \(no real data\): District, Item/);
  const real = modelStatus({ plan: { publication_blocked: true, blocker_codes: ['source_table_missing', 'name_override_conflict'],
    placeholder_tables: ['District'] } });
  assert.equal(statusLabel(real), 'Needs attention');
  assert.equal(statusLabel(modelStatus({ plan: null })), 'Not checked');
  assert.equal(statusLabel(modelStatus({ plan: { views: 1 } })), 'Ready');
});
