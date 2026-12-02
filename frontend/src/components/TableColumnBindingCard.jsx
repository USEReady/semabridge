import React from "react";
import { Database } from "lucide-react";

export function TableColumnBindingCard({ targetNamespace, tableBindings = [] }) {
  return (
    <details className="rounded-lg border border-slate-800 bg-slate-900/40 p-4" open>
      <summary className="cursor-pointer font-semibold text-sm text-slate-100 flex items-center gap-2">
        <Database className="w-4 h-4 text-cyan-400" />
        Target Table &amp; Column Binding Plan ({tableBindings.length} tables in {targetNamespace})
      </summary>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-2 mt-3">
        {tableBindings.map((tb) => (
          <div
            key={tb.table_id}
            className="p-2.5 rounded border border-slate-800 bg-slate-950/70 flex items-center justify-between gap-2 min-w-0"
          >
            <div className="min-w-0">
              <div className="font-medium text-slate-200 truncate">
                {tb.source_table}{" "}
                <span className="font-mono text-[10px] text-slate-400">→ {tb.target_table}</span>
              </div>
              {tb.missing_columns?.length > 0 && tb.action !== "missing_table" && (
                <div className="text-[10px] font-mono text-amber-300 truncate">
                  Missing cols: {tb.missing_columns.join(", ")}
                </div>
              )}
            </div>
            <span
              className={`px-2 py-0.5 rounded font-mono text-[10px] shrink-0 ${
                tb.action === "bound_exact"
                  ? "bg-emerald-500/15 text-emerald-300"
                  : tb.action === "bound_partial" || tb.action === "missing_table"
                  ? "bg-amber-500/15 text-amber-300"
                  : "bg-slate-800 text-slate-300"
              }`}
            >
              {tb.action === "bound_exact"
                ? `${tb.matched_count}/${tb.total_columns} COLS MATCHED`
                : tb.action === "bound_partial"
                ? `${tb.matched_count}/${tb.total_columns} MATCHED`
                : tb.action === "missing_table"
                ? "TABLE NOT IN TARGET"
                : `${tb.total_columns} COLS PLANNED`}
            </span>
          </div>
        ))}
      </div>
    </details>
  );
}

