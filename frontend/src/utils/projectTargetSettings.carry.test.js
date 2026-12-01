/**
 * Editing a project in the setup wizard keeps the settings only the Settings
 * page edits (Databricks Ask AI); every other save is unchanged.
 *
 * Run: node --test src/utils/projectTargetSettings.carry.test.js   (from frontend/)
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { parse } from 'yaml';
import { carrySettingsOwnedKeysInYaml, settingsOwnedKeysToCarry } from './projectTargetSettings.js';

const SAVED_DBX = `project_name: P
targets:
- type: databricks
  catalog: c
  schema: s
  ask_ai_enabled: true
  ask_ai_users:
  - me@example.com
  genie_space_ids:
    '': abc123
`;

const WIZARD_DBX = `project_name: P
targets:
- type: databricks
  catalog: c
  schema: s2
  staging_schema: c.stage
`;

test('Ask AI settings survive a wizard edit of a Databricks project', () => {
  const out = parse(carrySettingsOwnedKeysInYaml(SAVED_DBX, WIZARD_DBX));
  const t = out.targets[0];
  assert.equal(t.ask_ai_enabled, true);
  assert.deepEqual(t.ask_ai_users, ['me@example.com']);
  assert.deepEqual(t.genie_space_ids, { '': 'abc123' });
  assert.equal(t.schema, 's2');                       // the wizard's own fields still win
  assert.equal(t.staging_schema, 'c.stage');
});

test('Snowflake projects save exactly what the wizard wrote', () => {
  const saved = 'targets:\n- type: snowflake\n  database: D\n  schema: S\n';
  const wizard = 'targets:\n- type: snowflake\n  database: D\n  schema: S2\n';
  assert.equal(carrySettingsOwnedKeysInYaml(saved, wizard), wizard);
});

test('a new project (nothing saved) is unchanged', () => {
  assert.equal(carrySettingsOwnedKeysInYaml('', WIZARD_DBX), WIZARD_DBX);
  assert.equal(carrySettingsOwnedKeysInYaml(null, WIZARD_DBX), WIZARD_DBX);
});

test('switching the target away from Databricks carries nothing', () => {
  const wizardSnow = 'targets:\n- type: snowflake\n  database: D\n';
  assert.equal(carrySettingsOwnedKeysInYaml(SAVED_DBX, wizardSnow), wizardSnow);
});

test('a Databricks project without Ask AI settings saves unchanged', () => {
  const saved = 'targets:\n- type: databricks\n  catalog: c\n';
  assert.equal(carrySettingsOwnedKeysInYaml(saved, WIZARD_DBX), WIZARD_DBX);
});

test('a key the wizard set itself is never overwritten', () => {
  const carry = settingsOwnedKeysToCarry(
    { targets: [{ type: 'databricks', ask_ai_enabled: true }] },
    { targets: [{ type: 'databricks', ask_ai_enabled: false }] },
  );
  assert.deepEqual(carry, {});
});

test('a target kept under `target:` is handled too', () => {
  const saved = 'target:\n  type: databricks\n  ask_ai_enabled: true\n';
  const wizard = 'target:\n  type: databricks\n  catalog: c\n';
  assert.equal(parse(carrySettingsOwnedKeysInYaml(saved, wizard)).target.ask_ai_enabled, true);
});

test('unreadable YAML falls back to what the wizard wrote', () => {
  assert.equal(carrySettingsOwnedKeysInYaml('targets: [unclosed', WIZARD_DBX), WIZARD_DBX);
});
