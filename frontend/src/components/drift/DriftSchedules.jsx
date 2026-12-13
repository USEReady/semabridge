import React from "react";
import { Trash2, Play } from "lucide-react";

export default function DriftSchedules({ schedules = [], onDelete, onRunDue, busy = false }) {
  return (
    <div className="space-y-2 text-xs">
      <div className="flex items-center justify-between">
        <span className="font-semibold text-slate-200">Active Drift Schedules ({schedules.length})</span>
        {onRunDue && (
          <button
            type="button"
            disabled={busy}
            onClick={onRunDue}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 disabled:opacity-50"
          >
            <Play className="w-3 h-3 text-cyan-400" />
            Run Due Schedules
          </button>
        )}
      </div>
      {schedules.length === 0 ? (
        <div className="text-slate-400">No recurring drift schedules configured yet.</div>
      ) : (
        <div className="divide-y divide-slate-800 rounded border border-slate-800">
          {schedules.map((s) => (
            <div key={s.schedule_id} className="flex items-center justify-between gap-2 px-3 py-2">
              <div>
                <div className="font-mono text-slate-200">
                  {s.cron_expr} · {s.direction}
                </div>
                <div className="text-[11px] text-slate-400">
                  Last run: {s.last_run_at ? new Date(s.last_run_at).toLocaleString() : "Never (waiting for next tick)"}
                </div>
              </div>
              {onDelete && (
                <button
                  type="button"
                  onClick={() => onDelete(s.schedule_id)}
                  className="p-1 rounded hover:bg-slate-800 text-rose-400"
                  title="Delete schedule"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
