import React from "react";

export default function MetricComparisonResults({ comparisons = [] }) {
  if (comparisons.length === 0) {
    return <div className="text-xs text-slate-400">No metric comparisons run yet.</div>;
  }
  return (
    <div className="divide-y divide-slate-800 border border-slate-800 rounded text-xs font-mono">
      {comparisons.map((c, idx) => {
        const hasLive = c.left_value !== undefined || c.right_value !== undefined;
        const badge = c.live_verdict || c.status || "—";
        const badgeCls =
          c.live_verdict === "PASS" || (!c.live_verdict && c.status === "equivalent")
            ? "text-emerald-300"
            : c.status === "missing_on_one_side" || c.status === "not_comparable"
              ? "text-amber-300"
              : "text-rose-300";
        return (
          <div key={c.metric_id || idx} className="px-3 py-2 flex items-center justify-between gap-3">
            <span className="text-slate-200">{c.metric_id}</span>
            <div className="flex items-center gap-3 text-[11px]">
              {hasLive && <span className="text-slate-400">L: {c.left_value ?? "—"}</span>}
              {hasLive && <span className="text-slate-400">R: {c.right_value ?? "—"}</span>}
              {c.metadata_differs && <span className="text-sky-300">meta/schema diff</span>}
              <span className={badgeCls}>{badge}</span>
            </div>
          </div>
        );
      })}
    </div>
  );
}
