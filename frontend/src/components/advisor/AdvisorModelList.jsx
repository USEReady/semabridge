import React from "react";
import { NOT_TRACKED, formatUsageCount, isUsageTracked } from "../../lib/advisorUsage";
import { activateOnKey } from "../../lib/a11y";

export function AdvisorModelList({
  models,
  activeModelId,
  checkedIds,
  onSelectModel,
  onToggleCheck,
}) {
  return (
    <div
      className="rounded-xl overflow-hidden"
      style={{ background: "var(--bg-surface)", border: "1px solid var(--border-main)", boxShadow: "var(--shadow-card)" }}
    >
      <div className="px-4 py-3 flex items-center justify-between text-xs" style={{ borderBottom: "1px solid var(--border-main)" }}>
        <span className="font-semibold" style={{ color: "var(--text-primary)" }}>Models by Priority</span>
        <span className="font-mono" style={{ color: "var(--text-tertiary)" }}>{models.length} shown</span>
      </div>
      <div className="max-h-[560px] overflow-y-auto">
        {models.length === 0 ? (
          <div className="p-6 text-center text-xs" style={{ color: "var(--text-secondary)" }}>
            No models match this filter.
          </div>
        ) : (
          models.map((m) => {
            const isActive = activeModelId === m.id;
            const isChecked = checkedIds.includes(m.id);
            const openConf = (m.conflicts || []).filter((c) => !c.resolved && c.type !== "Not Comparable").length;
            const notComp = (m.conflicts || []).filter((c) => !c.resolved && c.type === "Not Comparable").length;
            const pill = m.sync_pct === 100
              ? { text: "Synced 100%", bg: "var(--color-success-bg)", fg: "var(--color-success)" }
              : m.sync_pct > 0
                ? { text: `${m.sync_pct}% Synced`, bg: "var(--color-warning-bg)", fg: "var(--color-warning)" }
                : !m.ready_to_sync
                  ? { text: "Missing Data", bg: "var(--color-error-bg)", fg: "var(--color-error)" }
                  : m.suggested
                    ? { text: "Ready", bg: "var(--accent-faint)", fg: "var(--accent-primary)" }
                    : { text: isUsageTracked(m) ? "Low Usage" : "Not Prioritised", bg: "var(--bg-app)", fg: "var(--text-tertiary)" };

            return (
              <div
                key={m.id}
                role="button"
                tabIndex={0}
                aria-pressed={isActive}
                onClick={() => onSelectModel(m.id)}
                onKeyDown={activateOnKey(() => onSelectModel(m.id))}
                className="px-4 py-3.5 cursor-pointer flex items-start gap-3 text-xs transition-colors"
                style={{
                  background: isActive ? "var(--accent-faint)" : "transparent",
                  borderLeft: `3px solid ${isActive ? "var(--accent-primary)" : "transparent"}`,
                  borderBottom: "1px solid var(--border-main)",
                }}
              >
                <input
                  type="checkbox"
                  aria-label={`Select ${m.name} for sync`}
                  disabled={!m.ready_to_sync}
                  checked={isChecked}
                  onClick={(e) => e.stopPropagation()}
                  onChange={(e) => onToggleCheck(m.id, e.target.checked)}
                  className="mt-0.5 shrink-0"
                />
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold truncate" style={{ color: "var(--text-primary)" }}>
                      {m.suggested ? `#${m.rank} ` : ""}{m.name}
                    </span>
                    <span className="text-[10px] font-mono shrink-0" style={{ color: "var(--text-muted)" }}>
                      ({m.id})
                    </span>
                    <span className="px-2 py-0.5 rounded-full text-[11px] font-medium shrink-0" style={{ background: pill.bg, color: pill.fg }}>
                      {pill.text}
                    </span>
                  </div>
                  <div className="flex items-center justify-between gap-2 text-[11px]" style={{ color: "var(--text-secondary)" }}>
                    <span>
                      {isUsageTracked(m)
                        ? `${formatUsageCount(m.views_window)} views · ${formatUsageCount(m.users_window)} users`
                        : `Usage ${NOT_TRACKED.toLowerCase()}`}{" "}
                      · {m.total_measures} measures
                    </span>
                    <span className="shrink-0">
                      {!m.ready_to_sync
                        ? `${m.missing_tables.length}T · ${m.missing_columns.length}C missing`
                        : openConf > 0
                          ? `${openConf} conflict${openConf > 1 ? "s" : ""}`
                          : notComp > 0
                            ? `${notComp} not comparable`
                            : "Ready"}
                    </span>
                  </div>
                </div>
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}

