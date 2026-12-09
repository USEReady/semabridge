import React, { useState } from "react";
import BiTruthResultRow from "./BiTruthResultRow";

const PAGE_SIZE = 15;

function errorSignature(reason) {
  if (!reason) return "";
  const cleaned = reason.replace(/^Target query failed:\s*/i, "").split("| SQL:")[0].trim();
  return cleaned.length > 140 ? `${cleaned.slice(0, 140)}…` : cleaned;
}

export default function BiTruthCasesList({ results = [], filter = "all" }) {
  const [page, setPage] = useState(0);
  const [openErrorKey, setOpenErrorKey] = useState(null);

  const filtered = results.filter((r) => {
    if (filter === "passed") return r.passed;
    if (filter === "failed") return !r.passed && r.verdict !== "ERROR";
    if (filter === "errored") return r.verdict === "ERROR";
    return true;
  });

  if (filtered.length === 0) {
    return <div className="text-xs text-slate-400 py-3">No BI-Truth cases match the current filter.</div>;
  }

  // Group by metric, newest first
  const sorted = [...filtered].sort((a, b) => String(b.created_at || "").localeCompare(String(a.created_at || "")));
  const metricGroupsMap = new Map();
  for (const r of sorted) {
    const key = r.metric_id || r.question || r.case_id;
    if (!metricGroupsMap.has(key)) metricGroupsMap.set(key, []);
    metricGroupsMap.get(key).push(r);
  }
  const metricGroups = Array.from(metricGroupsMap.values());

  // Group shared query errors (2+ cases sharing the same error)
  const errMap = new Map();
  for (const r of filtered) {
    if (r.verdict !== "ERROR") continue;
    const sig = errorSignature(r.reason);
    if (!sig) continue;
    if (!errMap.has(sig)) errMap.set(sig, []);
    errMap.get(sig).push(r);
  }
  const sharedErrors = Array.from(errMap.entries()).filter(([, list]) => list.length >= 2);

  const totalPages = Math.max(1, Math.ceil(metricGroups.length / PAGE_SIZE));
  const safePage = Math.min(page, totalPages - 1);
  const visibleGroups = metricGroups.slice(safePage * PAGE_SIZE, (safePage + 1) * PAGE_SIZE);

  return (
    <div className="space-y-2.5">
      {sharedErrors.length > 0 && (
        <div className="rounded border border-amber-500/30 bg-amber-950/20 divide-y divide-amber-500/20 text-xs">
          {sharedErrors.map(([sig, list]) => {
            const isOpen = openErrorKey === sig;
            return (
              <div key={sig} className="px-3 py-2 space-y-1">
                <button
                  type="button"
                  onClick={() => setOpenErrorKey(isOpen ? null : sig)}
                  className="text-left text-amber-200 hover:text-amber-100 font-medium"
                >
                  {isOpen ? "▾" : "▸"} {list.length} cases failed with <span className="font-mono text-[11px]">{sig}</span>
                </button>
                {isOpen && (
                  <div className="pl-4 text-[11px] font-mono text-slate-300 space-y-0.5">
                    {list.map((item) => (
                      <div key={item.case_id}>{item.metric_id} — {item.question}</div>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      <div className="divide-y divide-slate-800 border border-slate-800 rounded">
        {visibleGroups.map((group) => (
          <BiTruthResultRow key={group[0].case_id} result={group[0]} earlierRuns={group.slice(1)} />
        ))}
      </div>

      {totalPages > 1 && (
        <div className="flex items-center justify-between text-[11px] text-slate-400">
          <span>
            Showing {safePage * PAGE_SIZE + 1}–{Math.min((safePage + 1) * PAGE_SIZE, metricGroups.length)} of {metricGroups.length} metric(s)
          </span>
          <div className="flex gap-1.5">
            <button
              type="button"
              disabled={safePage === 0}
              onClick={() => setPage(safePage - 1)}
              className="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 disabled:opacity-40 text-slate-200"
            >
              Prev
            </button>
            <button
              type="button"
              disabled={safePage >= totalPages - 1}
              onClick={() => setPage(safePage + 1)}
              className="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 disabled:opacity-40 text-slate-200"
            >
              Next
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
