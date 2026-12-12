/** Single source of truth for DryRunSummaryCard & DropLedger counts. */

export function summarizeDryRunCounts(dryRunResult) {
  const mappings = dryRunResult?.mappings || [];
  const entries = dryRunResult?.drop_ledger?.entries || [];
  const unresolvedEntries = entries.filter((e) => e.disposition === "unresolved");
  const nameChanges = dryRunResult?.name_changes || [];

  const sqlVerified = mappings.filter((m) => m.status === "ready").length;
  const excludedHelpers = mappings.filter((m) => m.status === "excluded").length;
  const unresolvedMetrics = mappings.filter((m) => m.status === "dropped").length;
  const nonMetricUnresolved = unresolvedEntries.filter((e) => e.object_type !== "metric").length;

  return {
    sqlVerified,
    excludedHelpers,
    unresolvedMetrics,
    nonMetricUnresolved,
    dropLedgerTotal: entries.length,
    unresolvedLedgerCount: unresolvedEntries.length,
    nameChangesCount: nameChanges.length,
  };
}
