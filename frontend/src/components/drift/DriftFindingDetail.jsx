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
      <FormattedDiffText title="Added Metrics" items={d.added_metrics} tone="cyan" />
      <FormattedDiffText title="Removed Metrics" items={d.removed_metrics} tone="rose" />
      <FormattedDiffText title="Changed Tables" items={d.changed_tables} tone="amber" />
      <FormattedDiffText title="Added Tables" items={d.added_tables} tone="cyan" />
      <FormattedDiffText title="Removed Tables" items={d.removed_tables} tone="rose" />
      <FormattedDiffText title="Added Dimensions / Facts" items={d.added_columns} tone="cyan" />
      <FormattedDiffText title="Altered Joins" items={d.changed_joins} tone="purple" />
      <FormattedDiffText title="Added Joins" items={d.added_joins} tone="cyan" />
      <FormattedDiffText title="Removed Joins" items={d.removed_joins} tone="rose" />
      <FormattedDiffText title="Description Drift" items={d.description_drifts} tone="amber" />
      {groupKeys.length > 0 && (
        <div className="space-y-1.5 pt-1">
          {groupKeys.map((gk) => (
            <div key={gk} className="rounded bg-slate-950/60 border border-slate-800/80 p-2 space-y-1">
              <div className="font-mono text-[10px] text-slate-400">
                {gk} ({grouped[gk].length})
              </div>
              {grouped[gk].map((f) => (
                <div key={f.finding_id} className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                  <div className="space-y-0.5">
                    <div className="flex flex-wrap items-center gap-1.5 font-mono">
                      {f.object_kind && (
                        <span className="px-1.5 py-0.5 rounded bg-slate-800 text-cyan-300 text-[10px]">
                          {f.object_kind}
                        </span>
                      )}
                      <span className="text-slate-200">{f.detail?.source_name || f.object_id}</span>
                      <span className="text-slate-400">[{f.state}]</span>
                    </div>
                    {(f.detail?.old_description !== undefined || f.detail?.new_description !== undefined) && (
                      <div className="text-[10px] font-mono text-amber-200/90">
                        {f.detail?.old_description ? `"${f.detail.old_description}"` : "(empty)"} → {f.detail?.new_description ? `"${f.detail.new_description}"` : "(empty)"}
                      </div>
                    )}
                    {f.detail?.detail && (
                      <div className="text-[10px] font-mono text-slate-400">{f.detail.detail}</div>
                    )}
                    {f.detail?.ai_impact && (
                      <div className="text-[10px] text-cyan-300 font-mono">
                        AI Impact: {f.detail.ai_impact.affected_questions ?? 0}/{f.detail.ai_impact.total_questions ?? 0} routed question(s) affected
                        {f.detail.ai_impact.description_diff?.kind ? ` · ${f.detail.ai_impact.description_diff.kind}` : ""}
                      </div>
                    )}
                  </div>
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
