import React, { useEffect, useState } from "react";
import { api } from "../../lib/api";

export default function AIImpactModal({ open, activeProjectId, onClose }) {
  const [metrics, setMetrics] = useState([]);
  const [metricId, setMetricId] = useState("");
  const [newDesc, setNewDesc] = useState("");
  const [questions, setQuestions] = useState("");
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open || !activeProjectId) return;
    let cancelled = false;
    api.getOntology(activeProjectId).then(
      (ont) => {
        if (cancelled) return;
        setResult(null);
        setError("");
        setMetrics(ont?.metrics || []);
      },
      () => {
        if (!cancelled) setMetrics([]);
      }
    );
    return () => {
      cancelled = true;
    };
  }, [open, activeProjectId]);

  if (!open) return null;

  const runSimulation = async () => {
    if (!activeProjectId || !metricId) return;
    setBusy(true);
    setError("");
    try {
      const sample_questions = questions
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean);
      const res = await api.simulateAiImpact({
        project_id: activeProjectId,
        metric_id: metricId,
        new_description: newDesc,
        sample_questions,
      });
      setResult(res);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/70 flex items-center justify-center p-4">
      <div className="w-full max-w-lg rounded-lg border border-slate-700 bg-slate-900 p-4 space-y-3 text-xs">
        <div className="flex items-center justify-between border-b border-slate-800 pb-2">
          <h3 className="font-semibold text-slate-100 text-sm">Simulate AI Description Impact</h3>
          <button type="button" onClick={onClose} className="px-2 py-0.5 rounded bg-slate-800 text-slate-300">
            Close
          </button>
        </div>

        <select value={metricId} onChange={(e) => setMetricId(e.target.value)} className="w-full rounded bg-slate-950 border border-slate-700 px-2.5 py-1.5 text-slate-100">
          <option value="">Select metric...</option>
          {metrics.map((m) => (
            <option key={m.metric_id} value={m.metric_id}>{m.name} ({m.metric_id})</option>
          ))}
        </select>
        <textarea rows={2} value={newDesc} onChange={(e) => setNewDesc(e.target.value)} placeholder="Proposed new business description..." className="w-full rounded bg-slate-950 border border-slate-700 px-2.5 py-1.5 text-slate-100" />
        <textarea rows={2} value={questions} onChange={(e) => setQuestions(e.target.value)} placeholder="Optional sample NL questions (one per line)..." className="w-full rounded bg-slate-950 border border-slate-700 px-2.5 py-1.5 text-slate-100" />

        {error && <div className="text-rose-300">{error}</div>}

        <div className="flex justify-end">
          <button type="button" disabled={busy || !metricId} onClick={runSimulation} className="px-3.5 py-1.5 rounded bg-cyan-500 text-slate-950 font-semibold disabled:opacity-50">
            {busy ? "Evaluating..." : "Evaluate AI Impact"}
          </button>
        </div>

        {result && (
          <div className="rounded border border-slate-800 bg-slate-950/70 p-3 space-y-1 font-mono text-[11px]">
            <div className="text-cyan-300">Diff Kind: {result.description_diff?.kind}</div>
            {result.risk_level && <div className="text-amber-300">Risk: {result.risk_level}</div>}
            {result.summary && <div className="text-slate-300">{result.summary}</div>}
          </div>
        )}
      </div>
    </div>
  );
}
