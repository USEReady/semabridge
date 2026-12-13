import React, { useState } from "react";
import { api } from "../lib/api";
import { BlastRadiusGraph } from "./BlastRadiusGraph";

export function BlastRadiusPanel({ activeProjectId, ontology }) {
  const [blastType, setBlastType] = useState("column");
  const [blastTarget, setBlastTarget] = useState("");
  const [blastTableId, setBlastTableId] = useState("");
  const [blastReport, setBlastReport] = useState(null);
  const [blastError, setBlastError] = useState("");

  const handleBlast = async () => {
    if (!activeProjectId || !blastTarget.trim()) return;
    setBlastError("");
    try {
      const res = await api.runBlastRadius({
        project_id: activeProjectId,
        object_type: blastType,
        target_id: blastTarget.trim(),
        table_id: blastType === "column" && blastTableId ? blastTableId : null,
      });
      setBlastReport(res);
    } catch (err) {
      setBlastError(err?.message || String(err));
    }
  };

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4">
      {blastError && <div role="alert" className="p-2.5 rounded bg-rose-950/50 border border-rose-600/40 text-xs text-rose-200">{blastError}</div>}
      <div className="flex flex-wrap gap-2">
        <select aria-label="Blast radius object type"
          value={blastType}
          onChange={(e) => {
            setBlastType(e.target.value);
            setBlastTarget("");
            setBlastTableId("");
          }}
          className="rounded-md bg-slate-900 border border-slate-700 px-3 py-2 text-xs text-slate-100"
        >
          <option value="column">Column</option>
          <option value="table">Table</option>
          <option value="metric">Metric</option>
        </select>

        {ontology?.synced ? (
          <select aria-label="Blast radius target"
            value={
              blastType === "column" && blastTableId
                ? `${blastTableId}::${blastTarget}`
                : blastTarget
            }
            onChange={(e) => {
              const val = e.target.value;
              if (blastType === "column" && val.includes("::")) {
                const [tId, cId] = val.split("::");
                setBlastTableId(tId);
                setBlastTarget(cId);
              } else {
                setBlastTableId("");
                setBlastTarget(val);
              }
            }}
            className="flex-1 rounded-md bg-slate-900 border border-slate-700 px-3 py-2 text-xs font-mono text-slate-100"
          >
            <option value="">— Select {blastType} from synced SIR model —</option>
            {blastType === "column" &&
              (ontology.tables || []).flatMap((t) =>
                (t.columns || []).map((c) => (
                  <option
                    key={`${t.table_id}::${c.column_id}`}
                    value={`${t.table_id}::${c.column_id}`}
                  >
                    {t.name}.{c.name} ({c.data_type})
                  </option>
                ))
              )}
            {blastType === "table" &&
              (ontology.tables || []).map((t) => (
                <option key={t.table_id} value={t.table_id}>
                  {t.name} ({t.column_count} cols)
                </option>
              ))}
            {blastType === "metric" &&
              (ontology.metrics || []).map((m) => (
                <option key={m.metric_id} value={m.metric_id}>
                  {m.name} ({m.kind})
                </option>
              ))}
          </select>
        ) : (
          <input aria-label="Blast radius target"
            type="text"
            value={blastTarget}
            onChange={(e) => setBlastTarget(e.target.value)}
            placeholder="Sync project once to load dropdown, or enter ID manually..."
            className="flex-1 rounded-md bg-slate-900 border border-slate-700 px-3 py-2 text-xs font-mono text-slate-100"
          />
        )}

        <button
          type="button"
          onClick={handleBlast}
          className="px-4 py-2 rounded-md bg-amber-500 hover:bg-amber-400 text-slate-950 text-xs font-semibold"
        >
          Simulate Impact
        </button>
      </div>

      {blastReport && (
        <div className="space-y-2">
          <div className="text-xs font-semibold">
            Severity:{" "}
            <span className="uppercase text-amber-300 font-mono">{blastReport.severity}</span> (
            {blastReport.impacted_consumers.length} downstream consumers)
          </div>
          <BlastRadiusGraph targetObject={blastReport.target_object} edges={blastReport.edges} />
          <div className="divide-y divide-slate-800 border border-slate-800 rounded text-xs">
            {blastReport.impacted_consumers.map((c, idx) => (
              <div key={idx} className="p-2.5 flex items-center justify-between">
                <div>
                  <span className="font-medium text-slate-100">{c.name}</span>
                  <div className="text-[11px] text-slate-400">{c.detail}</div>
                </div>
                <span className="px-2 py-0.5 rounded bg-slate-800 font-mono text-[10px] text-cyan-300">
                  {c.consumer_type} · {c.impact_level}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

