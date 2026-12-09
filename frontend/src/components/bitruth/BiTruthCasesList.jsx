import React from "react";
import BiTruthResultRow from "./BiTruthResultRow";

export default function BiTruthCasesList({ results = [], filter = "all" }) {
  const filtered = results.filter((r) => {
    if (filter === "passed") return r.passed;
    if (filter === "failed") return !r.passed;
    return true;
  });

  if (filtered.length === 0) {
    return <div className="text-xs text-slate-400 py-3">No BI-Truth cases match the current filter.</div>;
  }

  return (
    <div className="divide-y divide-slate-800 border border-slate-800 rounded">
      {filtered.map((r) => (
        <BiTruthResultRow key={r.case_id} result={r} />
      ))}
    </div>
  );
}
