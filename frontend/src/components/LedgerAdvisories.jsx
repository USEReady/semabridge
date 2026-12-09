import React from "react";
import { AlertTriangle } from "lucide-react";

/** Non-blocking caveats on metrics that still deploy (e.g. CALCULATE filter vs report slicer). */
export function LedgerAdvisories({ advisories }) {
  if (!advisories || advisories.length === 0) return null;
  return (
    <section
      aria-label="Semantic advisories"
      className="text-xs space-y-1.5 p-3 rounded border border-amber-700/50 bg-amber-950/20"
    >
      <div className="flex items-center gap-1.5 font-semibold text-amber-200">
        <AlertTriangle className="w-3.5 h-3.5" aria-hidden="true" />
        Review before relying on these metrics ({advisories.length})
      </div>
      <ul className="space-y-1 font-mono text-[11px] text-slate-300">
        {advisories.map((a) => (
          <li key={`${a.code}:${a.object_id}:${a.column}`}>
            <span className="text-amber-300">{a.source_name || a.object_id}</span>
            {a.column ? <span className="text-slate-500"> · {a.column}</span> : null}: {a.detail}
          </li>
        ))}
      </ul>
    </section>
  );
}
