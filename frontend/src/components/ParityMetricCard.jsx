import React from "react";
import { Award } from "lucide-react";
import { formatParityValue } from "../lib/parityFormat";
import { ParityVerdictBadge } from "./parity/ParityVerdictBadge";

/**
 * Renders a single Metric Comparator row with side-by-side Source BI vs Target Warehouse
 * live outcomes, parity verdict badge, and both queries. Batch-level errors (`_batch`)
 * are rendered once by the list, not on every card.
 */
export function ParityMetricCard({ check, live, liveLoading, onPromoteCanonical }) {
  const mid = check.metric_id;
  const hasSrc = Boolean(live?.source_values && mid in live.source_values);
  const hasTgt = Boolean(live?.values && mid in live.values);
  const srcVal = hasSrc ? live.source_values[mid] : undefined;
  const tgtVal = hasTgt ? live.values[mid] : undefined;
  const srcErr = live?.source_errors?.[mid];
  const tgtErr = live?.errors?.[mid];
  const verdict = live?.verdicts?.[mid];
  const canPromote = !liveLoading && verdict?.status === "match";

  const handlePromote = () => {
    const ok = window.confirm(
      `Mark '${check.source_name}' as the canonical enterprise KPI? Other projects will be compared against this definition.`
    );
    if (ok) onPromoteCanonical(mid);
  };

  const renderOutcome = (hasVal, val, err, sideStatus, emptyHint) => {
    if (liveLoading) return <span className="text-slate-500">Running query…</span>;
    if (err) {
      return (
        <span title={err} className="text-rose-300 break-words">
          Error: {err}
        </span>
      );
    }
    if (hasVal) {
      return (
        <span className={`font-semibold text-sm ${val === null || val === undefined ? "text-amber-300" : "text-emerald-300"}`}>
          {formatParityValue(val)}
        </span>
      );
    }
    if (sideStatus === "unsupported") {
      return <span className="text-slate-500">{emptyHint}</span>;
    }
    if (sideStatus === "offline") {
      return <span className="text-slate-500">Offline (connect account credentials)</span>;
    }
    return <span className="text-slate-500">—</span>;
  };

  return (
    <div className="p-3.5 rounded-lg border border-slate-800 bg-slate-900/40 space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2.5">
          <span className="text-xs font-semibold text-slate-100">{check.source_name}</span>
          <ParityVerdictBadge verdict={verdict} loading={liveLoading} />
        </div>
        <button
          type="button"
          onClick={handlePromote}
          disabled={!canPromote}
          title={canPromote ? undefined : "Only metrics with a MATCH parity verdict can be marked canonical."}
          className="inline-flex items-center gap-1 text-[11px] text-amber-300 hover:underline disabled:opacity-40 disabled:no-underline disabled:cursor-not-allowed"
        >
          <Award className="w-3 h-3" aria-hidden="true" />
          Mark Canonical Enterprise KPI
        </button>
      </div>
      {!liveLoading && verdict?.reason && (
        <div className="text-[11px] font-mono text-slate-400">{verdict.reason}</div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-[11px] font-mono">
        <div className="min-w-0 p-2.5 rounded bg-slate-950 border border-slate-800 space-y-2">
          <div className="flex items-center justify-between gap-2 border-b border-slate-800/80 pb-1.5">
            <span className="text-[10px] uppercase tracking-wider text-slate-400 font-sans font-semibold">
              Source BI Result
            </span>
            {renderOutcome(
              hasSrc,
              srcVal,
              srcErr,
              live?.source_status,
              "Local file (connect Fabric for live DAX)"
            )}
          </div>
          <div className="text-slate-300 whitespace-pre-wrap break-all">{check.source_query}</div>
        </div>

        <div className="min-w-0 p-2.5 rounded bg-slate-950 border border-slate-800 space-y-2">
          <div className="flex items-center justify-between gap-2 border-b border-slate-800/80 pb-1.5">
            <span className="text-[10px] uppercase tracking-wider text-cyan-400 font-sans font-semibold">
              Target Result ({check.target_kind})
            </span>
            {renderOutcome(
              hasTgt,
              tgtVal,
              tgtErr,
              live?.status,
              "Warehouse query unavailable"
            )}
          </div>
          <div className="text-cyan-300 whitespace-pre-wrap break-all">{check.target_query}</div>
        </div>
      </div>
    </div>
  );
}

