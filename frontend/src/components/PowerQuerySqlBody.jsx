import React from "react";

/**
 * Materialization SQL editor: the server-fixed `CREATE OR REPLACE VIEW|TABLE <pinned object> AS` prefix is
 * shown read-only; only the SELECT body is editable. The pinned object is the exact location the target
 * compiler reads for this table, so the user cannot point the DDL at any other warehouse object.
 */
export function PowerQuerySqlBody({ table, mode, value, onChange, rows = 8 }) {
  const prefix = table.ddl_prefix?.[mode] || "";
  const inputStyle = { backgroundColor: "var(--bg-input)", borderColor: "var(--border-main)", color: "var(--text-primary)" };
  return (
    <div className="space-y-1">
      {table.location_error ? (
        <div role="alert" className="text-[11px]" style={{ color: "var(--color-error)" }}>{table.location_error}</div>
      ) : (
        <pre aria-label={`Fixed DDL prefix for ${table.source_name}`}
          className="rounded-t-lg border border-b-0 px-3 py-1.5 font-mono text-[11px] whitespace-pre-wrap select-all"
          style={{ backgroundColor: "var(--bg-app)", borderColor: "var(--border-main)", color: "var(--text-secondary)" }}>
          {prefix}
        </pre>
      )}
      <textarea aria-label={`SELECT body for ${table.source_name}`} rows={rows} value={value}
        disabled={Boolean(table.location_error)}
        onChange={(e) => onChange(e.target.value)}
        placeholder={'SELECT ... FROM ...   (WITH ... SELECT allowed; no comments, semicolons or CREATE)'}
        className="w-full rounded-b-lg border p-3 font-mono text-[11px] focus:outline-none disabled:opacity-50"
        style={inputStyle} />
      {table.provenance && (
        <div className="text-[11px]" style={{ color: "var(--color-warning)" }}>
          Deploys read {table.target_fqn}: {table.provenance}. Recorded in the Drop Ledger as not verified against Power BI.
        </div>
      )}
    </div>
  );
}
