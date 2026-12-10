import React, { useState } from "react";
import { categoryCounts } from "./driftCountFormatters";
import DriftFindingDetail from "./DriftFindingDetail";

export default function DriftFindingsTable({ events = [], onReviewFinding }) {
  const [expandedId, setExpandedId] = useState(null);
  if (events.length === 0) return null;
  return (
    <div className="overflow-x-auto rounded border border-slate-800 text-xs">
      <table className="w-full text-left">
        <thead className="bg-slate-900/80 text-[10px] uppercase text-slate-400">
          <tr>
            <th className="px-3 py-2">Where / Direction</th>
            <th className="px-3 py-2">Severity</th>
            <th className="px-3 py-2">Metrics</th>
            <th className="px-3 py-2">Tables</th>
            <th className="px-3 py-2">Joins</th>
            <th className="px-3 py-2">Additions</th>
            <th className="px-3 py-2">First Seen</th>
            <th className="px-3 py-2">Last Seen</th>
            <th className="px-3 py-2">Status</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-800/70">
          {events.map((ev) => {
            const c = categoryCounts(ev);
            const stateLabel = ev.state || (ev.resolved ? "resolved" : "pending");
            const firstSeen = ev.first_seen_at || ev.created_at;
            const lastSeen = ev.last_seen_at || ev.created_at;
            const isOpen = expandedId === ev.event_id;
            return (
              <React.Fragment key={ev.event_id}>
                <tr
                  onClick={() => setExpandedId(isOpen ? null : ev.event_id)}
                  className="hover:bg-slate-900/40 cursor-pointer"
                >
                  <td className="px-3 py-2 font-mono text-slate-300">
                    <span className="mr-1.5 text-cyan-400">{isOpen ? "▾" : "▸"}</span>
                    {ev.direction}
                  </td>
                  <td className="px-3 py-2 font-mono text-slate-200">{ev.severity}</td>
                  <td className="px-3 py-2 font-mono text-amber-300">{c.changedMetrics + c.removedMetrics}</td>
                  <td className="px-3 py-2 font-mono text-cyan-300">{c.changedTables + c.removedTables}</td>
                  <td className="px-3 py-2 font-mono text-purple-300">{c.changedJoins + (c.removedJoins || 0)}</td>
                  <td className="px-3 py-2 font-mono text-emerald-300">{c.additions || 0}</td>
                  <td className="px-3 py-2 text-slate-400">{firstSeen ? new Date(firstSeen).toLocaleString() : "—"}</td>
                  <td className="px-3 py-2 text-slate-400">{lastSeen ? new Date(lastSeen).toLocaleString() : "—"}</td>
                  <td className="px-3 py-2 font-mono text-slate-300">{stateLabel}</td>
                </tr>
                {isOpen && (
                  <tr>
                    <td colSpan={9} className="px-4 py-3 bg-slate-950/60">
                      <DriftFindingDetail event={ev} onReviewFinding={onReviewFinding} />
                    </td>
                  </tr>
                )}
              </React.Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
