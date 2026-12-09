/**
 * Shared pure formatters for drift object vs metric count labels.
 * Keeps object(s) strictly bound to objects_compared and metric(s) strictly bound to metrics_compared.
 */

export function formatCheckResultMessage(data = {}) {
  if (data.status === 'IN_SYNC_SINCE_CAPTURE' || data.status === 'BASELINE_CAPTURED') {
    const count = data.metrics_compared ?? data.baseline_metrics ?? 0;
    return `Live baseline captured (${count} metric(s)) — next check compares against this snapshot.`;
  }
  if (data.status === 'NOT_CHECKED') {
    return `Check not run: ${data.not_checked_reason || 'Not checked'}`;
  }
  const hasObjects = data.objects_compared !== undefined && data.objects_compared !== null;
  const subjectText = hasObjects
    ? `${data.objects_compared} object(s)`
    : `${data.metrics_compared !== undefined && data.metrics_compared !== null ? data.metrics_compared : '—'} metric(s)`;
  if (data.status === 'IN_SYNC') {
    return `In sync: Checked ${subjectText} · 0 drift detected.`;
  }
  const detCount = data.drift_detected ?? 0;
  const newCount = data.new_events !== undefined ? data.new_events : detCount;
  return newCount > 0 && detCount > newCount
    ? `Drift detected: Checked ${subjectText} · ${detCount} drift event(s) detected (${newCount} pending review).`
    : `Drift detected: Checked ${subjectText} · ${detCount} drift event(s) detected.`;
}

export function formatHeaderComparisonSummary(curTarget = {}) {
  const hasObjects = curTarget.objects_compared !== undefined && curTarget.objects_compared !== null;
  const hasMetrics = curTarget.metrics_compared !== undefined && curTarget.metrics_compared !== null;
  if (hasObjects && curTarget.objects_compared > 0) {
    const metricPart = hasMetrics ? ` (${curTarget.metrics_compared} metric(s))` : '';
    return `${curTarget.objects_compared} object(s)${metricPart} compared`;
  }
  if (hasMetrics && curTarget.metrics_compared > 0) {
    return `${curTarget.metrics_compared} metric(s) compared`;
  }
  return null;
}

export function formatComparedObjectsAndMetrics(objectsCompared, metricsCompared = 0) {
  if (objectsCompared !== null && objectsCompared !== undefined) {
    return `${objectsCompared} object(s) (${metricsCompared} metric(s)) compared`;
  }
  return `${metricsCompared} metric(s) compared`;
}
