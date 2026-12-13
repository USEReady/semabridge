import React, { useState } from "react";
import DriftFindingDetail from "./DriftFindingDetail";

export default function DriftFindingsList({ events = [], onResolve, onAcknowledge, onReviewFinding }) {
  const [expandedId, setExpandedId] = useState(null);

  if (events.length === 0) {
    return <div className="text-xs text-slate-400 py-4">No drift events recorded yet.</div>;
  }

  return (
    <div className="divide-y divide-slate-800">
      {events.map((ev) => {
        const isOpen = expandedId === ev.event_id;
        return (
          <div key={ev.event_id} className="py-3 space-y-2 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <button
                type="button"
                onClick={() => setExpandedId(isOpen ? null : ev.event_id)}
                className="text-left flex items-center gap-2 hover:text-cyan-300"
              >
                <span className="font-mono text-[10px] px-1.5 py-0.5 rounded bg-slate-800 text-slate-300">
                  {ev.severity?.toUpperCase()}
                </span>
                <span className="font-mono text-slate-400">{ev.direction}</span>
                <span className="text-slate-200">{ev.summary}</span>
              </button>
              <div className="flex items-center gap-2 shrink-0">
                <span className="text-[11px] text-slate-500">
                  {ev.created_at ? new Date(ev.created_at).toLocaleString() : ""}
                </span>
                {ev.resolved ? (
                  <span className="px-2 py-0.5 rounded bg-emerald-950/60 border border-emerald-700/50 text-[11px] text-emerald-300">
                    Acknowledged
                  </span>
                ) : (
                  <>
                    {onAcknowledge && (
                      <button
                        type="button"
                        onClick={() => onAcknowledge(ev.event_id)}
                        className="px-2 py-0.5 rounded bg-cyan-900/50 hover:bg-cyan-800/60 border border-cyan-700/50 text-[11px] text-cyan-200"
                      >
                        Acknowledge
                      </button>
                    )}
                    {onResolve && (
                      <button
                        type="button"
                        onClick={() => onResolve(ev.event_id)}
                        className="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-[11px] text-slate-200"
                      >
                        Mark Resolved
                      </button>
                    )}
                  </>
                )}
              </div>
            </div>
            {isOpen && <DriftFindingDetail event={ev} onReviewFinding={onReviewFinding} />}
          </div>
        );
      })}
    </div>
  );
}
