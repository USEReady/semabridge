import React, { useState } from "react";
import {
  AlertTriangle,
  ArrowLeftRight,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Layers,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import { api } from "../../lib/api";
import { useAbortableLoad } from "../../hooks/useAbortableLoad";
import { isCancelled } from "../../lib/requestOptions";

const THRESHOLDS = [
  { value: 0.3, label: "≥ 30%" },
  { value: 0.5, label: "≥ 50%" },
  { value: 0.7, label: "≥ 70%" },
  { value: 0.85, label: "≥ 85%" },
];

export function CrossPlatformPanel({
  activeProjectId,
  projects = [],
  merges = [],
  conformance = null,
  onPromoteCanonical,
}) {
  const [threshold, setThreshold] = useState(0.5);
  const [kindFilter, setKindFilter] = useState("all"); // all | cross_platform | same_target
  const [autoData, setAutoData] = useState(null);
  const [scanning, setScanning] = useState(false);
  const [scanErr, setScanErr] = useState("");
  const [expandedKey, setExpandedKey] = useState("");
  const [promoting, setPromoting] = useState("");

  const [compareRightId, setCompareRightId] = useState("");
  const [compareResult, setCompareResult] = useState(null);
  const [manualErr, setManualErr] = useState("");

  // Rescans whenever the threshold changes; a newer scan aborts the one in flight.
  const rescan = useAbortableLoad(async (signal) => {
    setScanning(true);
    setScanErr("");
    try {
      const res = await api.autoCrossCompare(threshold, { signal });
      setAutoData(res);
    } catch (err) {
      if (!isCancelled(err)) setScanErr(err?.message || "Auto-compare scan failed.");
    } finally {
      if (!signal.aborted) setScanning(false);
    }
  }, threshold);

  const handleManualCompare = async () => {
    if (!activeProjectId || !compareRightId) return;
    setManualErr("");
    try {
      setCompareResult(await api.crossCompare(activeProjectId, compareRightId));
    } catch (err) {
      setManualErr(err?.message || "Comparison failed.");
    }
  };

  const handlePromote = async (projectId, metricId) => {
    setPromoting(`${projectId}:${metricId}`);
    try {
      await api.promoteCanonical(projectId, metricId);
      if (onPromoteCanonical) onPromoteCanonical(metricId);
    } finally {
      setPromoting("");
    }
  };

  const visiblePairs = (autoData?.pairs || []).filter((p) =>
    kindFilter === "all" ? true : p.pair_kind === kindFilter
  );

  return (
    <div className="space-y-4">
      {/* AUTO-COMPARE OVERLAPPING PROJECTS */}
      <div
        className="rounded-lg border p-4 space-y-3"
        style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-main)" }}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-xs font-semibold uppercase tracking-wider flex items-center gap-1.5" style={{ color: "var(--accent-primary)" }}>
              <ArrowLeftRight className="w-3.5 h-3.5" />
              Auto-Compare Overlapping Projects
            </h2>
            <p className="text-[11px] mt-0.5" style={{ color: "var(--text-secondary)" }}>
              Automatically scans all synced projects ({autoData?.scanned_projects ?? "…"}) and compares every pair above the overlap threshold.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="Overlap threshold"
              value={threshold}
              onChange={(e) => setThreshold(Number(e.target.value))}
              className="rounded-md border px-2.5 py-1 text-xs"
              style={{ backgroundColor: "var(--bg-input)", borderColor: "var(--border-main)", color: "var(--text-primary)" }}
            >
              {THRESHOLDS.map((t) => (
                <option key={t.value} value={t.value}>Overlap {t.label}</option>
              ))}
            </select>
            <select
              aria-label="Pair scope filter"
              value={kindFilter}
              onChange={(e) => setKindFilter(e.target.value)}
              className="rounded-md border px-2.5 py-1 text-xs"
              style={{ backgroundColor: "var(--bg-input)", borderColor: "var(--border-main)", color: "var(--text-primary)" }}
            >
              <option value="all">All Pairs</option>
              <option value="cross_platform">Cross-Platform Only</option>
              <option value="same_target">Same Target (Consolidation)</option>
            </select>
            <button
              type="button"
              disabled={scanning}
              onClick={() => rescan()}
              className="inline-flex items-center gap-1.5 px-3 py-1 rounded-md text-xs font-semibold text-white disabled:opacity-50"
              style={{ backgroundColor: "var(--accent-primary)" }}
            >
              <RefreshCw className={`w-3.5 h-3.5 ${scanning ? "animate-spin" : ""}`} />
              {scanning ? "Scanning..." : "Auto-Scan"}
            </button>
          </div>
        </div>

        {scanErr && (
          <div role="alert" className="text-xs px-3 py-2 rounded border"
            style={{ backgroundColor: "var(--color-error-bg)", borderColor: "var(--color-error)", color: "var(--color-error)" }}>
            {scanErr}
          </div>
        )}

        {!scanning && visiblePairs.length === 0 ? (
          <div className="text-xs py-3" style={{ color: "var(--text-secondary)" }}>
            No synced project pairs found with ≥ {Math.round(threshold * 100)}% overlap. Try lowering the threshold or sync more models.
          </div>
        ) : (
          <div className="space-y-2.5">
            {visiblePairs.map((pair) => {
              const key = `${pair.left_project_id}::${pair.right_project_id}`;
              const isOpen = expandedKey === key;
              const isCross = pair.pair_kind === "cross_platform";
              return (
                <div
                  key={key}
                  className="rounded-lg border p-3 space-y-2"
                  style={{ backgroundColor: "var(--bg-app)", borderColor: "var(--border-main)" }}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2 text-xs">
                      <span className="font-semibold" style={{ color: "var(--text-primary)" }}>
                        {pair.left_project_name} ({pair.left_target.toUpperCase()}) ↔ {pair.right_project_name} ({pair.right_target.toUpperCase()})
                      </span>
                      <span
                        className="px-2 py-0.5 rounded-full text-[10px] font-semibold"
                        style={{
                          backgroundColor: isCross ? "var(--accent-faint)" : "var(--color-warning-bg)",
                          color: isCross ? "var(--accent-primary)" : "var(--color-warning)",
                        }}
                      >
                        {isCross ? "Cross-Platform Parity" : "Consolidation Candidate"}
                      </span>
                    </div>
                    <div className="flex flex-wrap items-center gap-2 text-[11px] font-mono">
                      <span className="font-semibold" style={{ color: "var(--text-primary)" }}>
                        {Math.round(pair.overlap_score * 100)}% overlap
                      </span>
                      <span className="inline-flex items-center gap-1" style={{ color: "var(--color-success)" }}>
                        <CheckCircle2 className="w-3 h-3" /> {pair.equivalent_count}/{pair.total_metrics} equivalent
                      </span>
                      {pair.diverged_count > 0 && (
                        <span className="inline-flex items-center gap-1" style={{ color: "var(--color-error)" }}>
                          <AlertTriangle className="w-3 h-3" /> {pair.diverged_count} diverged
                        </span>
                      )}
                      {pair.diverged_count > 0 && (
                        <button
                          type="button"
                          onClick={() => setExpandedKey(isOpen ? "" : key)}
                          className="inline-flex items-center gap-1 px-2 py-0.5 rounded border text-[11px] font-sans"
                          style={{ borderColor: "var(--border-main)", color: "var(--text-primary)" }}
                        >
                          {isOpen ? <ChevronDown className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />}
                          {isOpen ? "Hide Diff" : "Inspect Diff"}
                        </button>
                      )}
                    </div>
                  </div>

                  {isOpen && pair.diverged_metrics?.length > 0 && (
                    <div className="space-y-2 pt-2 border-t" style={{ borderColor: "var(--border-main)" }}>
                      {pair.diverged_metrics.map((dm) => (
                        <div
                          key={dm.metric_id}
                          className="rounded border p-2.5 space-y-1.5 text-[11px]"
                          style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-main)" }}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="font-semibold" style={{ color: "var(--text-primary)" }}>
                              {dm.source_name} <span className="font-mono font-normal" style={{ color: "var(--text-tertiary)" }}>({dm.metric_id})</span>
                            </span>
                            <div className="flex items-center gap-1.5">
                              <button
                                type="button"
                                disabled={promoting === `${pair.left_project_id}:${dm.metric_id}`}
                                onClick={() => handlePromote(pair.left_project_id, dm.metric_id)}
                                className="inline-flex items-center gap-1 px-2 py-0.5 rounded border text-[10px] font-medium"
                                style={{ borderColor: "var(--border-main)", color: "var(--text-primary)" }}
                              >
                                <ShieldCheck className="w-3 h-3" style={{ color: "var(--color-success)" }} />
                                Promote Left Canonical
                              </button>
                              <button
                                type="button"
                                disabled={promoting === `${pair.right_project_id}:${dm.metric_id}`}
                                onClick={() => handlePromote(pair.right_project_id, dm.metric_id)}
                                className="inline-flex items-center gap-1 px-2 py-0.5 rounded border text-[10px] font-medium"
                                style={{ borderColor: "var(--border-main)", color: "var(--text-primary)" }}
                              >
                                <ShieldCheck className="w-3 h-3" style={{ color: "var(--color-success)" }} />
                                Promote Right Canonical
                              </button>
                            </div>
                          </div>
                          <div className="grid grid-cols-1 md:grid-cols-2 gap-2 font-mono text-[11px]">
                            <div className="p-2 rounded border" style={{ backgroundColor: "var(--bg-app)", borderColor: "var(--border-main)" }}>
                              <div className="text-[10px] font-sans uppercase" style={{ color: "var(--text-tertiary)" }}>{pair.left_project_name}</div>
                              <div className="break-words mt-0.5" style={{ color: "var(--text-primary)" }}>{dm.left_formula || "—"}</div>
                            </div>
                            <div className="p-2 rounded border" style={{ backgroundColor: "var(--bg-app)", borderColor: "var(--border-main)" }}>
                              <div className="text-[10px] font-sans uppercase" style={{ color: "var(--text-tertiary)" }}>{pair.right_project_name}</div>
                              <div className="break-words mt-0.5" style={{ color: "var(--text-primary)" }}>{dm.right_formula || "—"}</div>
                            </div>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* MANUAL 2-PROJECT COMPARE */}
      <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-4 space-y-3">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-cyan-300">
          Manual Ad-Hoc Project Comparison
        </h2>
        <div className="flex gap-2">
          <select
            aria-label="Project to compare against"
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
            onClick={handleManualCompare}
            className="px-3.5 py-1.5 rounded-md bg-cyan-500 text-slate-950 text-xs font-semibold"
          >
            Compare Views
          </button>
        </div>
        {manualErr && <div role="alert" className="text-xs text-rose-300">{manualErr}</div>}
        {compareResult && (
          <div className="text-xs font-mono text-emerald-300">
            {compareResult.equivalent_count}/{compareResult.total_metrics} metrics mathematically equivalent between {compareResult.left_project} and {compareResult.right_project}.
          </div>
        )}
      </div>

      {/* OVERLAPPING MERGE SUGGESTIONS & CANONICAL CONFORMANCE */}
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
  );
}

