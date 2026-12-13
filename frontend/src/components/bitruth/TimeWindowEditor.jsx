import React, { useState } from "react";
import { api } from "../../lib/api";

export default function TimeWindowEditor({ open, activeProjectId, ontology, onClose, onSaved }) {
  const [metricId, setMetricId] = useState("");
  const [timeWindow, setTimeWindow] = useState("QTD");
  const [expected, setExpected] = useState("");
  const [busy, setBusy] = useState(false);

  if (!open) return null;

  const save = async () => {
    if (!activeProjectId || !metricId || !expected) return;
    setBusy(true);
    try {
      const res = await api.addWindowTruthCase(activeProjectId, {
        metric_id: metricId,
        time_window: timeWindow,
        expected_source_value: Number(expected),
      });
      if (onSaved) onSaved(res);
      if (onClose) onClose();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/70 flex items-center justify-center p-4">
      <div className="w-full max-w-md rounded-lg border border-slate-700 bg-slate-900 p-4 space-y-3 text-xs">
        <h3 className="font-semibold text-slate-100 text-sm">Add Per-Window BI-Truth Case</h3>
        <select value={metricId} onChange={(e) => setMetricId(e.target.value)} className="w-full rounded bg-slate-950 border border-slate-700 px-2.5 py-1.5 text-slate-100">
          <option value="">Select metric...</option>
          {(ontology?.metrics || []).map((m) => (
            <option key={m.metric_id} value={m.metric_id}>{m.name}</option>
          ))}
        </select>
        <input value={timeWindow} onChange={(e) => setTimeWindow(e.target.value)} placeholder="Window (YTD / QTD / 2025-Q1)" className="w-full rounded bg-slate-950 border border-slate-700 px-2.5 py-1.5 text-slate-100" />
        <input type="number" value={expected} onChange={(e) => setExpected(e.target.value)} placeholder="Expected BI value" className="w-full rounded bg-slate-950 border border-slate-700 px-2.5 py-1.5 text-slate-100" />
        <div className="flex justify-end gap-2">
          <button type="button" onClick={onClose} className="px-3 py-1.5 rounded bg-slate-800 text-slate-200">Cancel</button>
          <button type="button" disabled={busy || !metricId || !expected} onClick={save} className="px-3 py-1.5 rounded bg-cyan-500 text-slate-950 font-semibold disabled:opacity-50">
            Save Window Case
          </button>
        </div>
      </div>
    </div>
  );
}
