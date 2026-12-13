import React, { useState } from "react";
import { api } from "../../lib/api";

export default function SliceParityTab({ activeProjectId, ontology, onRefreshSlice }) {
  const [sliceDim, setSliceDim] = useState("");
  const [sliceData, setSliceData] = useState(null);
  const [running, setRunning] = useState(false);

  const runSlice = async () => {
    if (!activeProjectId || !sliceDim) return;
    setRunning(true);
    try {
      const res = await api.getLiveParityValues(activeProjectId, true, sliceDim);
      setSliceData(res);
      if (onRefreshSlice) onRefreshSlice(res);
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="space-y-2 text-xs">
      <div className="flex gap-2">
        <select
          value={sliceDim}
          onChange={(e) => setSliceDim(e.target.value)}
          className="flex-1 rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-slate-100"
        >
          <option value="">Select dimension (table.column)...</option>
          {(ontology?.tables || []).flatMap((t) =>
            (t.columns || []).map((c) => (
              <option key={`${t.table_id}.${c.column_id}`} value={`${t.table_id}.${c.column_id}`}>
                {t.name}.{c.name}
              </option>
            ))
          )}
        </select>
        <button
          type="button"
          disabled={running || !sliceDim}
          onClick={runSlice}
          className="px-3 py-1.5 rounded bg-cyan-500 text-slate-950 font-semibold disabled:opacity-50"
        >
          {running ? "Running..." : "Run Slice Parity"}
        </button>
      </div>
      {sliceData?.dimension_parity && (
        <div className="text-slate-300 font-mono rounded bg-slate-950/60 border border-slate-800 px-3 py-2">
          Status: {sliceData.dimension_parity.status} — {sliceData.dimension_parity.message}
        </div>
      )}
    </div>
  );
}
