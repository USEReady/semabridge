import React, { useState } from "react";
import { CheckCircle2, AlertTriangle, XCircle, ChevronDown, ChevronRight, Search } from "lucide-react";
import { NOT_TRACKED, formatUsageCount, isUsageTracked } from "../../lib/advisorUsage";

export function AdvisorModelInspector({
  model,
  usageWindowDays = 90,
  onSyncSingle,
  onToggleConflict,
  syncing,
}) {
  const [tab, setTab] = useState("data");
  const [measureFilter, setMeasureFilter] = useState("all");
  const usageTracked = isUsageTracked(model);
  const [measureQuery, setMeasureQuery] = useState("");
  const [expandedMeasure, setExpandedMeasure] = useState(null);
  const [expandedTable, setExpandedTable] = useState(null);

  if (!model) {
    return (
      <div
        className="rounded-xl p-8 text-center text-xs"
        style={{ background: "var(--bg-surface)", border: "1px solid var(--border-main)", color: "var(--text-secondary)" }}
      >
        Select a model on the left to inspect its target tables, columns, measures, and conflicts.
      </div>
    );
  }

  const missingTables = model.missing_tables || [];
  const missingCols = model.missing_columns || [];
  const tables = model.tables || [];
  const allMeasures = model.all_measures || [];
  const conflicts = model.conflicts || [];
  const openConflicts = conflicts.filter((c) => !c.resolved).length;
  const blocked = !model.ready_to_sync;

  const q = measureQuery.trim().toLowerCase();
  const filteredMeasures = allMeasures.filter((ms) => {
    if (measureFilter === "pending" && ms.status !== "pending") return false;
    if (measureFilter === "synced" && ms.status !== "synced") return false;
    if (q && !ms.name.toLowerCase().includes(q) && !(ms.table || "").toLowerCase().includes(q)) return false;
    return true;
  });

  const pendingCount = allMeasures.filter((ms) => ms.status === "pending").length;
  const syncedCount = allMeasures.filter((ms) => ms.status === "synced").length;

  const verdict = blocked
    ? { bg: "var(--color-error-bg)", border: "var(--color-error)", color: "var(--color-error)" }
    : openConflicts > 0
      ? { bg: "var(--color-warning-bg)", border: "var(--color-warning)", color: "var(--color-warning)" }
      : { bg: "var(--color-success-bg)", border: "var(--color-success)", color: "var(--color-success)" };

  return (
    <div
      className="rounded-xl p-5 space-y-4 text-xs"
      style={{ background: "var(--bg-surface)", border: "1px solid var(--border-main)", boxShadow: "var(--shadow-card)" }}
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-base font-semibold truncate" style={{ color: "var(--text-primary)" }}>
            {model.name}
          </h2>
          <div className="font-mono text-[11px] mt-0.5 break-all" style={{ color: "var(--text-tertiary)" }}>
            {model.target_view_name}
          </div>
          <div className="flex flex-wrap items-center gap-2 mt-2 text-[11px]">
            <span className="px-2 py-0.5 rounded-md font-mono" style={{ background: "var(--bg-app)", border: "1px solid var(--border-main)", color: "var(--text-primary)" }}>
              Views ({usageWindowDays}d): <strong>{usageTracked ? formatUsageCount(model.views_window) : NOT_TRACKED}</strong>
            </span>
            <span className="px-2 py-0.5 rounded-md font-mono" style={{ background: "var(--bg-app)", border: "1px solid var(--border-main)", color: "var(--text-primary)" }}>
              Users: <strong>{usageTracked ? formatUsageCount(model.users_window) : NOT_TRACKED}</strong>
            </span>
            <span className="px-2 py-0.5 rounded-md font-mono" style={{ background: "var(--bg-app)", border: "1px solid var(--border-main)", color: "var(--text-secondary)" }}>
              Last Activity: <strong style={{ color: "var(--text-primary)" }}>{model.last_viewed || "Unknown"}</strong>
            </span>
            <span
              className="px-2 py-0.5 rounded-md font-mono"
              style={{ background: "var(--bg-app)", border: "1px solid var(--border-main)", color: "var(--text-secondary)" }}
              title="Priority score = (users × 12) + (views × 1) + (measures × 4) + (tables × 2)"
            >
              Score: <strong style={{ color: "var(--text-primary)" }}>{model.priority_score ?? 0}</strong>{" "}
              ({usageTracked ? `${model.users_window ?? 0}u×12 + ${model.views_window ?? 0}v×1 + ` : ""}
              {model.total_measures ?? 0}m×4 + {tables.length}t×2)
            </span>
          </div>
        </div>
        <button
          type="button"
          disabled={blocked || syncing}
          onClick={() => onSyncSingle(model.id)}
          className="px-4 py-2 rounded-lg font-semibold shrink-0"
          style={{
            background: blocked ? "var(--bg-button)" : "var(--accent-primary)",
            color: blocked ? "var(--text-tertiary)" : "#ffffff",
            border: `1px solid ${blocked ? "var(--border-main)" : "var(--accent-primary)"}`,
            opacity: blocked ? 0.65 : 1,
            cursor: blocked || syncing ? "not-allowed" : "pointer",
          }}
        >
          {blocked ? "Blocked by Missing Data" : model.sync_pct > 0 ? "Re-Sync Model →" : "Sync Model →"}
        </button>
      </div>

      <div
        className="p-3.5 rounded-xl flex items-start gap-2.5"
        style={{ background: verdict.bg, border: `1px solid ${verdict.border}` }}
      >
        {blocked ? (
          <XCircle size={15} className="shrink-0 mt-0.5" style={{ color: verdict.color }} />
        ) : openConflicts > 0 ? (
          <AlertTriangle size={15} className="shrink-0 mt-0.5" style={{ color: verdict.color }} />
        ) : (
          <CheckCircle2 size={15} className="shrink-0 mt-0.5" style={{ color: verdict.color }} />
        )}
        <div style={{ color: "var(--text-primary)" }}>
          {model.definition_error ? (
            <><strong style={{ color: verdict.color }}>Extraction Error: </strong>{model.definition_error}</>
          ) : blocked ? (
            <><strong style={{ color: verdict.color }}>Action Needed Before Sync: </strong>{missingTables.length} missing table{missingTables.length === 1 ? "" : "s"} and {missingCols.length} missing column{missingCols.length === 1 ? "" : "s"} on target.</>
          ) : openConflicts > 0 ? (
            <><strong style={{ color: verdict.color }}>Data Layer Ready · {openConflicts} Conflict{openConflicts === 1 ? "" : "s"}: </strong>All target tables and columns exist. Review conflicts below.</>
          ) : (
            <><strong style={{ color: verdict.color }}>Ready for Clean Sync: </strong>All {tables.length} required tables and columns are present on target.</>
          )}
        </div>
      </div>

      <div className="flex flex-wrap gap-1.5 pb-2.5" style={{ borderBottom: "1px solid var(--border-main)" }}>
        {[
          ["data", `Tables & Columns (${missingTables.length + missingCols.length} missing)`],
          ["measures", `All Measures (${allMeasures.length} · ${model.sync_pct}%)`],
          ["conflicts", `Conflicts (${openConflicts})`],
        ].map(([id, label]) => (
          <button
            key={id}
            type="button"
            onClick={() => setTab(id)}
            className="px-3 py-1.5 rounded-lg font-medium transition-colors"
            style={{
              background: tab === id ? "var(--accent-faint)" : "transparent",
              color: tab === id ? "var(--accent-primary)" : "var(--text-secondary)",
            }}
          >
            {label}
          </button>
        ))}
      </div>

      {tab === "data" && (
        <div className="space-y-4">
          {missingTables.length > 0 && (
            <div className="space-y-2">
              <div className="font-semibold" style={{ color: "var(--color-error)" }}>
                Missing Tables ({missingTables.length})
              </div>
              {missingTables.map((t) => (
                <div key={t} className="p-2.5 rounded-lg flex items-center justify-between" style={{ background: "var(--bg-app)", border: "1px solid var(--color-error)" }}>
                  <span className="font-mono font-semibold" style={{ color: "var(--text-primary)" }}>{t}</span>
                  <span className="font-mono text-[11px]" style={{ color: "var(--color-error)" }}>Table Missing</span>
                </div>
              ))}
            </div>
          )}

          {missingCols.length > 0 && (
            <div className="space-y-2">
              <div className="font-semibold" style={{ color: "var(--color-warning)" }}>
                Missing Columns ({missingCols.length})
              </div>
              {missingCols.map((c, idx) => (
                <div key={`${c.table}.${c.column}-${idx}`} className="p-2.5 rounded-lg space-y-1" style={{ background: "var(--bg-app)", border: "1px solid var(--border-main)" }}>
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono font-semibold" style={{ color: "var(--text-primary)" }}>{c.table}.{c.column}</span>
                    <span className="font-mono text-[11px]" style={{ color: "var(--color-warning)" }}>Column Missing</span>
                  </div>
                  {c.required_by?.length > 0 && (
                    <div className="text-[11px]" style={{ color: "var(--text-tertiary)" }}>Required by: {c.required_by.join(", ")}</div>
                  )}
                </div>
              ))}
            </div>
          )}

          <div className="space-y-2">
            <div className="font-semibold" style={{ color: "var(--text-primary)" }}>Model Tables ({tables.length})</div>
            <div className="space-y-1.5 max-h-80 overflow-y-auto pr-1">
              {tables.map((t) => {
                const isOpen = expandedTable === t.name;
                return (
                  <div key={t.name} className="rounded-lg overflow-hidden" style={{ background: "var(--bg-app)", border: "1px solid var(--border-main)" }}>
                    <button type="button" onClick={() => setExpandedTable(isOpen ? null : t.name)} className="w-full px-3 py-2 flex items-center justify-between gap-2 text-left">
                      <div className="flex items-center gap-2 min-w-0">
                        {isOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                        <span className="font-mono font-medium truncate" style={{ color: "var(--text-primary)" }}>{t.name}</span>
                      </div>
                      <span
                        className="font-mono text-[11px] shrink-0"
                        style={{ color: t.status === "missing" ? "var(--color-error)" : t.missing_columns?.length ? "var(--color-warning)" : "var(--color-success)" }}
                      >
                        {t.status === "missing" ? "Missing" : t.missing_columns?.length ? `${t.present_columns.length}/${t.column_count} cols` : `✓ ${t.column_count} cols`}
                      </span>
                    </button>
                    {isOpen && (
                      <div className="px-3 pb-3 pt-1 flex flex-wrap gap-1.5" style={{ borderTop: "1px solid var(--border-main)" }}>
                        {(t.present_columns || []).map((col) => (
                          <span key={`p-${col}`} className="px-2 py-0.5 rounded font-mono text-[11px]" style={{ background: "var(--color-success-bg)", color: "var(--color-success)" }}>✓ {col}</span>
                        ))}
                        {(t.missing_columns || []).map((col) => (
                          <span key={`m-${col}`} className="px-2 py-0.5 rounded font-mono text-[11px]" style={{ background: "var(--color-error-bg)", color: "var(--color-error)" }}>✕ {col}</span>
                        ))}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      )}

      {tab === "measures" && (
        <div className="space-y-3">
          <div className="p-3.5 rounded-lg space-y-2" style={{ background: "var(--bg-app)", border: "1px solid var(--border-main)" }}>
            <div className="flex justify-between font-mono">
              <span style={{ color: "var(--text-primary)" }}>Synced: <strong>{model.deployed_measures} / {model.total_measures} measures</strong></span>
              <span className="font-bold" style={{ color: "var(--color-info)" }}>{model.sync_pct}%</span>
            </div>
            <div className="w-full h-2 rounded-full overflow-hidden" style={{ background: "var(--border-main)" }}>
              <div className="h-full" style={{ width: `${model.sync_pct}%`, background: model.sync_pct === 100 ? "var(--color-success)" : "var(--color-info)" }} />
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex gap-1">
              {[["all", `All (${allMeasures.length})`], ["pending", `Pending (${pendingCount})`], ["synced", `Synced (${syncedCount})`]].map(([id, lbl]) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => setMeasureFilter(id)}
                  className="px-2.5 py-1 rounded-md text-[11px] font-medium"
                  style={{
                    background: measureFilter === id ? "var(--accent-faint)" : "var(--bg-app)",
                    color: measureFilter === id ? "var(--accent-primary)" : "var(--text-secondary)",
                    border: "1px solid var(--border-main)",
                  }}
                >
                  {lbl}
                </button>
              ))}
            </div>
            <div className="relative">
              <Search size={12} className="absolute left-2.5 top-2" style={{ color: "var(--text-tertiary)" }} />
              <input aria-label="Filter measures"
                type="text"
                value={measureQuery}
                onChange={(e) => setMeasureQuery(e.target.value)}
                placeholder="Filter measures…"
                className="pl-7 pr-2.5 py-1 rounded-md text-xs"
                style={{ background: "var(--bg-input)", border: "1px solid var(--border-main)", color: "var(--text-primary)", outline: "none" }}
              />
            </div>
          </div>

          <div className="space-y-1.5 max-h-96 overflow-y-auto pr-1">
            {filteredMeasures.length === 0 ? (
              <div className="p-4 text-center rounded-lg" style={{ background: "var(--bg-app)", color: "var(--text-secondary)" }}>No measures match this filter.</div>
            ) : (
              filteredMeasures.map((ms) => {
                const key = `${ms.table}.${ms.name}`;
                const isOpen = expandedMeasure === key;
                return (
                  <div key={key} className="rounded-lg overflow-hidden" style={{ background: "var(--bg-app)", border: "1px solid var(--border-main)" }}>
                    <button type="button" onClick={() => setExpandedMeasure(isOpen ? null : key)} className="w-full px-3 py-2 flex items-center justify-between gap-2 text-left">
                      <div className="flex items-center gap-2 min-w-0">
                        {isOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                        <span className="font-mono font-medium truncate" style={{ color: "var(--text-primary)" }}>{ms.name}</span>
                        {ms.table && <span className="text-[11px] truncate" style={{ color: "var(--text-tertiary)" }}>({ms.table})</span>}
                      </div>
                      <div className="flex items-center gap-1.5 shrink-0">
                        {ms.comparison_status === "not_comparable" && (
                          <span className="px-2 py-0.5 rounded-full text-[11px] font-medium" style={{ background: "var(--bg-surface)", color: "var(--text-tertiary)", border: "1px solid var(--border-main)" }}>
                            Not Comparable
                          </span>
                        )}
                        <span
                          className="px-2 py-0.5 rounded-full text-[11px] font-medium"
                          style={{
                            background: ms.status === "synced" ? "var(--color-success-bg)" : "var(--color-warning-bg)",
                            color: ms.status === "synced" ? "var(--color-success)" : "var(--color-warning)",
                          }}
                        >
                          {ms.status === "synced" ? "Synced" : "Pending"}
                        </span>
                      </div>
                    </button>
                    {isOpen && (
                      <div className="px-3 pb-3 pt-2 space-y-2" style={{ borderTop: "1px solid var(--border-main)" }}>
                        <pre className="p-2 rounded text-[11px] font-mono overflow-x-auto whitespace-pre-wrap" style={{ background: "var(--bg-surface)", color: "var(--text-primary)" }}>
                          {ms.expression || "—"}
                        </pre>
                        {ms.target_expression && (
                          <pre className="p-2 rounded text-[11px] font-mono overflow-x-auto whitespace-pre-wrap" style={{ background: "var(--bg-surface)", color: "var(--color-success)" }}>
                            {ms.target_expression}
                          </pre>
                        )}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </div>
      )}

      {tab === "conflicts" && (
        <div className="space-y-2.5">
          {conflicts.length === 0 ? (
            <div className="p-3.5 rounded-lg" style={{ background: "var(--bg-app)", border: "1px solid var(--border-main)", color: "var(--color-success)" }}>
              ✓ Zero formula drift, cross-model overlap, or schema conflicts detected.
            </div>
          ) : (
            conflicts.map((cf) => (
              <div
                key={cf.id}
                className="p-3.5 rounded-lg space-y-2.5"
                style={{ background: "var(--bg-app)", border: `1px solid ${cf.resolved ? "var(--color-success)" : "var(--color-warning)"}` }}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="px-2 py-0.5 rounded font-mono font-semibold text-[11px]" style={{ background: "var(--color-warning-bg)", color: "var(--color-warning)" }}>{cf.type}</span>
                    <strong style={{ color: "var(--text-primary)" }}>{cf.item}</strong>
                  </div>
                  <button
                    type="button"
                    onClick={() => onToggleConflict(cf.id, !cf.resolved)}
                    title="Records review acknowledgment in this assessment only; does not alter SyncEngine compilation."
                    className="px-3 py-1.5 rounded-lg font-semibold text-[11px]"
                    style={{
                      background: cf.resolved ? "var(--color-success-bg)" : "var(--bg-surface)",
                      color: cf.resolved ? "var(--color-success)" : "var(--text-primary)",
                      border: `1px solid ${cf.resolved ? "var(--color-success)" : "var(--border-main)"}`,
                    }}
                  >
                    {cf.resolved ? "✓ Acknowledged (Note Only)" : "Acknowledge (Note Only)"}
                  </button>
                </div>
                <div style={{ color: "var(--text-secondary)" }}>{cf.detail}</div>
                <div className="flex flex-wrap items-center gap-2 pt-1 text-[11px]">
                  <select
                    disabled
                    value={cf.canonical_choice || ""}
                    aria-label={`Canonical choice for ${cf.item}`}
                    className="rounded px-2 py-1 opacity-60 cursor-not-allowed"
                    style={{ background: "var(--bg-surface)", color: "var(--text-secondary)", border: "1px solid var(--border-main)" }}
                  >
                    <option value="">Canonical override unavailable</option>
                    <option value="source">Use Source</option>
                    <option value="target">Use Target</option>
                  </select>
                  <span style={{ color: "var(--text-muted)" }}>
                    Unavailable: canonical_choice is not yet wired to SyncEngine deployment.
                  </span>
                </div>
              </div>
            ))
          )}
        </div>
      )}
    </div>
  );
}

