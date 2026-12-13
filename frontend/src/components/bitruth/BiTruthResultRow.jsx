import React, { useState } from "react";
import BiTruthCaseDetail from "./BiTruthCaseDetail";

function fmt(v) {
  if (v === null || v === undefined) return "null";
  const n = Number(v);
  if (Number.isNaN(n)) return String(v);
  return Number.isInteger(n) ? n.toLocaleString() : n.toLocaleString(undefined, { maximumFractionDigits: 4 });
}

export default function BiTruthResultRow({ result, earlierRuns = [] }) {
  const [open, setOpen] = useState(false);
  const [showEarlier, setShowEarlier] = useState(false);
  const verdict = result?.verdict || (result?.passed ? "PASS" : "FAIL");
  const badge =
    verdict === "PASS"
      ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"
      : verdict === "ERROR"
      ? "bg-amber-500/20 text-amber-300 border border-amber-500/40"
      : verdict === "FAIL"
      ? "bg-rose-500/20 text-rose-300 border border-rose-500/40"
      : "bg-slate-800 text-slate-300 border border-slate-700";

  return (
    <div className="px-3 py-2 space-y-1.5 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <button type="button" onClick={() => setOpen(!open)} className="text-left text-slate-200 hover:text-cyan-300 font-medium truncate">
            {open ? "▾" : "▸"} {result.question}
          </button>
          {earlierRuns.length > 0 && (
            <button
              type="button"
              onClick={() => setShowEarlier(!showEarlier)}
              className="px-1.5 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-[10px] text-slate-400 shrink-0"
            >
              {showEarlier ? "Hide" : "Earlier runs"} ({earlierRuns.length})
            </button>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-3 font-mono text-[11px] shrink-0">
          <span className="text-slate-400">BI: <strong className={result.case_status === "awaiting_source" ? "text-amber-300" : "text-slate-200"}>{result.case_status === "awaiting_source" && result.expected_source_value == null ? "awaiting" : fmt(result.expected_source_value)}</strong></span>
          <span className="text-slate-400">WH: <strong className="text-slate-200">{fmt(result.target_value)}</strong></span>
          <span className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${badge}`}>{verdict}</span>
        </div>
      </div>
      {open && <BiTruthCaseDetail item={result} />}
      {showEarlier && earlierRuns.length > 0 && (
        <div className="ml-4 pl-2 border-l border-slate-800 divide-y divide-slate-800/60">
          {earlierRuns.map((er) => (
            <BiTruthResultRow key={er.case_id} result={er} />
          ))}
        </div>
      )}
    </div>
  );
}
