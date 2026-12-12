import React from "react";
import { ArrowRight, RefreshCw, Pencil, Play } from "lucide-react";
import { PLATFORM_LABELS } from "../../lib/platformLabels";
import { NOT_TRACKED, isSummaryUsageTracked } from "../../lib/advisorUsage";

function RingGauge({ pct, strokeColor }) {
  const r = 22;
  const c = 2 * Math.PI * r;
  const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
  const offset = c * (1 - clamped / 100);
  return (
    <svg width="56" height="56" viewBox="0 0 56 56" className="shrink-0">
      <circle cx="28" cy="28" r={r} fill="none" stroke="var(--border-main)" strokeWidth="5" />
      <circle
        cx="28"
        cy="28"
        r={r}
        fill="none"
        stroke={strokeColor}
        strokeWidth="5"
        strokeLinecap="round"
        strokeDasharray={c}
        strokeDashoffset={offset}
        transform="rotate(-90 28 28)"
      />
      <text
        x="28"
        y="32"
        textAnchor="middle"
        fill="var(--text-primary)"
        fontSize="12"
        fontWeight="700"
        fontFamily="JetBrains Mono, monospace"
      >
        {clamped}%
      </text>
    </svg>
  );
}

export function AdvisorSummaryStrip({
  assessment,
  onChangeScope,
  onRescan,
  scanning,
  onSelectReadyPriority,
  onSetFilter,
  selectedCount = 0,
  readyCount = 0,
  syncing = false,
  onSyncSelected,
}) {
  const s = assessment?.summary || {};
  const allModels = assessment?.models || [];
  const prioModels = allModels.filter((m) => m.suggested);
  const isModelSynced = (m) => m.sync_pct > 0 || m.target_exists;
  const prioSynced = prioModels.filter(isModelSynced).length;
  const prioReady = prioModels.filter((m) => m.ready_to_sync).length;
  const allSynced = allModels.filter(isModelSynced).length;
  const usageTracked = assessment?.usage_tracked !== false && isSummaryUsageTracked(s);
  const cardBase = {
    background: "var(--bg-surface)",
    border: "1px solid var(--border-main)",
    borderRadius: 14,
    padding: 16,
    cursor: "pointer",
    boxShadow: "var(--shadow-card)",
  };

  return (
    <div className="space-y-4">
      <div
        className="rounded-xl px-4 py-2.5 flex flex-wrap items-center justify-between gap-3 text-xs"
        style={{ background: "var(--bg-surface)", border: "1px solid var(--border-main)", boxShadow: "var(--shadow-card)" }}
      >
        <div className="flex flex-wrap items-center gap-2">
          <span style={{ color: "var(--text-secondary)" }}>Source:</span>
          <span
            className="px-2.5 py-1 rounded-md font-medium"
            style={{ background: "var(--bg-app)", border: "1px solid var(--border-main)", color: "var(--text-primary)" }}
          >
            {PLATFORM_LABELS[assessment.source_platform] || assessment.source_platform} · <strong>{assessment.workspace_name}</strong>
          </span>
          <ArrowRight size={14} style={{ color: "var(--accent-primary)" }} />
          <span style={{ color: "var(--text-secondary)" }}>Target:</span>
          <span
            className="px-2.5 py-1 rounded-md font-mono"
            style={{ background: "var(--bg-app)", border: "1px solid var(--border-main)", color: "var(--text-primary)" }}
          >
            {PLATFORM_LABELS[assessment.target_platform] || assessment.target_platform} ·{" "}
            <strong>{assessment.target_database}{assessment.target_schema ? `.${assessment.target_schema}` : ""}</strong>
          </span>
          <button
            type="button"
            onClick={onChangeScope}
            className="inline-flex items-center gap-1 font-medium hover:underline ml-1"
            style={{ color: "var(--accent-primary)" }}
          >
            <Pencil size={11} /> Change Source / Target
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={readyCount === 0}
            onClick={onSelectReadyPriority}
            title={readyCount === 0 ? "No ready models available (all models have blockers)" : "Select all ready priority models"}
            className="px-3 py-1.5 rounded-lg font-medium"
            style={{
              background: "var(--bg-app)",
              border: "1px solid var(--border-main)",
              color: readyCount === 0 ? "var(--text-tertiary)" : "var(--text-primary)",
              opacity: readyCount === 0 ? 0.55 : 1,
              cursor: readyCount === 0 ? "not-allowed" : "pointer",
            }}
          >
            Select Ready Priority Models
          </button>
          <button
            type="button"
            disabled={selectedCount === 0 || syncing}
            onClick={onSyncSelected}
            title={
              selectedCount === 0
                ? readyCount === 0
                  ? "Blocked: resolve missing tables/columns before syncing"
                  : "Check one or more ready models to sync"
                : `Sync ${selectedCount} selected model${selectedCount > 1 ? "s" : ""} now`
            }
            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg font-semibold"
            style={{
              background: selectedCount > 0 && !syncing ? "var(--accent-primary)" : "var(--bg-button)",
              color: selectedCount > 0 && !syncing ? "#ffffff" : "var(--text-tertiary)",
              border: `1px solid ${selectedCount > 0 && !syncing ? "var(--accent-primary)" : "var(--border-main)"}`,
              opacity: selectedCount > 0 && !syncing ? 1 : 0.65,
              cursor: selectedCount > 0 && !syncing ? "pointer" : "not-allowed",
            }}
          >
            <Play size={12} />
            {syncing ? "Queuing…" : selectedCount > 0 ? `Sync Models Now (${selectedCount})` : "Sync Models Now"}
          </button>
          <button
            type="button"
            disabled={scanning}
            onClick={onRescan}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg font-medium"
            style={{ background: "var(--bg-app)", border: "1px solid var(--border-main)", color: "var(--text-primary)" }}
          >
            <RefreshCw size={12} className={scanning ? "animate-spin" : ""} />
            {scanning ? "Scanning…" : "Rescan"}
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3.5 text-xs">
        <button type="button" style={cardBase} onClick={() => onSetFilter("suggested")} className="text-left flex items-center gap-4">
          <RingGauge pct={s.suggested_pct} strokeColor="var(--color-info)" />
          <div className="min-w-0 space-y-0.5">
            <div className="font-medium" style={{ color: "var(--text-secondary)" }}>Priority Models (Top 60%)</div>
            <div className="text-base font-bold" style={{ color: "var(--text-primary)" }}>
              {prioSynced} of {prioModels.length} synced · {prioReady} ready
            </div>
            <div style={{ color: "var(--text-tertiary)" }}>
              {s.suggested_synced ?? 0} of {s.suggested_total ?? 0} measures synced{usageTracked ? "" : ` · Usage ${NOT_TRACKED.toLowerCase()}`}
            </div>
          </div>
        </button>

        <button type="button" style={cardBase} onClick={() => onSetFilter("all")} className="text-left flex items-center gap-4">
          <RingGauge pct={s.all_pct} strokeColor="var(--color-success)" />
          <div className="min-w-0 space-y-0.5">
            <div className="font-medium" style={{ color: "var(--text-secondary)" }}>All Workspace Models</div>
            <div className="text-base font-bold" style={{ color: "var(--text-primary)" }}>
              {allSynced} of {allModels.length} synced
            </div>
            <div style={{ color: "var(--text-tertiary)" }}>
              {s.all_synced ?? 0} of {s.all_total ?? 0} measures synced · Synced = view live (≥1 metric)
            </div>
          </div>
        </button>

        <button type="button" style={cardBase} onClick={() => onSetFilter("missing")} className="text-left flex flex-col justify-between">
          <div className="flex items-center justify-between">
            <span className="font-medium" style={{ color: "var(--text-secondary)" }}>Missing Data Layer</span>
            <span
              className="px-2 py-0.5 rounded-full font-mono font-semibold text-[11px]"
              style={{ background: "var(--color-error-bg)", color: "var(--color-error)" }}
            >
              Filter
            </span>
          </div>
          <div className="mt-2">
            <div className="text-lg font-bold" style={{ color: "var(--text-primary)" }}>
              {s.blocked_models ?? 0} Model{(s.blocked_models ?? 0) === 1 ? "" : "s"} Blocked
            </div>
            <div className="mt-0.5" style={{ color: "var(--text-tertiary)" }}>
              {s.missing_tables_total ?? 0} missing tables · {s.missing_columns_total ?? 0} missing columns
            </div>
          </div>
        </button>

        <button type="button" style={cardBase} onClick={() => onSetFilter("conflicts")} className="text-left flex flex-col justify-between">
          <div className="flex items-center justify-between">
            <span className="font-medium" style={{ color: "var(--text-secondary)" }}>Target Conflicts</span>
            <span
              className="px-2 py-0.5 rounded-full font-mono font-semibold text-[11px]"
              style={{ background: "var(--color-warning-bg)", color: "var(--color-warning)" }}
            >
              Review
            </span>
          </div>
          <div className="mt-2">
            <div className="text-lg font-bold" style={{ color: "var(--text-primary)" }}>
              {s.open_conflicts ?? 0} Open Conflict{(s.open_conflicts ?? 0) === 1 ? "" : "s"}
            </div>
            <div className="mt-0.5" style={{ color: "var(--text-tertiary)" }}>
              Formula Drift &amp; Cross-Model Overlap (per model)
              {(s.not_comparable_count ?? 0) > 0 && ` · ${s.not_comparable_count} not comparable`}
            </div>
          </div>
        </button>
      </div>
      <div className="text-[11px] px-1" style={{ color: "var(--text-tertiary)" }}>
        Note: Deploying views unlocks live target introspection (additional schemas and deployed formulas), which can surface more missing-column or drift findings across the workspace.
      </div>
    </div>
  );
}

