import React from "react";
import { categoryCounts } from "./driftCountFormatters";

export default function DriftCategorySummary({ event }) {
  if (!event) return null;
  const c = categoryCounts(event);
  const items = [
    ["Changed Metrics", c.changedMetrics, "text-amber-300"],
    ["Removed Metrics", c.removedMetrics, "text-rose-300"],
    ["Changed Tables", c.changedTables, "text-cyan-300"],
    ["Removed Tables", c.removedTables, "text-rose-300"],
    ["Altered Joins", c.changedJoins, "text-purple-300"],
  ].filter(([, cnt]) => cnt > 0);

  if (items.length === 0) {
    return <span className="text-[11px] text-emerald-300">All SIR objects in sync</span>;
  }

  return (
    <div className="flex flex-wrap gap-2 text-[11px]">
      {items.map(([label, cnt, cls]) => (
        <span key={label} className={`px-2 py-0.5 rounded bg-slate-900 border border-slate-800 ${cls}`}>
          {label}: <strong className="font-mono">{cnt}</strong>
        </span>
      ))}
    </div>
  );
}
