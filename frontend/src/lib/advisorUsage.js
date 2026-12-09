/**
 * Usage telemetry helpers for the Migration Advisor. The backend sends
 * `usage: null` (or null view/user counts) when usage is not tracked for a
 * platform; the UI must then say "Not tracked" instead of showing zeros.
 */

export const NOT_TRACKED = "Not tracked";

export function isUsageTracked(entity) {
  if (!entity) return false;
  if (entity.usage_tracked === false || entity.usage === null) return false;
  if (entity.usage_source === "not_tracked") return false;
  return entity.views_window != null || entity.users_window != null;
}

export function formatUsageCount(value) {
  return value == null ? NOT_TRACKED : Number(value).toLocaleString();
}

/** Summary-level: high/low-usage buckets are meaningless when usage is untracked. */
export function isSummaryUsageTracked(summary) {
  if (!summary) return false;
  if (summary.usage_tracked === false || summary.usage === null) return false;
  if (summary.usage_source === "not_tracked") return false;
  return summary.suggested_pending != null;
}
