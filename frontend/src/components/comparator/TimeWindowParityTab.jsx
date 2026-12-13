import React, { useEffect, useState } from "react";
import { api } from "../../lib/api";
import { formatNum, verdictBadgeClass } from "./comparatorUtils";

export default function TimeWindowParityTab({ activeProjectId, ontology }) {
  const [winMetric, setWinMetric] = useState("");
  const [winPeriod, setWinPeriod] = useState("QTD");
  const [winValue, setWinValue] = useState("");
  const [winMsg, setWinMsg] = useState("");
  const [cases, setCases] = useState([]);
  const [evalRes, setEvalRes] = useState(null);
  const [busy, setBusy] = useState(false);

  const loadCases = async () => {
    if (!activeProjectId) return;
    try {
      setCases(await api.listWindowTruthCases(activeProjectId));
    } catch {
      setCases([]);
    }
  };

  useEffect(() => {
    if (!activeProjectId) return;
    let cancelled = false;
    api.listWindowTruthCases(activeProjectId).then(
      (list) => {
        if (cancelled) return;
        setCases(list);
        setEvalRes(null);
      },
      () => {
        if (!cancelled) setCases([]);
      }
    );
    return () => {
      cancelled = true;
    };
  }, [activeProjectId]);

  const saveWindowCase = async () => {
    if (!activeProjectId || !winMetric || !winValue) return;
    setBusy(true);
    try {
      const res = await api.addWindowTruthCase(activeProjectId, {
        metric_id: winMetric,
        time_window: winPeriod,
        expected_source_value: Number(winValue),
      });
      setWinMsg(`Saved windowed case ${res.case_id} (${res.time_window})`);
      setWinValue("");
      await loadCases();
    } finally {
      setBusy(false);
    }
  };

  const evaluateWindowCases = async () => {
    if (!activeProjectId) return;
    setBusy(true);
    try {
      const res = await api.evaluateBiTruth(activeProjectId);
      setEvalRes(res);
      await loadCases();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-3 text-xs">
      <div className="flex flex-wrap gap-2">
        <select
          value={winMetric}
          onChange={(e) => setWinMetric(e.target.value)}
          className="rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-slate-100"
        >
          <option value="">Select metric...</option>
          {(ontology?.metrics || []).map((m) => (
            <option key={m.metric_id} value={m.metric_id}>
              {m.name}
            </option>
          ))}
        </select>
        <input
          value={winPeriod}
          onChange={(e) => setWinPeriod(e.target.value)}
          placeholder="Period (YTD / QTD / 2025-Q1)"
          className="w-40 rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-slate-100"
        />
        <input
          type="number"
          value={winValue}
          onChange={(e) => setWinValue(e.target.value)}
          placeholder="Expected value"
          className="w-36 rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-slate-100"
        />
        <button
          type="button"
          disabled={busy || !winMetric || !winValue}
          onClick={saveWindowCase}
          className="px-3 py-1.5 rounded bg-cyan-500 text-slate-950 font-semibold disabled:opacity-50"
        >
          Add Window Case
        </button>
        {cases.length > 0 && (
          <button
            type="button"
            disabled={busy}
            onClick={evaluateWindowCases}
            className="px-3 py-1.5 rounded bg-emerald-600 hover:bg-emerald-500 text-white font-semibold disabled:opacity-50"
          >
            Evaluate Window Cases
          </button>
        )}
      </div>

      {winMsg && <div className="text-emerald-300">{winMsg}</div>}

      {cases.length === 0 ? (
        <div className="text-slate-400">No saved period-scoped window cases yet.</div>
      ) : (
        <div className="rounded border border-slate-800 divide-y divide-slate-800/70">
          {cases.map((c) => {
            const match = evalRes?.results?.find((r) => r.case_id === c.case_id);
            const verdict = match?.verdict || (c.last_passed === true ? "PASS" : c.last_passed === false ? "FAIL" : "PENDING");
            const actual = match ? match.target_value : c.last_target_value;
            return (
              <div key={c.case_id} className="flex items-center justify-between gap-3 px-3 py-1.5 font-mono text-[11px]">
                <span className="text-slate-200 truncate">{c.question}</span>
                <div className="flex items-center gap-3 shrink-0">
                  <span className="text-slate-400">Exp: {formatNum(c.expected_source_value)}</span>
                  <span className="text-slate-400">WH: {formatNum(actual)}</span>
                  <span className={`px-1.5 py-0.5 rounded text-[10px] ${verdictBadgeClass(verdict)}`}>{verdict}</span>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
