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
      <div className="text-slate-300">
        Live metric parity computed for <span className="font-semibold text-cyan-300">{entries.length}</span> deployed metrics.
      </div>
      <div className="max-h-56 overflow-y-auto rounded border border-slate-800 divide-y divide-slate-800/70">
        {entries.map(([mid, v]) => (
          <div key={mid} className="flex items-center justify-between gap-3 px-3 py-1.5 font-mono text-[11px]">
            <span className="text-slate-200 truncate">{mid}</span>
            <div className="flex items-center gap-3 shrink-0">
              <span className="text-slate-400">BI: {formatNum(v?.source_value)}</span>
              <span className="text-slate-400">WH: {formatNum(v?.target_value)}</span>
              <span className={`px-1.5 py-0.5 rounded text-[10px] ${verdictBadgeClass(v?.verdict)}`}>
                {v?.verdict || "UNKNOWN"}
              </span>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
