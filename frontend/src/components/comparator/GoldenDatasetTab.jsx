import React, { useEffect, useState } from "react";
import { api } from "../../lib/api";
import { formatNum, verdictBadgeClass } from "./comparatorUtils";

export default function GoldenDatasetTab({ activeProjectId, ontology }) {
  const [metricId, setMetricId] = useState("");
  const [dimensionKey, setDimensionKey] = useState("");
  const [rawContent, setRawContent] = useState("");
  const [datasets, setDatasets] = useState([]);
  const [selectedId, setSelectedId] = useState("");
  const [compareResult, setCompareResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const loadDatasets = async () => {
    if (!activeProjectId) return;
    try {
      const list = await api.listGoldenDatasets(activeProjectId);
      setDatasets(list);
      if (list.length > 0 && !selectedId) setSelectedId(list[0].dataset_id);
    } catch (err) {
      setError(err.message);
    }
  };

  useEffect(() => {
    if (!activeProjectId) return;
    let cancelled = false;
    api.listGoldenDatasets(activeProjectId).then(
      (list) => {
        if (cancelled) return;
        setDatasets(list);
        setCompareResult(null);
        setError("");
        setSelectedId(list.length > 0 ? list[0].dataset_id : "");
      },
      (err) => {
        if (!cancelled) setError(err.message);
      }
    );
    return () => {
      cancelled = true;
    };
  }, [activeProjectId]);

  const handleCapture = async () => {
    if (!activeProjectId || !metricId) return;
    setBusy(true);
    setError("");
    try {
      const created = await api.captureGoldenDataset(activeProjectId, {
        metric_id: metricId,
        dimension_key: dimensionKey,
        raw_content: rawContent,
      });
      await loadDatasets();
      setSelectedId(created.dataset_id);
      setRawContent("");
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const handleCompare = async () => {
    if (!activeProjectId || !selectedId) return;
    setBusy(true);
    setError("");
    try {
      const res = await api.compareGoldenDataset(activeProjectId, { dataset_id: selectedId });
      setCompareResult(res);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-3 text-xs">
      <div className="flex flex-wrap gap-2">
        <select
          value={metricId}
          onChange={(e) => setMetricId(e.target.value)}
          className="rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-slate-100"
        >
          <option value="">Select metric...</option>
          {(ontology?.metrics || []).map((m) => (
            <option key={m.metric_id} value={m.metric_id}>
              {m.name}
            </option>
          ))}
        </select>
        <select
          value={dimensionKey}
          onChange={(e) => setDimensionKey(e.target.value)}
          className="rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-slate-100"
        >
          <option value="">Overall (unpartitioned)</option>
          {(ontology?.tables || []).flatMap((t) =>
            (t.columns || []).map((c) => (
              <option key={`${t.table_id}.${c.column_id}`} value={`${t.table_id}.${c.name}`}>
                {t.name}.{c.name}
              </option>
            ))
          )}
        </select>
        <button
          type="button"
          disabled={busy || !metricId}
          onClick={handleCapture}
          className="px-3 py-1.5 rounded bg-cyan-500 text-slate-950 font-semibold disabled:opacity-50"
        >
          {rawContent.trim() ? "Pin Uploaded Baseline" : "Capture Live Baseline"}
        </button>
      </div>

      <textarea
        rows={3}
        value={rawContent}
        onChange={(e) => setRawContent(e.target.value)}
        placeholder="Optional CSV/TSV/JSON baseline (leave empty to capture live from deployed view)..."
        className="w-full rounded bg-slate-950 border border-slate-800 px-2.5 py-1.5 font-mono text-[11px] text-slate-200"
      />

      {error && <div className="text-rose-300">{error}</div>}

      <div className="flex flex-wrap items-center gap-2">
        <select
          value={selectedId}
          onChange={(e) => setSelectedId(e.target.value)}
          className="flex-1 rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-slate-100"
        >
          <option value="">Select pinned golden dataset...</option>
          {datasets.map((d) => (
            <option key={d.dataset_id} value={d.dataset_id}>
              {d.name} (v{d.version} · {d.total_rows} rows · {String(d.snapshot_hash).slice(0, 8)})
            </option>
          ))}
        </select>
        <button
          type="button"
          disabled={busy || !selectedId}
          onClick={handleCompare}
          className="px-3 py-1.5 rounded bg-emerald-600 hover:bg-emerald-500 text-white font-semibold disabled:opacity-50"
        >
          Compare Against Live
        </button>
      </div>

      {compareResult && (
        <div className="rounded border border-slate-800 bg-slate-950/60 p-3 space-y-2">
          <div className="flex items-center justify-between">
            <span className="font-semibold text-slate-200">
              v{compareResult.pinned_version} · Matched {compareResult.matched_rows} / Mismatched{" "}
              {compareResult.mismatched_rows}
            </span>
            <span className={`px-2 py-0.5 rounded text-[10px] font-semibold ${verdictBadgeClass(compareResult.verdict)}`}>
              {compareResult.verdict}
            </span>
          </div>
          {compareResult.reason && <div className="text-slate-400">{compareResult.reason}</div>}
          {(compareResult.row_results || []).slice(0, 20).map((r, i) => (
            <div key={i} className="flex items-center justify-between font-mono text-[11px] border-t border-slate-800/70 pt-1">
              <span className="text-slate-300">{r.key}</span>
              <span className="text-slate-400">
                Exp {formatNum(r.expected)} vs Act {formatNum(r.actual)} · {r.verdict} ({r.reason})
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
