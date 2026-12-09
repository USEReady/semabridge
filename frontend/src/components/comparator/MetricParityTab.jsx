import React from "react";
import { formatNum, verdictBadgeClass } from "./comparatorUtils";

export default function MetricParityTab({ live }) {
  const verdicts = live?.verdicts || {};
  const entries = Object.entries(verdicts);

  if (entries.length === 0) {
    return (
      <div className="text-xs text-slate-400">
        Click &apos;Refresh BI &amp; Warehouse&apos; below to compare live Source BI and Target Warehouse numbers.
      </div>
    );
  }

  return (
    <div className="space-y-2 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2 text-slate-300">
        <span>
          Live metric parity computed for <span className="font-semibold text-cyan-300">{entries.length}</span> deployed metrics.
        </span>
        <span className="text-[11px] text-slate-500">
          Reflects currently deployed view; redeploy after compiler updates to include newly unlocked metrics.
        </span>
      </div>
      <div className="max-h-64 overflow-y-auto rounded border border-slate-800 divide-y divide-slate-800/70">
        {entries.map(([mid, v]) => {
          const srcVal = live?.source_values?.[mid] ?? v?.source_value;
          const tgtVal = live?.values?.[mid] ?? v?.target_value;
          const badgeTxt =
            v?.status === "zero_target"
              ? "TARGET 0"
              : v?.status === "empty_target"
              ? "TARGET NULL"
              : v?.verdict || "UNKNOWN";
          return (
            <div key={mid} className="px-3 py-2 space-y-0.5 font-mono text-[11px]">
              <div className="flex items-center justify-between gap-3">
                <span className="text-slate-200 truncate">{mid}</span>
                <div className="flex items-center gap-3 shrink-0">
                  <span className="text-slate-400">BI: {formatNum(srcVal)}</span>
                  <span className="text-slate-400">WH: {formatNum(tgtVal)}</span>
                  <span className={`px-1.5 py-0.5 rounded text-[10px] ${verdictBadgeClass(v?.verdict)}`}>
                    {badgeTxt}
                  </span>
                </div>
              </div>
              {v?.reason && <div className="text-[10px] text-slate-400">{v.reason}</div>}
            </div>
          );
        })}
      </div>
    </div>
  );
}
