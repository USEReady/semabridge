import React from "react";

export default function BiTruthGateStatus({ gate }) {
  if (!gate) return null;
  const v = String(gate.verdict || "NOT_RUN").toUpperCase();
  const cls =
    v === "PASS"
      ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
      : v === "FAIL"
      ? "border-rose-500/40 bg-rose-500/10 text-rose-300"
      : "border-slate-700 bg-slate-900/60 text-slate-300";
  return (
    <div className={`rounded border px-3 py-2 text-xs flex flex-wrap items-center justify-between gap-2 ${cls}`}>
      <span className="font-mono font-semibold">BI-TRUTH GATE: {v}</span>
      <span className="text-[11px] opacity-90">{gate.reason || "Evaluated against persisted baseline cases."}</span>
    </div>
  );
}
