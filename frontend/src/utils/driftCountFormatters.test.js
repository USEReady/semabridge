import test from 'node:test';
import assert from 'node:assert/strict';

import {
  formatCheckResultMessage,
  formatHeaderComparisonSummary,
  formatComparedObjectsAndMetrics,
} from '../components/drift/driftCountFormatters.js';

test('formatCheckResultMessage handles IN_SYNC_SINCE_CAPTURE using metrics_compared', () => {
  const msg = formatCheckResultMessage({
    status: 'IN_SYNC_SINCE_CAPTURE',
    metrics_compared: 14,
  });
  assert.match(msg, /Live baseline captured \(14 metric\(s\)\)/);
  assert.match(msg, /next check compares against this snapshot/);
});

test('formatCheckResultMessage keeps legacy BASELINE_CAPTURED compatibility using baseline_metrics', () => {
  const msg = formatCheckResultMessage({
    status: 'BASELINE_CAPTURED',
    baseline_metrics: 9,
  });
  assert.match(msg, /Live baseline captured \(9 metric\(s\)\)/);
});

test('formatCheckResultMessage handles NOT_CHECKED with not_checked_reason', () => {
  const msg = formatCheckResultMessage({
    status: 'NOT_CHECKED',
    not_checked_reason: 'NO_DEPLOY_BASELINE',
  });
  assert.equal(msg, 'Check not run: NO_DEPLOY_BASELINE');
});

test('formatCheckResultMessage handles IN_SYNC with objects_compared and falls back to metrics_compared', () => {
  const objMsg = formatCheckResultMessage({
    status: 'IN_SYNC',
    objects_compared: 12,
    metrics_compared: 5,
  });
  assert.equal(objMsg, 'In sync: Checked 12 object(s) · 0 drift detected.');

  const metricFallbackMsg = formatCheckResultMessage({
    status: 'IN_SYNC',
    metrics_compared: 5,
  });
  assert.equal(metricFallbackMsg, 'In sync: Checked 5 metric(s) · 0 drift detected.');
});

test('formatCheckResultMessage handles DRIFT_DETECTED with and without new_events', () => {
  const withNew = formatCheckResultMessage({
    status: 'DRIFT_DETECTED',
    objects_compared: 8,
    drift_detected: 3,
    new_events: 2,
  });
  assert.equal(withNew, 'Drift detected: Checked 8 object(s) · 3 drift event(s) detected (2 pending review).');

  const withoutNew = formatCheckResultMessage({
    status: 'DRIFT_DETECTED',
    metrics_compared: 4,
    drift_detected: 1,
  });
  assert.equal(withoutNew, 'Drift detected: Checked 4 metric(s) · 1 drift event(s) detected.');
});

test('formatHeaderComparisonSummary and formatComparedObjectsAndMetrics keep object and metric labels distinct', () => {
  assert.equal(
    formatHeaderComparisonSummary({ objects_compared: 10, metrics_compared: 4 }),
    '10 object(s) (4 metric(s)) compared',
  );
  assert.equal(
    formatHeaderComparisonSummary({ metrics_compared: 4 }),
    '4 metric(s) compared',
  );
  assert.equal(formatHeaderComparisonSummary({}), null);
  assert.equal(formatComparedObjectsAndMetrics(6, 2), '6 object(s) (2 metric(s)) compared');
  assert.equal(formatComparedObjectsAndMetrics(null, 2), '2 metric(s) compared');
});
