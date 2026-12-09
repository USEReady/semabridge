import test from 'node:test';
import assert from 'node:assert/strict';
import { checkLine, healthSummary, leftOutText } from './measureHealth.js';

test('check line keeps direct SQL and Genie apart', () => {
  assert.equal(checkLine({ context: 'total', direct_sql: { outcome: 'pass' }, genie: { outcome: 'fail' } }),
    'total · direct SQL matches · Genie differs');
  assert.equal(checkLine({ context: 'by Region', direct_sql: { outcome: 'pass' }, genie: {} }),
    'by Region · direct SQL matches');
});

test('left out reason in plain words', () => {
  assert.match(leftOutText({ left_out: { reason: 'conversion_failed', detail: 'needs window metric' } }), /window calculation/);
  assert.equal(leftOutText({ state: 'exact' }), '');
});

test('summary counts each answer separately', () => {
  const s = healthSummary([
    { conversion: { state: 'exact' }, deployment: { state: 'verified' }, numbers: { state: 'matches' } },
    { conversion: { state: 'approximate' }, deployment: { state: 'verified' }, numbers: { state: 'stale' } },
    { conversion: { state: 'left_out' }, deployment: { state: 'not_deployed' }, numbers: { state: 'not_checked' } },
  ]);
  assert.deepEqual([s.total, s.verified, s.approximate, s.left_out, s.matches, s.stale, s.not_checked], [3, 2, 1, 1, 1, 1, 1]);
});
