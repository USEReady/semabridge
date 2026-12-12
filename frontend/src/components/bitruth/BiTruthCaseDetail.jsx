import React from "react";

export default function BiTruthCaseDetail({ item }) {
  if (!item) return null;
  return (
    <div className="rounded bg-slate-950/70 border border-slate-800 p-2.5 font-mono text-[11px] text-slate-300 space-y-1">
      <div>Case ID: {item.case_id} · Metric: {item.metric_id}</div>
      <div>Rule: {item.used_absolute_rule ? "Absolute floor" : "Relative tolerance"}</div>
      {item.reason && <div>Reason: {item.reason}</div>}
      {item.expected_sql && (
        <pre className="whitespace-pre-wrap text-[10px] text-cyan-300/90 bg-slate-900/70 p-2 rounded">{item.expected_sql}</pre>
      )}
    </div>
  );
}
