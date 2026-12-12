import React, { useState } from "react";
import MetricParityTab from "./comparator/MetricParityTab";
import SliceParityTab from "./comparator/SliceParityTab";
import GoldenDatasetTab from "./comparator/GoldenDatasetTab";
import TimeWindowParityTab from "./comparator/TimeWindowParityTab";
import QualityLinterTab from "./comparator/QualityLinterTab";
import AccessPolicyTab from "./comparator/AccessPolicyTab";

const TABS = [
  ["metric_parity", "Metric Parity"],
  ["slice_parity", "Slice Parity"],
  ["golden_dataset", "Golden Dataset"],
  ["time_window", "Time Window"],
  ["quality_linter", "Quality Linter"],
  ["access_policy", "Access Policy"],
];

export function BiTruthGateBadge({ gate }) {
  if (!gate) return null;
  const cls =
    gate.verdict === "PASS"
      ? "bg-emerald-500/20 text-emerald-300"
      : gate.verdict === "FAIL"
      ? "bg-rose-500/20 text-rose-300"
      : "bg-slate-800 text-slate-300";
  return <span className={`px-2 py-0.5 rounded font-mono text-[10px] font-semibold ${cls}`}>GATE: {gate.verdict}</span>;
}

export function ComparatorTabs({ activeProjectId, ontology, live, onRefreshSlice }) {
  const [subTab, setSubTab] = useState("metric_parity");

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-4 space-y-3">
      <div className="flex flex-wrap gap-1.5 border-b border-slate-800 pb-2.5">
        {TABS.map(([id, label]) => (
          <button
            key={id}
            type="button"
            onClick={() => setSubTab(id)}
            className={`px-2.5 py-1 rounded text-xs font-medium ${
              subTab === id ? "bg-cyan-500/20 text-cyan-300 border border-cyan-500/40" : "text-slate-400 hover:text-slate-200"
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      {subTab === "metric_parity" && <MetricParityTab live={live} />}
      {subTab === "slice_parity" && (
        <SliceParityTab activeProjectId={activeProjectId} ontology={ontology} onRefreshSlice={onRefreshSlice} />
      )}
      {subTab === "golden_dataset" && <GoldenDatasetTab activeProjectId={activeProjectId} ontology={ontology} />}
      {subTab === "time_window" && <TimeWindowParityTab activeProjectId={activeProjectId} ontology={ontology} />}
      {subTab === "quality_linter" && <QualityLinterTab activeProjectId={activeProjectId} />}
      {subTab === "access_policy" && <AccessPolicyTab activeProjectId={activeProjectId} />}
    </div>
  );
}
