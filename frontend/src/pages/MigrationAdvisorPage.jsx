import React, { useState } from "react";
import { Link } from "react-router-dom";
import { Play, X, CheckCircle2, AlertCircle } from "lucide-react";
import { advisorApi } from "../lib/advisorApi";
import { isCancelled } from "../lib/requestOptions";
import { useAbortableLoad } from "../hooks/useAbortableLoad";
import { useSchemaList } from "../hooks/useSchemaList";
import { AdvisorSetupStep } from "../components/advisor/AdvisorSetupStep";
import { AdvisorSummaryStrip } from "../components/advisor/AdvisorSummaryStrip";
import { AdvisorModelList } from "../components/advisor/AdvisorModelList";
import { AdvisorModelInspector } from "../components/advisor/AdvisorModelInspector";

export function MigrationAdvisorPage() {
  const [step, setStep] = useState(1);
  const [options, setOptions] = useState(null);
  const [loadingOptions, setLoadingOptions] = useState(true);

  const [form, setForm] = useState({
    source_platform: "",
    workspace_id: "",
    workspace_name: "",
    source_database: "",
    source_schema: "",
    target_platform: "",
    target_database: "",
    target_schema: "",
    target_warehouse: "",
    usage_window_days: 90,
  });

  const [assessment, setAssessment] = useState(null);
  const [recentAssessments, setRecentAssessments] = useState([]);
  const [scanning, setScanning] = useState(false);
  const [dryRun, setDryRun] = useState(false);
  const [scanError, setScanError] = useState("");
  const [activeFilter, setActiveFilter] = useState("suggested");
  const [searchQuery, setSearchQuery] = useState("");
  const [selectedModelId, setSelectedModelId] = useState(null);
  const [checkedIds, setCheckedIds] = useState([]);
  const [syncing, setSyncing] = useState(false);
  const [batchResult, setBatchResult] = useState(null);

  const { schemas, loading: loadingSchemas } = useSchemaList(form.target_platform, form.target_database);
  const { schemas: sourceSchemas, loading: loadingSourceSchemas } = useSchemaList(
    form.source_platform,
    form.source_database
  );

  const loadOptions = useAbortableLoad(async (signal) => {
    setLoadingOptions(true);
    try {
      const [opt, saved] = await Promise.all([
        advisorApi.getOptions({ signal }),
        advisorApi.listAssessments(8, { signal }).catch((err) => {
          if (isCancelled(err)) throw err;
          return [];
        }),
      ]);
      setOptions(opt);
      setRecentAssessments(Array.isArray(saved) ? saved : []);
    } catch (err) {
      if (isCancelled(err)) return;
      setScanError(err.message || "Could not load connection options.");
    } finally {
      if (!signal.aborted) setLoadingOptions(false);
    }
  }, "advisor-options");

  const handleScan = async () => {
    setScanning(true);
    setScanError("");
    setBatchResult(null);
    try {
      const result = await advisorApi.scanWorkspace({
        source_platform: form.source_platform,
        workspace_id: form.workspace_id.trim(),
        workspace_name: form.workspace_name || form.workspace_id.trim(),
        source_database: form.source_database?.trim() || null,
        source_schema: form.source_schema?.trim() || null,
        target_platform: form.target_platform,
        target_database: form.target_database.trim(),
        target_schema: form.target_schema.trim(),
        target_warehouse: form.target_warehouse?.trim() || null,
        usage_window_days: form.usage_window_days,
      });
      setAssessment(result);
      setSelectedModelId(result.models?.[0]?.id || null);
      setCheckedIds([]);
      setActiveFilter(result.models?.some((m) => m.suggested) ? "suggested" : "all");
      setStep(2);
      setRecentAssessments((prev) =>
        [result, ...prev.filter((x) => x.assessment_id !== result.assessment_id)].slice(0, 8)
      );
    } catch (err) {
      setScanError(err.message || "Workspace scan failed.");
    } finally {
      setScanning(false);
    }
  };

  const openSaved = (item) => {
    setAssessment(item);
    setForm((prev) => ({
      ...prev,
      source_platform: item.source_platform,
      workspace_id: item.workspace_id,
      workspace_name: item.workspace_name,
      target_platform: item.target_platform,
      target_database: item.target_database,
      target_schema: item.target_schema,
      target_warehouse: item.target_warehouse || "",
      usage_window_days: item.usage_window_days || 90,
    }));
    setSelectedModelId(item.models?.[0]?.id || null);
    setCheckedIds([]);
    setActiveFilter(item.models?.some((m) => m.suggested) ? "suggested" : "all");
    setStep(2);
  };

  const models = assessment?.models || [];
  const filteredModels = models.filter((m) => {
    const q = searchQuery.trim().toLowerCase();
    if (q && !m.name.toLowerCase().includes(q)) return false;
    if (activeFilter === "suggested") return m.suggested;
    if (activeFilter === "synced") return m.sync_pct > 0 || m.target_exists;
    if (activeFilter === "pending") return m.sync_pct < 100;
    if (activeFilter === "missing") return !m.ready_to_sync;
    if (activeFilter === "conflicts") return (m.conflicts || []).length > 0;
    return true;
  });

  const activeModel =
    filteredModels.find((m) => m.id === selectedModelId) ||
    models.find((m) => m.id === selectedModelId) ||
    filteredModels[0] ||
    null;

  const toggleCheck = (id, checked) => {
    setCheckedIds((prev) => (checked ? Array.from(new Set([...prev, id])) : prev.filter((x) => x !== id)));
  };

  const selectReadyPriority = () => {
    setCheckedIds(models.filter((m) => m.suggested && m.ready_to_sync && m.sync_pct < 100).map((m) => m.id));
  };

  const handleToggleConflict = async (conflictId, resolved) => {
    if (!assessment) return;
    try {
      const updated = await advisorApi.decideConflict(assessment.assessment_id, conflictId, resolved);
      setAssessment(updated);
    } catch (err) {
      setScanError(err.message || "Could not save conflict decision.");
    }
  };

  const runBatchSync = async (ids) => {
    if (!assessment || !ids.length) return;
    setSyncing(true);
    try {
      const res = await advisorApi.batchSync(assessment.assessment_id, ids, dryRun);
      setBatchResult(res);
      setCheckedIds([]);
      const refreshed = await advisorApi.getAssessment(assessment.assessment_id);
      if (refreshed) setAssessment(refreshed);
    } catch (err) {
      setScanError(err.message || "Batch sync failed.");
    } finally {
      setSyncing(false);
    }
  };

  const filterTabs = [
    ["suggested", `Suggested First (${models.filter((m) => m.suggested).length})`],
    ["all", `All Models (${models.length})`],
    ["synced", `Synced (${models.filter((m) => m.sync_pct > 0 || m.target_exists).length})`],
    ["pending", `Pending (${models.filter((m) => m.sync_pct < 100).length})`],
    ["missing", `Missing Data (${models.filter((m) => !m.ready_to_sync).length})`],
    ["conflicts", `Conflicts (${models.filter((m) => (m.conflicts || []).length > 0).length} models)`],
  ];

  return (
    <div className="pb-20 max-w-7xl mx-auto space-y-5">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight" style={{ color: "var(--text-primary)" }}>
            Enterprise Migration Advisor
          </h1>
          <p className="text-xs mt-0.5" style={{ color: "var(--text-secondary)" }}>
            Connect your BI workspace and data target to rank priority models, check missing tables &amp; columns, and batch-sync cleanly.
          </p>
        </div>

        <div className="inline-flex items-center p-1 rounded-xl text-xs gap-1" style={{ background: "var(--bg-surface)", border: "1px solid var(--border-main)" }}>
          <button
            type="button"
            onClick={() => setStep(1)}
            className="px-3.5 py-1.5 rounded-lg font-semibold transition-colors"
            style={{ background: step === 1 ? "var(--accent-primary)" : "transparent", color: step === 1 ? "#ffffff" : "var(--text-secondary)" }}
          >
            1 · Select Source &amp; Target
          </button>
          <span style={{ color: "var(--text-tertiary)" }}>→</span>
          <button
            type="button"
            disabled={!assessment}
            onClick={() => assessment && setStep(2)}
            className="px-3.5 py-1.5 rounded-lg font-semibold transition-colors"
            style={{
              background: step === 2 ? "var(--accent-primary)" : "transparent",
              color: step === 2 ? "#ffffff" : assessment ? "var(--text-secondary)" : "var(--text-tertiary)",
              cursor: assessment ? "pointer" : "not-allowed",
            }}
          >
            2 · Workspace Plan &amp; Readiness
          </button>
        </div>
      </header>

      {step === 1 && (
        <AdvisorSetupStep
          options={options}
          loadingOptions={loadingOptions}
          schemas={schemas}
          loadingSchemas={loadingSchemas}
          sourceSchemas={sourceSchemas}
          loadingSourceSchemas={loadingSourceSchemas}
          form={form}
          onChange={(patch) => setForm((prev) => ({ ...prev, ...patch }))}
          onRefreshOptions={() => loadOptions()}
          onScan={handleScan}
          scanning={scanning}
          scanError={scanError}
          recentAssessments={recentAssessments}
          onOpenAssessment={openSaved}
        />
      )}

      {step === 2 && assessment && (
        <div className="space-y-5">
          <AdvisorSummaryStrip
            assessment={assessment}
            onChangeScope={() => setStep(1)}
            onRescan={handleScan}
            scanning={scanning}
            onSelectReadyPriority={selectReadyPriority}
            onSetFilter={setActiveFilter}
            selectedCount={checkedIds.length}
            readyCount={models.filter((m) => m.ready_to_sync).length}
            syncing={syncing}
            onSyncSelected={() => runBatchSync(checkedIds)}
          />

          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <label className="inline-flex items-center gap-1.5 text-slate-300 cursor-pointer">
              <input type="checkbox" checked={dryRun} onChange={(e) => setDryRun(e.target.checked)} />
              Dry-run only (validate without deploying)
            </label>
            <a
              href={advisorApi.exportAssessmentUrl(assessment.assessment_id)}
              className="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200"
            >
              Export Report (.md)
            </a>
          </div>

          {assessment.warnings?.length > 0 && (
            <div className="rounded-xl p-3 text-xs space-y-1" style={{ background: "var(--color-warning-bg)", border: "1px solid var(--color-warning)", color: "var(--text-primary)" }}>
              {assessment.warnings.map((w, idx) => (
                <div key={idx} className="flex items-start gap-2">
                  <AlertCircle size={13} className="shrink-0 mt-0.5" style={{ color: "var(--color-warning)" }} />
                  <span>{w}</span>
                </div>
              ))}
            </div>
          )}

          {batchResult && (
            <div className="rounded-xl p-4 space-y-3 text-xs" style={{ background: "var(--bg-surface)", border: "1px solid var(--color-success)" }}>
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2 font-semibold" style={{ color: "var(--text-primary)" }}>
                  <CheckCircle2 size={15} style={{ color: "var(--color-success)" }} />
                  Multi-Model Batch Sync — {batchResult.queued_count} queued, {batchResult.failed_count} failed
                </div>
                <div className="flex items-center gap-3">
                  <Link to="/runs" className="underline font-medium" style={{ color: "var(--accent-primary)" }}>View Live Runs →</Link>
                  <button type="button" aria-label="Dismiss batch result" onClick={() => setBatchResult(null)} style={{ color: "var(--text-secondary)" }}><X size={14} aria-hidden="true" /></button>
                </div>
              </div>
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-3 text-xs">
            <div className="flex flex-wrap gap-1.5">
              {filterTabs.map(([id, lbl]) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => setActiveFilter(id)}
                  className="px-3 py-1.5 rounded-lg transition-colors"
                  style={{
                    background: activeFilter === id ? "var(--accent-faint)" : "var(--bg-surface)",
                    color: activeFilter === id ? "var(--accent-primary)" : "var(--text-secondary)",
                    border: `1px solid ${activeFilter === id ? "var(--border-focus)" : "var(--border-main)"}`,
                    fontWeight: activeFilter === id ? 600 : 400,
                  }}
                >
                  {lbl}
                </button>
              ))}
            </div>
            <input aria-label="Search models"
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search models…"
              className="rounded-lg px-3 py-1.5 text-xs w-56"
              style={{ background: "var(--bg-input)", border: "1px solid var(--border-main)", color: "var(--text-primary)", outline: "none" }}
            />
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
            <div className="lg:col-span-5">
              <AdvisorModelList
                models={filteredModels}
                activeModelId={activeModel?.id}
                checkedIds={checkedIds}
                onSelectModel={setSelectedModelId}
                onToggleCheck={toggleCheck}
              />
            </div>

            <div className="lg:col-span-7">
              <AdvisorModelInspector
                model={activeModel}
                usageWindowDays={assessment.usage_window_days || 90}
                onSyncSingle={(id) => runBatchSync([id])}
                onToggleConflict={handleToggleConflict}
                syncing={syncing}
              />
            </div>
          </div>
        </div>
      )}

      {step === 2 && checkedIds.length > 0 && (
        <div
          className="fixed bottom-5 left-1/2 -translate-x-1/2 shadow-xl rounded-full px-5 py-2.5 flex items-center gap-4 text-xs z-50"
          style={{ background: "var(--bg-surface)", border: "1px solid var(--accent-primary)" }}
        >
          <span className="font-semibold" style={{ color: "var(--text-primary)" }}>
            {checkedIds.length} model{checkedIds.length > 1 ? "s" : ""} selected for sync
          </span>
          <button type="button" onClick={() => setCheckedIds([])} style={{ color: "var(--text-secondary)" }}>Clear</button>
          <button
            type="button"
            disabled={syncing}
            onClick={() => runBatchSync(checkedIds)}
            className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-full font-semibold"
            style={{ background: "var(--accent-primary)", color: "#ffffff" }}
          >
            <Play size={12} /> {syncing ? "Queuing…" : "Sync Models Now"}
          </button>
        </div>
      )}
    </div>
  );
}
