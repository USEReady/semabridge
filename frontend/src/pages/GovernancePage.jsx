import React, { useState } from "react";
import { Download, CheckCircle2, Layers, Award, RefreshCw } from "lucide-react";
import { api } from "../lib/api";
import { isCancelled, unlessCancelled } from "../lib/requestOptions";
import { useAbortableLoad } from "../hooks/useAbortableLoad";
import { BlastRadiusPanel } from "../components/BlastRadiusPanel";
import { ParityMetricCard } from "../components/ParityMetricCard";
import { ParityBatchErrors } from "../components/parity/ParityBatchErrors";
import { BiTruthPanel } from "../components/governance/BiTruthPanel";
import { CrossPlatformPanel } from "../components/governance/CrossPlatformPanel";

function formatFetchedAt(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleTimeString();
}

export function GovernancePage({ activeProjectId, projects = [], initialTab = "parity" }) {
  const [tab, setTab] = useState(initialTab);
  // Reset the tab whenever the route's initialTab changes, during render rather than in an effect.
  const [prevInitialTab, setPrevInitialTab] = useState(initialTab);
  if (prevInitialTab !== initialTab) {
    setPrevInitialTab(initialTab);
    setTab(initialTab);
  }
  const [parity, setParity] = useState(null);
  const [approvals, setApprovals] = useState([]);
  const [ontology, setOntology] = useState(null);
  const [compareRightId, setCompareRightId] = useState("");
  const [compareResult, setCompareResult] = useState(null);
  const [merges, setMerges] = useState([]);
  const [conformance, setConformance] = useState(null);
  const [msg, setMsg] = useState("");
  // Load errors are tagged with the project they belong to so switching projects hides stale ones.
  const [loadErrorState, setLoadErrorState] = useState({ projectId: "", message: "" });
  const loadError = loadErrorState.projectId === activeProjectId ? loadErrorState.message : "";
  const setLoadError = (message) => setLoadErrorState({ projectId: activeProjectId, message });
  const [live, setLive] = useState(null);
  const [liveLoading, setLiveLoading] = useState(false);
  const [liveError, setLiveError] = useState("");

  useAbortableLoad(async (signal) => {
    if (!activeProjectId) return;
    const options = { signal };
    await Promise.all([
      api.getParity(activeProjectId, options).then(setParity, unlessCancelled(() => setParity(null))),
      api.getOntology(activeProjectId, options).then(setOntology, unlessCancelled(() => setOntology(null))),
      api
        .listEvidenceApprovals(activeProjectId, options)
        .then(setApprovals, unlessCancelled(() => setApprovals([]))),
      api.getMergeSuggestions(options).then(
        (r) => setMerges(r.suggestions || []),
        unlessCancelled((err) => setLoadError(`Merge suggestions unavailable: ${err?.message || err}`))
      ),
      api.getConformance(options).then(
        setConformance,
        unlessCancelled((err) => setLoadError(`Conformance report unavailable: ${err?.message || err}`))
      ),
    ]);
  }, activeProjectId);

  // Server caches results per snapshot, so auto-loading on page visit doesn't re-query the warehouse.
  const liveKey = activeProjectId && parity && tab === "parity" ? activeProjectId : "";
  const loadLiveValues = useAbortableLoad(async (signal, refresh = false) => {
    if (!refresh) setLive(null);
    setLiveError("");
    setLiveLoading(Boolean(liveKey));
    if (!liveKey) return;
    try {
      setLive(await api.getLiveParityValues(activeProjectId, refresh, { signal }));
    } catch (e) {
      if (isCancelled(e)) return;
      setLive(null);
      setLiveError(e?.message || String(e));
    } finally {
      if (!signal.aborted) setLiveLoading(false);
    }
  }, liveKey);

  const handleApproveEvidence = async () => {
    if (!activeProjectId) return;
    await api.approveEvidence(activeProjectId, "Certified via Governance Suite");
    setApprovals(await api.listEvidenceApprovals(activeProjectId));
    setMsg("Evidence approval saved to shared control-plane store.");
  };

  const handleCrossCompare = async () => {
    if (!activeProjectId || !compareRightId) return;
    const res = await api.crossCompare(activeProjectId, compareRightId);
    setCompareResult(res);
  };

  const handlePromoteCanonical = async (metricId) => {
    if (!activeProjectId) return;
    try {
      await api.promoteCanonicalMetric(activeProjectId, metricId);
      setConformance(await api.getConformance());
      setMsg(`Promoted '${metricId}' as canonical enterprise KPI.`);
    } catch (err) {
      setLoadError(`Could not promote '${metricId}': ${err?.message || err}`);
    }
  };

  return (
    <div className="space-y-5 max-w-7xl mx-auto">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-100">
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

      {loadError && (
        <div role="alert" className="p-2.5 rounded bg-rose-950/50 border border-rose-600/40 text-xs text-rose-200">
          {loadError}
        </div>
      )}
      {msg && (
        <div role="status" className="p-2.5 rounded bg-emerald-950/50 border border-emerald-600/40 text-xs text-emerald-200">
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
                  Refresh BI &amp; Warehouse
                </button>
              </div>

              <ParityBatchErrors live={live} />
              <div className="space-y-2.5">
                {parity.checks.map((c) => (
                  <ParityMetricCard
                    key={c.metric_id}
                    check={c}
                    live={live}
                    liveLoading={liveLoading}
                    onPromoteCanonical={handlePromoteCanonical}
                  />
                ))}
              </div>
            </>
          )}
        </div>
      )}

      {/* TAB 2: BI-TRUTH */}
      {tab === "truth" && <BiTruthPanel activeProjectId={activeProjectId} />}

      {/* TAB 3: BLAST RADIUS */}
      {tab === "blast" && (
        <BlastRadiusPanel activeProjectId={activeProjectId} ontology={ontology} />
      )}

      {/* TAB 4: CROSS-PLATFORM AUTO-COMPARE, MERGE VIEWS & CANONICAL CONFORMANCE */}
      {tab === "enterprise" && (
        <CrossPlatformPanel
          activeProjectId={activeProjectId}
          projects={projects}
          merges={merges}
          conformance={conformance}
          onPromoteCanonical={(mid) => {
            setMsg(`Promoted '${mid}' as canonical enterprise KPI.`);
            api.getEnterpriseConformance().then(setConformance).catch(() => {});
          }}
        />
      )}
    </div>
  );
}

