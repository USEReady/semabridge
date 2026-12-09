/** Drift count formatting helpers adapted for SIR drift events. */

export function formatDriftSummaryLabel(event) {
  if (!event) return { label: "Not Checked", count: 0 };
  const details = event.details || {};
  const changed = (details.dirty_metrics || []).length;
  const removed = (details.removed_metrics || []).length;
  const tables = (details.changed_tables || []).length + (details.removed_tables || []).length;
  const joins = (details.changed_joins || []).length;
  const total = changed + removed + tables + joins;
  if (event.severity === "clean" || total === 0) return { label: "In Sync", count: 0 };
  return { label: `${total} drift item(s)`, count: total };
}

export function categoryCounts(event) {
  const d = event?.details || {};
  return {
    changedMetrics: (d.dirty_metrics || []).length,
    removedMetrics: (d.removed_metrics || []).length,
    changedTables: (d.changed_tables || []).length,
    removedTables: (d.removed_tables || []).length,
    changedJoins: (d.changed_joins || []).length,
  };
}
