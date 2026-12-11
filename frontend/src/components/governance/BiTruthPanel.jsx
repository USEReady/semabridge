import React, { useState } from "react";
import { Zap } from "lucide-react";
import { api } from "../../lib/api";

/**
 * BI-Truth suite: expected numbers come only from the live source BI or from an editor.
 * Cases without a real source number are listed as "needs source value" and never scored.
 */
export function BiTruthPanel({ activeProjectId }) {
  const [evaluation, setEvaluation] = useState(null);
  const [message, setMessage] = useState("");
  const [drafts, setDrafts] = useState({});

  const evaluate = async () => {
    const res = await api.evaluateBiTruth(activeProjectId);
    setEvaluation(res);
    if (res.message) setMessage(res.message);
  };

  const run = async (regenerate) => {
    if (!activeProjectId) return;
    setMessage("");
    try {
      if (regenerate) {
        const gen = await api.generateBiTruth(activeProjectId);
        if (gen.message) setMessage(gen.message);
      }
      await evaluate();
    } catch (err) {
      setMessage(err.message);
    }
  };

  const saveValue = async (caseId) => {
    const value = Number(drafts[caseId]);
    if (!Number.isFinite(value)) return;
    try {
      await api.setBiTruthSourceValue(activeProjectId, caseId, value);
      await evaluate();
    } catch (err) {
      setMessage(err.message);
    }
  };

  const verdict = (r) =>
    r.passed === null || r.passed === undefined ? (
      <b className="text-slate-400">UNCHECKED</b>
    ) : (
      <b className={r.passed ? "text-emerald-400" : "text-rose-400"}>{r.passed ? "MATCH" : "DIFF"}</b>
    );

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-sm font-semibold text-slate-100">Stored-Baseline BI-Truth Benchmark</h2>
          <p className="text-xs text-slate-400">
            Expected numbers are read live from the source BI or entered by an editor, then compared with the live
            target. Synthetic test values are never treated as truth.
          </p>
        </div>
        <button
          type="button"
          onClick={() => run(true)}
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-md bg-cyan-500 text-slate-950 text-xs font-semibold"
        >
          <Zap className="w-3.5 h-3.5" />
          Generate &amp; Evaluate Suite
        </button>
      </div>
      {message && <div role="status" className="text-xs text-amber-300">{message}</div>}
      {evaluation && (
        <div className="space-y-2">
          <div className="text-xs font-mono text-emerald-300">
            {evaluation.accuracy_pct === null
              ? `No live comparisons yet (${evaluation.total_cases} approved case(s)).`
              : `Accuracy: ${evaluation.accuracy_pct}% (${evaluation.passed_cases}/${evaluation.checked_cases} checked)`}
          </div>
          <div className="divide-y divide-slate-800 border border-slate-800 rounded text-xs">
            {evaluation.results.map((r) => (
              <div key={r.case_id} className="p-2.5 flex items-center justify-between">
                <span>{r.question}</span>
                <span className="font-mono text-[11px] text-slate-300">
                  BI={r.expected_source_value} ({r.source_value_origin === "editor" ? `entered by ${r.source_value_entered_by}` : "live source"})
                  {" "}vs Target={r.target_value ?? "—"} · {verdict(r)}
                  {r.self_certified && (
                    <span className="ml-1.5 text-amber-300" title="Entered by the same user who deployed">
                      self-certified
                    </span>
                  )}
                </span>
              </div>
            ))}
          </div>
          {(evaluation.needs_source_value || []).length > 0 && (
            <div className="space-y-1.5">
              <div className="text-xs text-amber-300">Needs a real source value (excluded from pass/fail):</div>
              {evaluation.needs_source_value.map((c) => (
                <div key={c.case_id} className="flex items-center justify-between gap-2 text-xs">
                  <span>{c.question}</span>
                  <span className="flex items-center gap-1.5">
                    <input
                      aria-label={`Source value for ${c.question}`}
                      type="number"
                      step="any"
                      value={drafts[c.case_id] ?? ""}
                      onChange={(e) => setDrafts({ ...drafts, [c.case_id]: e.target.value })}
                      className="w-32 rounded bg-slate-950 border border-slate-700 px-2 py-1 font-mono"
                    />
                    <button
                      type="button"
                      onClick={() => saveValue(c.case_id)}
                      className="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-cyan-300"
                    >
                      Approve
                    </button>
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
