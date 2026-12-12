import React from "react";
import { ArrowRight, AlertCircle, RefreshCw, Clock } from "lucide-react";
import { AdvisorSourceCard, AdvisorTargetCard } from "./AdvisorPlatformCards";
import { PLATFORM_LABELS } from "../../lib/platformLabels";

export function AdvisorSetupStep({
  options,
  loadingOptions,
  schemas,
  loadingSchemas,
  sourceSchemas,
  loadingSourceSchemas,
  form,
  onChange,
  onRefreshOptions,
  onScan,
  scanning,
  scanError,
  recentAssessments,
  onOpenAssessment,
}) {
  const fabric = options?.powerbi_fabric || {};
  const snowflake = options?.snowflake || {};
  const databricks = options?.databricks || {};
  const workspaces = fabric.workspaces || [];

  const srcPlat = form.source_platform;
  const tgtPlat = form.target_platform;

  const statusFor = (plat) => {
    if (!plat) return null;
    if (plat === "powerbi_fabric") return { ok: fabric.connected, err: fabric.error };
    if (plat === "snowflake") return { ok: snowflake.connected, err: snowflake.error };
    if (plat === "databricks") return { ok: databricks.connected, err: databricks.error };
    return { ok: true, err: null };
  };

  const srcReady = Boolean(
    srcPlat &&
      ((srcPlat === "powerbi_fabric" && form.workspace_id?.trim()) ||
        (srcPlat === "powerbi_desktop" && form.workspace_id?.trim()) ||
        ((srcPlat === "snowflake" || srcPlat === "databricks") &&
          form.source_database?.trim() &&
          form.source_schema?.trim()))
  );

  const tgtReady = Boolean(
    tgtPlat &&
      (((tgtPlat === "snowflake" || tgtPlat === "databricks") &&
        form.target_database?.trim() &&
        form.target_schema?.trim()) ||
        (tgtPlat === "powerbi_fabric" && form.target_database?.trim()))
  );

  const canScan = srcReady && tgtReady;

  const srcSummary = !srcPlat
    ? "Select a Source Platform"
    : srcPlat === "powerbi_fabric"
      ? `${PLATFORM_LABELS.powerbi_fabric} · ${workspaces.find((w) => w.id === form.workspace_id)?.name || form.workspace_name || form.workspace_id || "Select workspace"}`
      : srcPlat === "powerbi_desktop"
        ? `${PLATFORM_LABELS.powerbi_desktop} · ${form.workspace_id || "Select folder"}`
        : `${PLATFORM_LABELS[srcPlat] || srcPlat} · ${(form.source_database || "DB").toUpperCase()}.${(form.source_schema || "SCHEMA").toUpperCase()}`;

  const tgtSummary = !tgtPlat
    ? "Select a Target Platform"
    : tgtPlat === "powerbi_fabric"
      ? `${PLATFORM_LABELS.powerbi_fabric} · ${workspaces.find((w) => w.id === form.target_database)?.name || form.target_schema || form.target_database || "Select workspace"}`
      : `${PLATFORM_LABELS[tgtPlat] || tgtPlat} · ${(form.target_database || "DB").toUpperCase()}.${(form.target_schema || "SCHEMA").toUpperCase()}`;

  return (
    <div className="space-y-5">
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <AdvisorSourceCard
          options={options}
          loadingOptions={loadingOptions}
          sourceSchemas={sourceSchemas}
          loadingSourceSchemas={loadingSourceSchemas}
          form={form}
          onChange={onChange}
          onRefreshOptions={onRefreshOptions}
          status={statusFor(srcPlat)}
        />
        <AdvisorTargetCard
          options={options}
          loadingOptions={loadingOptions}
          schemas={schemas}
          loadingSchemas={loadingSchemas}
          form={form}
          onChange={onChange}
          status={statusFor(tgtPlat)}
        />
      </div>

      <div
        className="rounded-2xl p-4 flex flex-wrap items-center justify-between gap-4 text-xs"
        style={{ background: "var(--bg-surface)", border: "1px solid var(--border-focus)", boxShadow: "var(--shadow-card)" }}
      >
        <div className="space-y-1">
          <div className="font-semibold flex flex-wrap items-center gap-2" style={{ color: "var(--text-primary)" }}>
            <span>{srcSummary}</span>
            <ArrowRight size={14} style={{ color: "var(--accent-primary)" }} />
            <span className="font-mono">{tgtSummary}</span>
          </div>
          <div style={{ color: "var(--text-secondary)" }}>
            Metadata-only SIR scan · Ranks models by priority, checks target tables &amp; columns, lists every measure, and flags conflicts.
          </div>
        </div>

        <button
          type="button"
          disabled={!canScan || scanning}
          onClick={onScan}
          className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl font-semibold text-xs transition-opacity"
          style={{
            background: canScan && !scanning ? "var(--accent-primary)" : "var(--bg-button)",
            color: canScan && !scanning ? "#ffffff" : "var(--text-tertiary)",
            cursor: canScan && !scanning ? "pointer" : "not-allowed",
          }}
        >
          {scanning ? <RefreshCw size={14} className="animate-spin" /> : null}
          {scanning ? "Scanning Workspace…" : "Scan & Build Plan →"}
        </button>
      </div>

      {scanError && (
        <div
          className="rounded-xl p-3.5 text-xs flex items-start gap-2.5"
          style={{ background: "var(--color-error-bg)", border: "1px solid var(--color-error)", color: "var(--color-error)" }}
        >
          <AlertCircle size={15} className="shrink-0 mt-0.5" />
          <div>{scanError}</div>
        </div>
      )}

      {recentAssessments?.length > 0 && (
        <div
          className="rounded-2xl p-5 space-y-3 text-xs"
          style={{ background: "var(--bg-surface)", border: "1px solid var(--border-main)", boxShadow: "var(--shadow-card)" }}
        >
          <div className="flex items-center gap-2 font-semibold" style={{ color: "var(--text-primary)" }}>
            <Clock size={14} style={{ color: "var(--text-secondary)" }} />
            Recent Workspace Scans
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2.5">
            {recentAssessments.slice(0, 6).map((item) => (
              <button
                key={item.assessment_id}
                type="button"
                onClick={() => onOpenAssessment(item)}
                className="text-left p-3 rounded-xl transition-colors"
                style={{ background: "var(--bg-app)", border: "1px solid var(--border-main)" }}
              >
                <div className="font-semibold truncate" style={{ color: "var(--text-primary)" }}>
                  {PLATFORM_LABELS[item.source_platform] || item.source_platform} · {item.workspace_name}
                </div>
                <div className="font-mono text-[11px] truncate mt-0.5" style={{ color: "var(--text-secondary)" }}>
                  → {PLATFORM_LABELS[item.target_platform] || item.target_platform} · {item.target_database}{item.target_schema ? `.${item.target_schema}` : ""}
                </div>
                <div className="flex items-center justify-between mt-2 text-[11px]" style={{ color: "var(--text-tertiary)" }}>
                  <span>{item.summary?.all_total ?? 0} measures · {item.summary?.suggested_pct ?? 0}% priority synced</span>
                  <span style={{ color: "var(--accent-primary)" }}>Open →</span>
                </div>
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
