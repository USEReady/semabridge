import React, { useState } from "react";
import { api } from "../lib/api";

const TABS = [
  ["metric_parity", "Metric Parity"],
  ["slice_parity", "Slice Parity"],
  ["golden_dataset", "Golden Dataset"],
  ["time_window", "Time Window"],
  ["quality_linter", "Quality Linter"],
  ["access_policy", "Access Policy"],
];

export function BiTruthGateBadge({ gate }) {
  if (!gate) return null;
  const cls =
    gate.verdict === "PASS"
      ? "bg-emerald-500/20 text-emerald-300"
      : gate.verdict === "FAIL"
      ? "bg-rose-500/20 text-rose-300"
      : "bg-slate-800 text-slate-300";
  return <span className={`px-2 py-0.5 rounded font-mono text-[10px] font-semibold ${cls}`}>GATE: {gate.verdict}</span>;
}


export function ComparatorTabs({ activeProjectId, ontology, live, onRefreshSlice }) {
  const [subTab, setSubTab] = useState("metric_parity");
  const [sliceDim, setSliceDim] = useState("");
  const [sliceData, setSliceData] = useState(null);
  const [linterReport, setLinterReport] = useState(null);
  const [securityReport, setSecurityReport] = useState(null);
  const [winMetric, setWinMetric] = useState("");
  const [winPeriod, setWinPeriod] = useState("QTD");
  const [winValue, setWinValue] = useState("");
  const [winMsg, setWinMsg] = useState("");

  const loadLinter = async () => {
    if (!activeProjectId) return;
    setLinterReport(await api.getSirLinter(activeProjectId));
  };
  const loadSecurity = async () => {
    if (!activeProjectId) return;
    setSecurityReport(await api.getSecurityPolicies(activeProjectId));
  };
  const runSlice = async () => {
    if (!activeProjectId || !sliceDim) return;
    const res = await api.getLiveParityValues(activeProjectId, true, sliceDim);
    setSliceData(res);
    if (onRefreshSlice) onRefreshSlice(res);
  };
  const saveWindowCase = async () => {
    if (!activeProjectId || !winMetric || !winValue) return;
    const res = await api.addWindowTruthCase(activeProjectId, {
      metric_id: winMetric,
      time_window: winPeriod,
      expected_source_value: Number(winValue),
    });
    setWinMsg(`Saved windowed case ${res.case_id} (${res.time_window})`);
  };

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-4 space-y-3">
      <div className="flex flex-wrap gap-1.5 border-b border-slate-800 pb-2.5">
        {TABS.map(([id, label]) => (
          <button
            key={id}
            type="button"
            onClick={() => {
              setSubTab(id);
              if (id === "quality_linter" && !linterReport) loadLinter();
              if (id === "access_policy" && !securityReport) loadSecurity();
            }}
            className={`px-2.5 py-1 rounded text-xs font-medium ${
              subTab === id ? "bg-cyan-500/20 text-cyan-300 border border-cyan-500/40" : "text-slate-400 hover:text-slate-200"
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      {subTab === "metric_parity" && (
        <div className="text-xs text-slate-300">
          {live?.verdicts
            ? `Live metric parity computed for ${Object.keys(live.verdicts).length} deployed metrics.`
            : "Click 'Refresh BI & Warehouse' below to compare live Source BI and Target Warehouse numbers."}
        </div>
      )}

      {subTab === "slice_parity" && (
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
            <button type="button" onClick={runSlice} className="px-3 py-1.5 rounded bg-cyan-500 text-slate-950 font-semibold">
              Run Slice Parity
            </button>
          </div>
          {sliceData?.dimension_parity && (
            <div className="text-slate-300 font-mono">
              Status: {sliceData.dimension_parity.status} {sliceData.dimension_parity.message}
            </div>
          )}
        </div>
      )}

      {subTab === "golden_dataset" && (
        <div className="text-xs text-slate-300">
          Golden Dataset reconciliation compares persisted BI-Truth baselines against live target queries via the unified comparison engine.
        </div>
      )}

      {subTab === "time_window" && (
        <div className="space-y-2 text-xs">
          <div className="flex flex-wrap gap-2">
            <select
              value={winMetric}
              onChange={(e) => setWinMetric(e.target.value)}
              className="rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-slate-100"
            >
              <option value="">Select metric...</option>
              {(ontology?.metrics || []).map((m) => (
                <option key={m.metric_id} value={m.metric_id}>{m.name}</option>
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
            <button type="button" onClick={saveWindowCase} className="px-3 py-1.5 rounded bg-cyan-500 text-slate-950 font-semibold">
              Add Window Case
            </button>
          </div>
          {winMsg && <div className="text-emerald-300">{winMsg}</div>}
        </div>
      )}

      {subTab === "quality_linter" && (
        <div className="space-y-2 text-xs">
          {!linterReport ? (
            <button type="button" onClick={loadLinter} className="px-3 py-1.5 rounded bg-slate-800 text-slate-200">
              Run SIR Linter
            </button>
          ) : (
            <div className="space-y-1">
              <div className={linterReport.passed ? "text-emerald-300 font-semibold" : "text-rose-300 font-semibold"}>
                {linterReport.passed ? "LINTER PASSED" : "LINTER FAILED"} · {linterReport.error_count} error(s), {linterReport.warning_count} warning(s)
              </div>
              {linterReport.findings.slice(0, 12).map((f, idx) => (
                <div key={idx} className="text-slate-300 font-mono">
                  [{f.severity}] {f.rule}: {f.message}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {subTab === "access_policy" && (
        <div className="space-y-1 text-xs">
          {!securityReport ? (
            <button type="button" onClick={loadSecurity} className="px-3 py-1.5 rounded bg-slate-800 text-slate-200">
              Load SIR RLS Policies
            </button>
          ) : securityReport.policies.length === 0 ? (
            <div className="text-slate-400">No RLS security policies defined in this model&apos;s SIR snapshot.</div>
          ) : (
            securityReport.policies.map((p, idx) => (
              <div key={idx} className="text-slate-300 font-mono">
                {p.role_name} on {p.table_id}
              </div>
            ))
          )}
        </div>
      )}
    </div>
  );
}
