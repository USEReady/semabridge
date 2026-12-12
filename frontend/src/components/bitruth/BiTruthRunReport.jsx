import React from "react";

export default function BiTruthRunReport({ truthEval }) {
  if (!truthEval) return null;
  const pct = Number(truthEval.accuracy_pct || 0);
  const cls = pct >= 95 ? "text-emerald-300" : pct >= 70 ? "text-amber-300" : "text-rose-300";
  return (
    <div className="rounded border border-slate-800 bg-slate-950/60 px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-xs font-mono">
      <span className={`font-semibold ${cls}`}>
        Accuracy: {truthEval.accuracy_pct}% ({truthEval.passed_cases}/{truthEval.total_cases} passed)
      </span>
      <span className="text-slate-400">Status: {String(truthEval.status || "evaluated").toUpperCase()}</span>
    </div>
  );
}
