import React from "react";
import DriftCategorySummary from "./DriftCategorySummary";
import FormattedDiffText from "./FormattedDiffText";

export default function DriftFindingDetail({ event }) {
  if (!event) return null;
  const d = event.details || {};
  return (
    <div className="space-y-2 pt-2 border-t border-slate-800/80 text-xs">
      <DriftCategorySummary event={event} />
      <FormattedDiffText title="Changed Metrics" items={d.dirty_metrics} tone="amber" />
      <FormattedDiffText title="Removed Metrics" items={d.removed_metrics} tone="rose" />
      <FormattedDiffText title="Changed Tables" items={d.changed_tables} tone="amber" />
      <FormattedDiffText title="Removed Tables" items={d.removed_tables} tone="rose" />
      <FormattedDiffText title="Altered Joins" items={d.changed_joins} tone="purple" />
    </div>
  );
}
