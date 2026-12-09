import React from "react";
import DriftCategorySummary from "./DriftCategorySummary";
import FormattedDiffText from "./FormattedDiffText";

export default function DriftFindingDetail({ event, onReviewFinding }) {
  if (!event) return null;
  const d = event.details || {};
  const grouped = event.grouped_findings || {};
  const groupKeys = Object.keys(grouped);
  return (
    <div className="space-y-2 pt-2 border-t border-slate-800/80 text-xs">
      <DriftCategorySummary event={event} />
      <FormattedDiffText title="Changed Metrics" items={d.dirty_metrics} tone="amber" />
      <FormattedDiffText title="Removed Metrics" items={d.removed_metrics} tone="rose" />
      <FormattedDiffText title="Changed Tables" items={d.changed_tables} tone="amber" />
      <FormattedDiffText title="Removed Tables" items={d.removed_tables} tone="rose" />
      <FormattedDiffText title="Altered Joins" items={d.changed_joins} tone="purple" />
      {groupKeys.length > 0 && (
        <div className="space-y-1.5 pt-1">
          {groupKeys.map((gk) => (
            <div key={gk} className="rounded bg-slate-950/60 border border-slate-800/80 p-2 space-y-1">
              <div className="font-mono text-[10px] text-slate-400">
                {gk} ({grouped[gk].length})
              </div>
              {grouped[gk].map((f) => (
                <div key={f.finding_id} className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                  <span className="font-mono text-slate-200">
                    {f.object_id} <span className="text-slate-400">[{f.state}]</span>
                  </span>
                  {onReviewFinding && (
                    <div className="flex items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => onReviewFinding(f.finding_id, "acknowledge")}
                        className="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-200"
                      >
                        Acknowledge
                      </button>
                      <button
                        type="button"
                        onClick={() => onReviewFinding(f.finding_id, "approve_warehouse_change")}
                        className="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-200"
                      >
                        Approve warehouse change
                      </button>
                      <button
                        type="button"
                        onClick={() => onReviewFinding(f.finding_id, "ignore")}
                        className="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-200"
                      >
                        Ignore
                      </button>
                    </div>
                  )}
                </div>
              ))}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
