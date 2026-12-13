import React from "react";
import { CheckCircle2, AlertTriangle, MinusCircle, HelpCircle } from "lucide-react";
import { dimensionVerdicts } from "../../lib/parityFormat";

const BADGE = "inline-flex items-center gap-1 px-2 py-0.5 rounded text-[10px] font-semibold";

function DimensionSummary({ verdict }) {
  const rows = dimensionVerdicts(verdict);
  if (rows.length === 0) return null;
  const matched = rows.filter((r) => r.status === "match" || r.status === "empty_both").length;
  const diffs = rows.filter((r) => r.status !== "match" && r.status !== "empty_both");
  return (
    <span
      className="text-[10px] font-mono text-slate-400"
      title={diffs.map((r) => `${r.key}: ${r.status}`).join("\n") || undefined}
    >
      {matched}/{rows.length} dimension rows match
    </span>
  );
}

/** Verdict badge for one parity check; unknown statuses render as a neutral label. */
export function ParityVerdictBadge({ verdict, loading }) {
  if (loading) {
    return <span className="px-2 py-0.5 rounded bg-slate-800 text-slate-400 text-[10px] font-mono">comparing…</span>;
  }
  if (!verdict?.status) return null;
  let badge;
  switch (verdict.status) {
    case "match":
      badge = (
        <span className={`${BADGE} bg-emerald-500/15 border border-emerald-500/35 text-emerald-300`}>
          <CheckCircle2 className="w-3 h-3" aria-hidden="true" />
          MATCH
        </span>
      );
      break;
    case "diff":
      badge = (
        <span className={`${BADGE} font-mono bg-rose-500/15 border border-rose-500/35 text-rose-300`}>
          <AlertTriangle className="w-3 h-3" aria-hidden="true" />
          DIFF ({verdict.pct_diff !== undefined ? `${verdict.pct_diff}%` : "≠"})
        </span>
      );
      break;
    case "empty_target":
      badge = (
        <span className={`${BADGE} bg-amber-500/15 border border-amber-500/35 text-amber-300`}>
          <MinusCircle className="w-3 h-3" aria-hidden="true" />
          Target Empty (NULL)
        </span>
      );
      break;
    case "zero_target":
      badge = (
        <span
          className={`${BADGE} bg-amber-500/15 border border-amber-500/35 text-amber-300`}
          title="Source has data while target returned 0; check if the target column is NULL or empty."
        >
          <MinusCircle className="w-3 h-3" aria-hidden="true" />
          Target 0 (Check Empty Column)
        </span>
      );
      break;
    case "empty_both":
      badge = (
        <span
          className={`${BADGE} bg-slate-700/40 border border-slate-600 text-slate-300`}
          title="Both source and target returned no value; parity cannot be proven."
        >
          <MinusCircle className="w-3 h-3" aria-hidden="true" />
          Both Empty (unproven)
        </span>
      );
      break;
    default:
      badge = (
        <span className={`${BADGE} bg-slate-800 border border-slate-700 text-slate-400`}>
          <HelpCircle className="w-3 h-3" aria-hidden="true" />
          {String(verdict.status).replace(/_/g, " ")}
        </span>
      );
  }
  return (
    <span className="inline-flex items-center gap-2">
      {badge}
      <DimensionSummary verdict={verdict} />
    </span>
  );
}
