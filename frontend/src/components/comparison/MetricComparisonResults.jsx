import React from "react";

export default function MetricComparisonResults({ comparisons = [] }) {
  if (comparisons.length === 0) {
    return <div className="text-xs text-slate-400">No metric comparisons run yet.</div>;
  }
  return (
    <div className="divide-y divide-slate-800 border border-slate-800 rounded text-xs font-mono">
      {comparisons.map((c, idx) => (
        <div key={c.metric_id || idx} className="px-3 py-2 flex items-center justify-between gap-3">
          <span className="text-slate-200">{c.metric_id}</span>
          <div className="flex items-center gap-3 text-[11px]">
            <span className="text-slate-400">L: {c.left_value ?? "—"}</span>
            <span className="text-slate-400">R: {c.right_value ?? "—"}</span>
            <span className={c.live_verdict === "PASS" ? "text-emerald-300" : "text-rose-300"}>
              {c.live_verdict || c.status || "—"}
            </span>
          </div>
        </div>
      ))}
    </div>
  );
}
