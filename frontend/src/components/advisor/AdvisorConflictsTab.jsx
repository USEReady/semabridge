import React from "react";

export function AdvisorConflictsTab({ conflicts, onToggleConflict }) {
  if (conflicts.length === 0) {
    return (
      <div className="p-3.5 rounded-lg" style={{ background: "var(--bg-app)", border: "1px solid var(--border-main)", color: "var(--color-success)" }}>
        ✓ Zero formula drift, cross-model overlap, or schema conflicts detected.
      </div>
    );
  }

  return (
    <div className="space-y-2.5">
      {conflicts.map((cf) => {
        const isUnknown = cf.type === "Not Comparable";
        const borderColor = cf.resolved ? "var(--color-success)" : isUnknown ? "var(--border-main)" : "var(--color-warning)";
        const badgeStyle = isUnknown
          ? { background: "var(--bg-surface)", color: "var(--text-secondary)", border: "1px solid var(--border-main)" }
          : { background: "var(--color-warning-bg)", color: "var(--color-warning)" };
        return (
          <div key={cf.id} className="p-3.5 rounded-lg space-y-2.5" style={{ background: "var(--bg-app)", border: `1px solid ${borderColor}` }}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <span className="px-2 py-0.5 rounded font-mono font-semibold text-[11px]" style={badgeStyle}>{cf.type}</span>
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
            {(cf.source_expression || cf.target_expression) && (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-2 text-[11px] font-mono">
                {cf.source_expression && (
                  <pre className="p-2 rounded overflow-x-auto whitespace-pre-wrap" style={{ background: "var(--bg-surface)", color: "var(--text-primary)" }}>
                    {cf.source_expression}
                  </pre>
                )}
                {cf.target_expression && (
                  <pre className="p-2 rounded overflow-x-auto whitespace-pre-wrap" style={{ background: "var(--bg-surface)", color: "var(--text-secondary)" }}>
                    {cf.target_expression}
                  </pre>
                )}
              </div>
            )}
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
        );
      })}
    </div>
  );
}
