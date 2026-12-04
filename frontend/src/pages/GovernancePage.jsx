import React, { useEffect, useState } from "react";
import { Download, CheckCircle2, Zap, Layers, Award, RefreshCw } from "lucide-react";
import { api } from "../lib/api";
import { BlastRadiusPanel } from "../components/BlastRadiusPanel";

function formatLiveValue(v) {
  if (v === null || v === undefined) return "—";
  const n = typeof v === "number" ? v : Number(v);
  if (typeof v !== "boolean" && v !== "" && Number.isFinite(n)) {
    return n.toLocaleString(undefined, { maximumFractionDigits: 4 });
  }
  return String(v);
}

function formatFetchedAt(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleTimeString();
}

export function GovernancePage({ activeProjectId, projects = [], initialTab = "parity" }) {
  const [tab, setTab] = useState(initialTab);

  useEffect(() => {
    setTab(initialTab);
  }, [initialTab]);
  const [parity, setParity] = useState(null);
  const [approvals, setApprovals] = useState([]);
  const [truthEval, setTruthEval] = useState(null);
  const [ontology, setOntology] = useState(null);
  const [compareRightId, setCompareRightId] = useState("");
  const [compareResult, setCompareResult] = useState(null);
  const [merges, setMerges] = useState([]);
  const [conformance, setConformance] = useState(null);
  const [msg, setMsg] = useState("");
  const [live, setLive] = useState(null);
  const [liveLoading, setLiveLoading] = useState(false);
  const [liveError, setLiveError] = useState("");

  const loadLiveValues = async (refresh = false) => {
    if (!activeProjectId) return;
    setLiveLoading(true);
    setLiveError("");
    try {
      setLive(await api.getLiveParityValues(activeProjectId, refresh));
    } catch (e) {
      setLive(null);
      setLiveError(e?.message || String(e));
    } finally {
      setLiveLoading(false);
    }
  };

  // Server caches results per snapshot, so auto-loading on page visit doesn't re-query the warehouse.
  useEffect(() => {
    setLive(null);
    setLiveError("");
    if (activeProjectId && parity && tab === "parity") loadLiveValues(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeProjectId, parity, tab]);

  useEffect(() => {
    if (!activeProjectId) return;
    api.getParity(activeProjectId).then(setParity).catch(() => setParity(null));
    api.getOntology(activeProjectId).then(setOntology).catch(() => setOntology(null));
    api.listEvidenceApprovals(activeProjectId).then(setApprovals).catch(() => setApprovals([]));
    api.getMergeSuggestions().then((r) => setMerges(r.suggestions || [])).catch(() => {});
    api.getConformance().then(setConformance).catch(() => {});
  }, [activeProjectId]);

  const handleApproveEvidence = async () => {
    if (!activeProjectId) return;
    await api.approveEvidence(activeProjectId, "Certified via Governance Suite");
    setApprovals(await api.listEvidenceApprovals(activeProjectId));
    setMsg("Evidence approval saved to shared control-plane store.");
  };

  const handleRunTruth = async () => {
    if (!activeProjectId) return;
    await api.generateBiTruth(activeProjectId);
    const res = await api.evaluateBiTruth(activeProjectId);
    setTruthEval(res);
  };

  const handleCrossCompare = async () => {
    if (!activeProjectId || !compareRightId) return;
    const res = await api.crossCompare(activeProjectId, compareRightId);
    setCompareResult(res);
  };

  const handlePromoteCanonical = async (metricId) => {
    if (!activeProjectId) return;
    await api.promoteCanonicalMetric(activeProjectId, metricId);
    setConformance(await api.getConformance());
    setMsg(`Promoted '${metricId}' as canonical enterprise KPI.`);
  };

  return (
    <div className="space-y-5 max-w-6xl">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-lg font-semibold text-slate-100">
            Mathematical Parity, Blast Radius &amp; Enterprise Governance
          </h1>
          <p className="text-xs text-slate-400">
            Auto-selected platform query syntax · Stored-number BI-Truth · Exact SIR AST Blast Radius
          </p>
        </div>

        <div className="flex gap-1.5 bg-slate-900 p-1 rounded-lg border border-slate-800 text-xs">
          {[
            ["parity", "Parity & Evidence"],
            ["truth", "BI-Truth Suite"],
            ["blast", "Blast Radius"],
            ["enterprise", "Cross-Compare & Canonical KPIs"],
          ].map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => setTab(id)}
              className={`px-3 py-1.5 rounded-md font-medium ${
                tab === id ? "bg-cyan-500/20 text-cyan-300" : "text-slate-400 hover:text-slate-200"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {msg && (
        <div className="p-2.5 rounded bg-emerald-950/50 border border-emerald-600/40 text-xs text-emerald-200">
          {msg}
        </div>
      )}

      {/* TAB 1: PARITY & SHARED EVIDENCE */}
      {tab === "parity" && (
        <div className="space-y-4">
          {!parity ? (
            <div className="p-6 rounded-lg border border-slate-800 bg-slate-900/40 text-xs text-slate-400">
              Sync the active project once to inspect live target parity SQL (`MEASURE()` on Databricks Metric Views, `SEMANTIC_VIEW()` on Snowflake).
            </div>
          ) : (
            <>
              <div className="flex flex-wrap items-center justify-between gap-3 p-4 rounded-lg border border-slate-800 bg-slate-900/50">
                <div className="space-y-0.5 min-w-0 flex-1">
                  <div className="text-xs font-semibold text-slate-200">
                    Auto-Detected Target Kind:{" "}
                    <span className="px-2 py-0.5 rounded bg-cyan-500/15 text-cyan-300 font-mono">
                      {parity.target_kind}
                    </span>
                  </div>
                  <div className="text-[11px] font-mono text-slate-400 break-all">
                    Deployed Object: {parity.deployed_view}
                  </div>
                </div>
                <div className="flex gap-2 shrink-0">
                  <button
                    type="button"
                    onClick={handleApproveEvidence}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-medium"
                  >
                    <CheckCircle2 className="w-3.5 h-3.5" />
                    Approve Evidence ({approvals.length})
                  </button>
                  <a
                    href={api.evidenceExportUrl(activeProjectId)}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-slate-800 hover:bg-slate-700 border border-slate-700 text-xs text-slate-200"
                  >
                    <Download className="w-3.5 h-3.5 text-cyan-400" />
                    Export .xlsx Pack
                  </a>
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 rounded-lg border border-slate-800 bg-slate-900/50 text-[11px]">
                <div className="text-slate-400">
                  {liveLoading ? (
                    <span className="text-slate-300">Fetching live warehouse values…</span>
                  ) : liveError ? (
                    <span className="text-rose-300">Live values unavailable: {liveError}</span>
                  ) : live?.status === "offline" ? (
                    <span className="text-amber-300">{live.message || "No live warehouse credentials linked."}</span>
                  ) : live ? (
                    <>
                      <span className={live.from_cache ? "text-emerald-300" : "text-cyan-300"}>
                        {live.from_cache ? "Served from cache" : "Fetched live"}
                      </span>
                      {" · "}
                      {live.warehouse_queries_executed} warehouse quer
                      {live.warehouse_queries_executed === 1 ? "y" : "ies"}
                      {" · "}
                      fetched {formatFetchedAt(live.fetched_at)}
                      {" · "}
                      {live.elapsed_ms} ms
                      {live.status === "partial" && (
                        <span className="text-amber-300"> · {Object.keys(live.errors || {}).length} metric(s) failed</span>
                      )}
                    </>
                  ) : (
                    "Live values not loaded."
                  )}
                </div>
                <button
                  type="button"
                  onClick={() => loadLiveValues(true)}
                  disabled={liveLoading}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-slate-800 hover:bg-slate-700 border border-slate-700 text-xs text-slate-200 disabled:opacity-50"
                >
                  <RefreshCw className={`w-3.5 h-3.5 text-cyan-400 ${liveLoading ? "animate-spin" : ""}`} />
                  Refresh from warehouse
                </button>
              </div>

              <div className="space-y-2.5">
                {parity.checks.map((c) => (
                  <div
                    key={c.metric_id}
                    className="p-3.5 rounded-lg border border-slate-800 bg-slate-900/40 space-y-2"
                  >
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-3">
                        <span className="text-xs font-semibold text-slate-100">{c.source_name}</span>
                        {live?.errors?.[c.metric_id] ? (
                          <span
                            title={live.errors[c.metric_id]}
                            className="px-2 py-0.5 rounded bg-rose-500/15 text-rose-300 text-[11px] font-mono"
                          >
                            query error
                          </span>
                        ) : live?.values && c.metric_id in live.values ? (
                          <span className="px-2 py-0.5 rounded bg-cyan-500/15 text-cyan-200 text-xs font-mono font-semibold">
                            {formatLiveValue(live.values[c.metric_id])}
                          </span>
                        ) : null}
                      </div>
                      <button
                        type="button"
                        onClick={() => handlePromoteCanonical(c.metric_id)}
                        className="inline-flex items-center gap-1 text-[11px] text-amber-300 hover:underline"
                      >
                        <Award className="w-3 h-3" />
                        Mark Canonical Enterprise KPI
                      </button>
                    </div>
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-[11px] font-mono">
                      <div className="min-w-0 p-2 rounded bg-slate-950 border border-slate-800 text-slate-300 whitespace-pre-wrap break-all">
                        <div className="text-[10px] text-slate-500 mb-1">BI Ground-Truth Query</div>
                        {c.source_query}
                      </div>
                      <div className="min-w-0 p-2 rounded bg-slate-950 border border-slate-800 text-cyan-300 whitespace-pre-wrap break-all">
                        <div className="text-[10px] text-slate-500 mb-1">
                          What Actually Runs ({c.target_kind})
                        </div>
                        {c.target_query}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            </>
          )}
        </div>
      )}

      {/* TAB 2: BI-TRUTH */}
      {tab === "truth" && (
        <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4">
          <div className="flex items-center justify-between">
            <div>
              <h2 className="text-sm font-semibold text-slate-100">
                Stored-Baseline BI-Truth Benchmark
              </h2>
              <p className="text-xs text-slate-400">
                Persists evaluated BI baseline numbers per generated question in the shared store and verifies warehouse equivalence.
              </p>
            </div>
            <button
              type="button"
              onClick={handleRunTruth}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-md bg-cyan-500 text-slate-950 text-xs font-semibold"
            >
              <Zap className="w-3.5 h-3.5" />
              Generate &amp; Evaluate Suite
            </button>
          </div>
          {truthEval && (
            <div className="space-y-2">
              <div className="text-xs font-mono text-emerald-300">
                Accuracy: {truthEval.accuracy_pct}% ({truthEval.passed_cases}/{truthEval.total_cases} passed)
              </div>
              <div className="divide-y divide-slate-800 border border-slate-800 rounded text-xs">
                {truthEval.results.map((r) => (
                  <div key={r.case_id} className="p-2.5 flex items-center justify-between">
                    <span>{r.question}</span>
                    <span className="font-mono text-[11px] text-slate-300">
                      BI={r.expected_source_value} vs Target={r.target_value} ·{" "}
                      <b className={r.passed ? "text-emerald-400" : "text-rose-400"}>
                        {r.passed ? "MATCH" : "DIFF"}
                      </b>
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* TAB 3: BLAST RADIUS */}
      {tab === "blast" && (
        <BlastRadiusPanel activeProjectId={activeProjectId} ontology={ontology} />
      )}

      {/* TAB 4: CROSS-PLATFORM COMPARE, MERGE VIEWS & CANONICAL CONFORMANCE */}
      {tab === "enterprise" && (
        <div className="space-y-4">
          <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-4 space-y-3">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-cyan-300">
              Cross-Platform Deployed View Comparison
            </h2>
            <div className="flex gap-2">
              <select
                value={compareRightId}
                onChange={(e) => setCompareRightId(e.target.value)}
                className="flex-1 rounded-md bg-slate-900 border border-slate-700 px-3 py-1.5 text-xs"
              >
                <option value="">Select peer project to compare against...</option>
                {projects
                  .filter((p) => p.project_id !== activeProjectId)
                  .map((p) => (
                    <option key={p.project_id} value={p.project_id}>
                      {p.name} ({p.target_plugin})
                    </option>
                  ))}
              </select>
              <button
                type="button"
                onClick={handleCrossCompare}
                className="px-3.5 py-1.5 rounded-md bg-cyan-500 text-slate-950 text-xs font-semibold"
              >
                Compare Views
              </button>
            </div>
            {compareResult && (
              <div className="text-xs font-mono text-emerald-300">
                {compareResult.equivalent_count}/{compareResult.total_metrics} metrics mathematically equivalent between {compareResult.left_project} and {compareResult.right_project}.
              </div>
            )}
          </div>

          <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-4 space-y-2">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-amber-300 flex items-center gap-1.5">
              <Layers className="w-3.5 h-3.5" />
              Overlapping Metric View Merge Suggestions ({merges.length})
            </h2>
            {merges.length === 0 ? (
              <p className="text-xs text-slate-500">No overlapping views above threshold.</p>
            ) : (
              merges.map((m, i) => (
                <div key={i} className="text-xs font-mono text-slate-300">
                  {m.left_project_name} + {m.right_project_name} ({Math.round(m.overlap_score * 100)}% overlap) → keeps {m.merged_metrics_preview.length} metrics
                </div>
              ))
            )}
          </div>

          {conformance && (
            <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-4 text-xs space-y-1">
              <div className="font-semibold text-slate-200">
                Enterprise Canonical KPIs: {conformance.canonical_count} · Ontology Healthy:{" "}
                <span className={conformance.healthy ? "text-emerald-400" : "text-amber-400"}>
                  {String(conformance.healthy)}
                </span>
              </div>
              {conformance.divergences.map((d, i) => (
                <div key={i} className="text-rose-300 font-mono text-[11px]">
                  Divergence: {d.project_name} differs on canonical metric '{d.metric_id}'
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

