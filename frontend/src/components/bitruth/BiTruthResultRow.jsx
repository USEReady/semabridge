import React, { useState } from "react";
import BiTruthCaseDetail from "./BiTruthCaseDetail";

function fmt(v) {
  if (v === null || v === undefined) return "null";
  const n = Number(v);
  if (Number.isNaN(n)) return String(v);
  return Number.isInteger(n) ? n.toLocaleString() : n.toLocaleString(undefined, { maximumFractionDigits: 4 });
}

export default function BiTruthResultRow({ result }) {
  const [open, setOpen] = useState(false);
  const verdict = result?.verdict || (result?.passed ? "PASS" : "FAIL");
  const badge =
    verdict === "PASS"
      ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"
      : verdict === "FAIL"
      ? "bg-rose-500/20 text-rose-300 border border-rose-500/40"
      : "bg-slate-800 text-slate-300 border border-slate-700";

  return (
    <div className="p-2.5 space-y-1.5 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <button type="button" onClick={() => setOpen(!open)} className="text-left text-slate-200 hover:text-cyan-300 font-medium">
          {result.question}
        </button>
        <div className="flex flex-wrap items-center gap-3 font-mono text-[11px] shrink-0">
          <span className="text-slate-400">BI: <strong className="text-slate-200">{fmt(result.expected_source_value)}</strong></span>
          <span className="text-slate-400">WH: <strong className="text-slate-200">{fmt(result.target_value)}</strong></span>
          <span className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${badge}`}>{verdict}</span>
        </div>
      </div>
      {result.reason && <div className="text-[11px] text-slate-400 font-mono">{result.reason}</div>}
      {open && <BiTruthCaseDetail item={result} />}
    </div>
  );
}
