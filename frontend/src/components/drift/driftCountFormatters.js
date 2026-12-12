/** Drift count formatting helpers adapted for SIR drift events. */

export function formatDriftSummaryLabel(event) {
  if (!event) return { label: "Not Checked", count: 0 };
  const c = categoryCounts(event);
  const total =
    c.changedMetrics +
    c.removedMetrics +
    c.addedMetrics +
    c.changedTables +
    c.removedTables +
    c.addedTables +
    c.addedColumns +
    c.changedJoins +
    c.removedJoins +
    c.addedJoins +
    c.descriptionDrifts;
  if (event.severity === "clean" || total === 0) return { label: "In Sync", count: 0 };
  return { label: `${total} drift item(s)`, count: total };
}

export function categoryCounts(event) {
  const d = event?.details || {};
  return {
    changedMetrics: (d.dirty_metrics || []).length,
    removedMetrics: (d.removed_metrics || []).length,
    addedMetrics: (d.added_metrics || []).length,
    changedTables: (d.changed_tables || []).length,
    removedTables: (d.removed_tables || []).length,
    addedTables: (d.added_tables || []).length,
    addedColumns: (d.added_columns || []).length,
    changedJoins: (d.changed_joins || []).length,
    removedJoins: (d.removed_joins || []).length,
    addedJoins: (d.added_joins || []).length,
    descriptionDrifts: (d.description_drifts || []).length,
  };
}
