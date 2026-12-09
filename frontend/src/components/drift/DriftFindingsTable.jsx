import React from "react";
import { categoryCounts } from "./driftCountFormatters";

export default function DriftFindingsTable({ events = [] }) {
  if (events.length === 0) return null;
  return (
    <div className="overflow-x-auto rounded border border-slate-800 text-xs">
      <table className="w-full text-left">
        <thead className="bg-slate-900/80 text-[10px] uppercase text-slate-400">
          <tr>
            <th className="px-3 py-2">Direction</th>
            <th className="px-3 py-2">Severity</th>
            <th className="px-3 py-2">Metrics</th>
            <th className="px-3 py-2">Tables</th>
            <th className="px-3 py-2">Joins</th>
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
            return (
              <tr key={ev.event_id} className="hover:bg-slate-900/40">
                <td className="px-3 py-2 font-mono text-slate-300">{ev.direction}</td>
                <td className="px-3 py-2 font-mono text-slate-200">{ev.severity}</td>
                <td className="px-3 py-2 font-mono text-amber-300">{c.changedMetrics + c.removedMetrics}</td>
                <td className="px-3 py-2 font-mono text-cyan-300">{c.changedTables + c.removedTables}</td>
                <td className="px-3 py-2 font-mono text-purple-300">{c.changedJoins}</td>
                <td className="px-3 py-2 text-slate-400">{firstSeen ? new Date(firstSeen).toLocaleString() : "—"}</td>
                <td className="px-3 py-2 text-slate-400">{lastSeen ? new Date(lastSeen).toLocaleString() : "—"}</td>
                <td className="px-3 py-2 font-mono text-slate-300">{stateLabel}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
