import React from "react";
import { Link } from "react-router-dom";
import { CheckCircle2, AlertCircle, RefreshCw } from "lucide-react";

const INPUT_STYLE = {
  width: "100%",
  padding: "9px 12px",
  borderRadius: 8,
  background: "var(--bg-input)",
  border: "1px solid var(--border-main)",
  color: "var(--text-primary)",
  fontSize: 13,
  outline: "none",
};

const CARD_STYLE = {
  background: "var(--bg-surface)",
  border: "1px solid var(--border-main)",
  borderRadius: 16,
  padding: 20,
  boxShadow: "var(--shadow-card)",
};

export function AdvisorSourceCard({
  options,
  loadingOptions,
  sourceSchemas,
  loadingSourceSchemas,
  form,
  onChange,
  onRefreshOptions,
  status,
}) {
  const workspaces = options?.powerbi_fabric?.workspaces || [];
  const databases = options?.snowflake?.databases || [];
  const catalogs = options?.databricks?.catalogs || [];
  const folders = options?.powerbi_desktop?.folders || [];
  const plat = form.source_platform;

  return (
    <div style={CARD_STYLE} className="space-y-4">
      <div className="flex items-center justify-between pb-3" style={{ borderBottom: "1px solid var(--border-main)" }}>
        <div className="flex items-center gap-3">
          <span className="w-7 h-7 rounded-full flex items-center justify-center font-bold text-xs" style={{ background: "var(--accent-faint)", color: "var(--accent-primary)" }}>
            1
          </span>
          <div>
            <h2 className="text-sm font-semibold" style={{ color: "var(--text-primary)" }}>Select Source</h2>
            <p className="text-xs" style={{ color: "var(--text-secondary)" }}>Choose any source platform and workspace/schema to analyze</p>
          </div>
        </div>
        {status && (
          <span
            role="status"
            aria-live="polite"
            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium"
            style={{ background: status.ok ? "var(--color-success-bg)" : "var(--color-warning-bg)", color: status.ok ? "var(--color-success)" : "var(--color-warning)" }}
          >
            {status.ok ? <CheckCircle2 size={13} /> : <AlertCircle size={13} />}
            {loadingOptions ? "Checking…" : status.ok ? "Connected" : "Not Connected"}
          </span>
        )}
      </div>

      <div className="space-y-3.5 text-xs">
        <div className="space-y-1.5">
          <div className="flex items-center justify-between">
            <label htmlFor="advisor-source-platform" className="block font-medium" style={{ color: "var(--text-primary)" }}>Source Platform</label>
            <button type="button" onClick={onRefreshOptions} className="inline-flex items-center gap-1 text-[11px] hover:underline" style={{ color: "var(--accent-primary)" }}>
              <RefreshCw size={11} className={loadingOptions ? "animate-spin" : ""} /> Refresh Connections
            </button>
          </div>
          <select
            id="advisor-source-platform"
            style={INPUT_STYLE}
            value={plat}
            onChange={(e) => onChange({ source_platform: e.target.value, workspace_id: "", workspace_name: "", source_database: "", source_schema: "" })}
          >
            <option value="">-- Select Source Platform --</option>
            <option value="powerbi_fabric">Microsoft Fabric (Power BI Service)</option>
            <option value="powerbi_desktop">Power BI Desktop (.pbix folder)</option>
            <option value="snowflake">Snowflake (Semantic Views)</option>
            <option value="databricks">Databricks Unity Catalog</option>
          </select>
        </div>

        {plat === "powerbi_fabric" && (
          <>
            <div className="space-y-1.5">
              <label htmlFor="advisor-fabric-workspace" className="block font-medium" style={{ color: "var(--text-primary)" }}>Fabric Workspace</label>
              {workspaces.length > 0 ? (
                <select id="advisor-fabric-workspace"
                  style={INPUT_STYLE}
                  value={form.workspace_id}
                  onChange={(e) => {
                    const ws = workspaces.find((w) => w.id === e.target.value);
                    onChange({ workspace_id: e.target.value, workspace_name: ws?.name || e.target.value });
                  }}
                >
                  <option value="">-- Select a Fabric Workspace --</option>
                  {workspaces.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
                </select>
              ) : (
                <input id="advisor-fabric-workspace" type="text" style={INPUT_STYLE} placeholder="Enter Fabric Workspace ID" value={form.workspace_id} onChange={(e) => onChange({ workspace_id: e.target.value, workspace_name: e.target.value })} />
              )}
            </div>
            <div className="space-y-1.5">
              <label htmlFor="advisor-usage-ranking-window" className="block font-medium" style={{ color: "var(--text-primary)" }}>Usage Ranking Window</label>
              <select id="advisor-usage-ranking-window" style={INPUT_STYLE} value={form.usage_window_days} onChange={(e) => onChange({ usage_window_days: Number(e.target.value) })}>
                <option value={90}>Last 90 Days (Recommended)</option>
                <option value={30}>Last 30 Days</option>
                <option value={180}>Last 180 Days</option>
              </select>
              <div className="text-[11px]" style={{ color: "var(--text-tertiary)" }}>
                If usage telemetry is untracked by the workspace, models rank by size (measures × 4 + tables × 2).
              </div>
            </div>
          </>
        )}

        {plat === "powerbi_desktop" && (
          <div className="space-y-1.5">
            <label htmlFor="advisor-local-pbix-pbip-folder" className="block font-medium" style={{ color: "var(--text-primary)" }}>Local PBIX / PBIP Folder</label>
            {folders.length > 0 ? (
              <select id="advisor-local-pbix-pbip-folder" style={{ ...INPUT_STYLE, fontFamily: "monospace" }} value={form.workspace_id} onChange={(e) => onChange({ workspace_id: e.target.value, workspace_name: e.target.value })}>
                <option value="">-- Select Saved Folder --</option>
                {folders.map((f) => <option key={f.folder_id} value={f.folder_path}>{f.label} ({f.folder_path})</option>)}
              </select>
            ) : (
              <input id="advisor-local-pbix-pbip-folder" type="text" style={{ ...INPUT_STYLE, fontFamily: "monospace" }} placeholder="e.g. Examples/powerbi" value={form.workspace_id} onChange={(e) => onChange({ workspace_id: e.target.value, workspace_name: e.target.value })} />
            )}
          </div>
        )}

        {(plat === "snowflake" || plat === "databricks") && (
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <label htmlFor="advisor-source-container" className="block font-medium" style={{ color: "var(--text-primary)" }}>{plat === "databricks" ? "Source Catalog" : "Source Database"}</label>
              {(plat === "snowflake" ? databases : catalogs).length > 0 ? (
                <select id="advisor-source-container" style={{ ...INPUT_STYLE, fontFamily: "monospace" }} value={form.source_database} onChange={(e) => onChange({ source_database: e.target.value, source_schema: "" })}>
                  <option value="">-- Select --</option>
                  {(plat === "snowflake" ? databases : catalogs).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
                </select>
              ) : (
                <input id="advisor-source-container" type="text" style={{ ...INPUT_STYLE, fontFamily: "monospace" }} placeholder={plat === "databricks" ? "Catalog" : "Database"} value={form.source_database} onChange={(e) => onChange({ source_database: e.target.value })} />
              )}
            </div>
            <div className="space-y-1.5">
              <label htmlFor="advisor-source-schema" className="block font-medium" style={{ color: "var(--text-primary)" }}>Source Schema {loadingSourceSchemas ? "(loading…)" : ""}</label>
              {sourceSchemas.length > 0 ? (
                <select id="advisor-source-schema" style={{ ...INPUT_STYLE, fontFamily: "monospace" }} value={form.source_schema} onChange={(e) => onChange({ source_schema: e.target.value })}>
                  <option value="">-- Select Schema --</option>
                  {sourceSchemas.map((s) => <option key={s} value={s}>{s}</option>)}
                </select>
              ) : (
                <input id="advisor-source-schema" type="text" style={{ ...INPUT_STYLE, fontFamily: "monospace" }} placeholder="Schema" value={form.source_schema} onChange={(e) => onChange({ source_schema: e.target.value })} />
              )}
            </div>
          </div>
        )}

        {status && !status.ok && status.err && (
          <div className="text-[11px] flex items-center justify-between gap-2" style={{ color: "var(--color-warning)" }}>
            <span className="truncate">{status.err}</span>
            <Link to="/settings" className="underline shrink-0" style={{ color: "var(--accent-primary)" }}>Settings</Link>
          </div>
        )}
      </div>
    </div>
  );
}

export function AdvisorTargetCard({ options, loadingOptions, schemas, loadingSchemas, form, onChange, status }) {
  const workspaces = options?.powerbi_fabric?.workspaces || [];
  const databases = options?.snowflake?.databases || [];
  const warehouses = options?.snowflake?.warehouses || [];
  const catalogs = options?.databricks?.catalogs || [];
  const plat = form.target_platform;

  return (
    <div style={CARD_STYLE} className="space-y-4">
      <div className="flex items-center justify-between pb-3" style={{ borderBottom: "1px solid var(--border-main)" }}>
        <div className="flex items-center gap-3">
          <span className="w-7 h-7 rounded-full flex items-center justify-center font-bold text-xs" style={{ background: "var(--accent-faint)", color: "var(--accent-primary)" }}>2</span>
          <div>
            <h2 className="text-sm font-semibold" style={{ color: "var(--text-primary)" }}>Select Target</h2>
            <p className="text-xs" style={{ color: "var(--text-secondary)" }}>Checks existing tables, columns, and deployed views on this target</p>
          </div>
        </div>
        {status && (
          <span
            role="status"
            aria-live="polite"
            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium"
            style={{ background: status.ok ? "var(--color-success-bg)" : "var(--color-warning-bg)", color: status.ok ? "var(--color-success)" : "var(--color-warning)" }}
          >
            {status.ok ? <CheckCircle2 size={13} /> : <AlertCircle size={13} />}
            {loadingOptions ? "Checking…" : status.ok ? "Connected" : "Not Connected"}
          </span>
        )}
      </div>

      <div className="space-y-3.5 text-xs">
        <div className="space-y-1.5">
          <label htmlFor="advisor-target-platform" className="block font-medium" style={{ color: "var(--text-primary)" }}>Target Platform</label>
          <select id="advisor-target-platform"
            style={INPUT_STYLE}
            value={plat}
            onChange={(e) => onChange({ target_platform: e.target.value, target_database: "", target_schema: "", target_warehouse: "" })}
          >
            <option value="">-- Select Target Platform --</option>
            <option value="snowflake">Snowflake (Cortex Semantic Views)</option>
            <option value="databricks">Databricks Unity Catalog (Metric Views)</option>
            <option value="powerbi_fabric">Microsoft Fabric (Power BI Service)</option>
          </select>
        </div>

        {(plat === "snowflake" || plat === "databricks") && (
          <>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div className="space-y-1.5">
                <label htmlFor="advisor-target-container" className="block font-medium" style={{ color: "var(--text-primary)" }}>{plat === "databricks" ? "Target Catalog" : "Target Database"}</label>
                {(plat === "snowflake" ? databases : catalogs).length > 0 ? (
                  <select id="advisor-target-container" style={{ ...INPUT_STYLE, fontFamily: "monospace" }} value={form.target_database} onChange={(e) => onChange({ target_database: e.target.value, target_schema: "" })}>
                    <option value="">-- Select --</option>
                    {(plat === "snowflake" ? databases : catalogs).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
                  </select>
                ) : (
                  <input id="advisor-target-container" type="text" style={{ ...INPUT_STYLE, fontFamily: "monospace" }} placeholder={plat === "databricks" ? "e.g. main" : "e.g. SEMABRIDGE"} value={form.target_database} onChange={(e) => onChange({ target_database: e.target.value })} />
                )}
              </div>
              <div className="space-y-1.5">
                <label htmlFor="advisor-target-schema" className="block font-medium" style={{ color: "var(--text-primary)" }}>Target Schema {loadingSchemas ? "(loading…)" : ""}</label>
                {schemas.length > 0 ? (
                  <select id="advisor-target-schema" style={{ ...INPUT_STYLE, fontFamily: "monospace" }} value={form.target_schema} onChange={(e) => onChange({ target_schema: e.target.value })}>
                    <option value="">-- Select Schema --</option>
                    {schemas.map((s) => <option key={s} value={s}>{s}</option>)}
                  </select>
                ) : (
                  <input id="advisor-target-schema" type="text" style={{ ...INPUT_STYLE, fontFamily: "monospace" }} placeholder="e.g. SEMABRIDGE_WORKSPACE" value={form.target_schema} onChange={(e) => onChange({ target_schema: e.target.value })} />
                )}
              </div>
            </div>

            {plat === "snowflake" && (
              <div className="space-y-1.5">
                <label htmlFor="advisor-target-warehouse" className="block font-medium" style={{ color: "var(--text-primary)" }}>Warehouse (Optional — metadata scan runs warehouse-free)</label>
                {warehouses.length > 0 ? (
                  <select id="advisor-target-warehouse" style={{ ...INPUT_STYLE, fontFamily: "monospace" }} value={form.target_warehouse} onChange={(e) => onChange({ target_warehouse: e.target.value })}>
                    <option value="">Auto / Warehouse-Free SHOW COLUMNS</option>
                    {warehouses.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
                  </select>
                ) : (
                  <input id="advisor-target-warehouse" type="text" style={{ ...INPUT_STYLE, fontFamily: "monospace" }} placeholder="Optional warehouse" value={form.target_warehouse} onChange={(e) => onChange({ target_warehouse: e.target.value })} />
                )}
              </div>
            )}
          </>
        )}

        {plat === "powerbi_fabric" && (
          <div className="space-y-1.5">
            <label htmlFor="advisor-target-fabric-workspace" className="block font-medium" style={{ color: "var(--text-primary)" }}>Target Fabric Workspace</label>
            {workspaces.length > 0 ? (
              <select id="advisor-target-fabric-workspace"
                style={INPUT_STYLE}
                value={form.target_database}
                onChange={(e) => {
                  const ws = workspaces.find((w) => w.id === e.target.value);
                  onChange({ target_database: e.target.value, target_schema: ws?.name || e.target.value });
                }}
              >
                <option value="">-- Select Workspace --</option>
                {workspaces.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
              </select>
            ) : (
              <input id="advisor-target-fabric-workspace" type="text" style={INPUT_STYLE} placeholder="Enter Target Fabric Workspace ID" value={form.target_database} onChange={(e) => onChange({ target_database: e.target.value, target_schema: e.target.value })} />
            )}
          </div>
        )}

        {status && !status.ok && status.err && (
          <div className="text-[11px] flex items-center justify-between gap-2" style={{ color: "var(--color-warning)" }}>
            <span className="truncate">{status.err}</span>
            <Link to="/settings" className="underline shrink-0" style={{ color: "var(--accent-primary)" }}>Settings</Link>
          </div>
        )}
      </div>
    </div>
  );
}

