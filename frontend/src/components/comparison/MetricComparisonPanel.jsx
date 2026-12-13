import React from "react";
import MetricComparisonResults from "./MetricComparisonResults";

export default function MetricComparisonPanel({ comparisons = [] }) {
  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-4 space-y-3 text-xs">
      <div className="font-semibold text-slate-100">Metric Comparison Results ({comparisons.length})</div>
      <MetricComparisonResults comparisons={comparisons} />
    </div>
  );
}
