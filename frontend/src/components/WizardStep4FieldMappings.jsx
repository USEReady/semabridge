import React, { useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  RotateCcw,
  Search,
  Sparkles,
  Wand2,
} from "lucide-react";
import { TableColumnBindingCard } from "./TableColumnBindingCard";

const FILTERS = [
  ["all", "All Fields"],
  ["column", "Columns"],
  ["measure", "Measures"],
  ["collision", "Collisions / Conflicts"],
  ["shared", "Same-Name Across Tables"],
  ["missing", "Missing in Target"],
  ["manual", "Manual Overrides"],
];

export function WizardStep4FieldMappings({
  mappingData,
  busy,
  onBack,
  onSaveAndRunDryRun,
}) {
  const [filter, setFilter] = useState("all");
  const [query, setQuery] = useState("");
  const [edits, setEdits] = useState(() => {
    const init = {};
    (mappingData?.rows || []).forEach((r) => {
      if (r.is_manual) init[r.row_id] = r.target_field;
    });
    return init;
  });

  const effectiveRows = useMemo(() => {
    const baseRows = mappingData?.rows || [];
    const tPlugin = mappingData?.target_plugin || "snowflake";
    const updated = baseRows.map((r) => {
      const ov = edits[r.row_id];
      if (ov !== undefined && ov.trim() !== "" && ov.trim() !== r.default_target_field) {
        return {
          ...r,
          target_field: ov.trim(),
          is_manual: true,
          status: "manual",
          collision_reason: "",
        };
      }
      return { ...r, target_field: r.default_target_field, is_manual: false };
    });

    const buckets = {};
    updated.forEach((r) => {
      const key =
        tPlugin === "databricks"
          ? `flat::${r.target_field.toLowerCase()}`
          : r.entity_kind === "column"
          ? `col::${r.table_id}::${r.target_field.toLowerCase()}`
          : `met::${r.target_field.toLowerCase()}`;
      (buckets[key] = buckets[key] || []).push(r);
    });
    Object.values(buckets).forEach((grp) => {
      if (grp.length > 1) {
        grp.slice(1).forEach((dup, idx) => {
          dup.status = "collision";
          dup.collision_reason = `Target identifier '${dup.target_field}' collides with ${grp[0].table_name}.${grp[0].source_field}.`;
          if (!dup.suggested_target_field) {
            dup.suggested_target_field = `${dup.target_field}_${idx + 2}`;
          }
        });
      }
    });
    return updated;
  }, [mappingData, edits]);

  const collisionCount = effectiveRows.filter((r) => r.status === "collision").length;
  const sharedCount = effectiveRows.filter(
    (r) => r.shared_name_tables?.length > 0 || r.same_name_as_metric
  ).length;
  const manualCount = effectiveRows.filter((r) => r.is_manual).length;

  const visibleRows = useMemo(() => {
    const q = query.trim().toLowerCase();
    return effectiveRows.filter((r) => {
      if (filter === "column" && r.entity_kind !== "column") return false;
      if (filter === "measure" && r.entity_kind !== "measure") return false;
      if (filter === "collision" && r.status !== "collision") return false;
      if (
        filter === "shared" &&
        !(r.shared_name_tables?.length > 0 || r.same_name_as_metric)
      )
        return false;
      if (
        filter === "missing" &&
        !["missing_column", "missing_table"].includes(r.target_match)
      )
        return false;
      if (filter === "manual" && !r.is_manual) return false;
      if (!q) return true;
      return (
        r.source_field.toLowerCase().includes(q) ||
        r.table_name.toLowerCase().includes(q) ||
        r.target_field.toLowerCase().includes(q)
      );
    });
  }, [effectiveRows, filter, query]);

  const handleAutoFixCollisions = () => {
    const next = { ...edits };
    effectiveRows.forEach((r) => {
      if (r.status === "collision" && r.suggested_target_field) {
        next[r.row_id] = r.suggested_target_field;
      }
    });
    setEdits(next);
  };

  if (!mappingData) return null;
  const s = mappingData.summary || {};

  return (
    <div className="space-y-5 text-xs">
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
        {[
          [
            "Total Fields",
            s.total_fields,
            `${s.column_count} columns · ${s.measure_count} measures`,
            "text-slate-100",
          ],
          [
            "Target Column Match",
            mappingData.live_warehouse_inspected ? s.matched_in_target : "Planned",
            mappingData.live_warehouse_inspected
              ? `${s.missing_in_target} missing in target`
              : `${mappingData.target_namespace}`,
            s.missing_in_target > 0 ? "text-amber-300" : "text-emerald-300",
          ],
          [
            "Same-Name Columns",
            sharedCount,
            "shared across tables / metrics",
            sharedCount > 0 ? "text-cyan-300" : "text-slate-300",
          ],
          [
            "Identifier Collisions",
            collisionCount,
            collisionCount > 0 ? "must resolve or accept fix" : "zero target collisions",
            collisionCount > 0 ? "text-rose-400" : "text-emerald-300",
          ],
          ["Manual Renames", manualCount, "inline target overrides", "text-amber-300"],
        ].map(([label, val, sub, color]) => (
          <div
            key={label}
            className="p-3.5 rounded-lg border border-slate-800 bg-slate-900/50 space-y-1 min-w-0"
          >
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              {label}
            </div>
            <div className={`text-xl font-bold font-mono ${color}`}>{val}</div>
            <div className="text-[11px] text-slate-400 truncate">{sub}</div>
          </div>
        ))}
      </div>

      <TableColumnBindingCard
        targetNamespace={mappingData.target_namespace}
        tableBindings={mappingData.table_bindings || []}
      />

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap gap-1.5">
          {FILTERS.map(([fid, flabel]) => (
            <button
              key={fid}
              type="button"
              onClick={() => setFilter(fid)}
              className={`px-2.5 py-1 rounded-md font-medium transition-colors ${
                filter === fid
                  ? "bg-cyan-500/20 text-cyan-300 border border-cyan-500/40"
                  : "bg-slate-900 text-slate-400 border border-slate-800 hover:text-slate-200"
              }`}
            >
              {flabel}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-2">
          {collisionCount > 0 && (
            <button
              type="button"
              onClick={handleAutoFixCollisions}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-amber-500 hover:bg-amber-400 text-slate-950 font-semibold"
            >
              <Wand2 className="w-3.5 h-3.5" />
              Auto-Resolve {collisionCount} Collision(s)
            </button>
          )}
          <div className="relative">
            <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-2" />
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search column, table, target..."
              className="rounded-md bg-slate-900 border border-slate-700 pl-8 pr-3 py-1.5 text-slate-100"
            />
          </div>
        </div>
      </div>

      <div className="rounded-lg border border-slate-800 bg-slate-900/40 overflow-x-auto max-h-[420px]">
        <table className="w-full text-left border-collapse">
          <thead className="sticky top-0 bg-slate-900 border-b border-slate-800 text-[11px] text-slate-400">
            <tr>
              <th className="p-2.5">Source Field &amp; Table</th>
              <th className="p-2.5">Type</th>
              <th className="p-2.5">Target Identifier (Editable)</th>
              <th className="p-2.5">Target Match &amp; Same-Name Check</th>
              <th className="p-2.5">Status</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/70 text-[11px]">
            {visibleRows.map((r) => (
              <tr
                key={r.row_id}
                className={r.status === "collision" ? "bg-rose-950/25" : "hover:bg-slate-900/60"}
              >
                <td className="p-2.5">
                  <div className="font-semibold text-slate-100">{r.source_field}</div>
                  <div className="text-[10px] font-mono text-sky-300">{r.table_name}</div>
                </td>
                <td className="p-2.5 font-mono text-[10px]">
                  <span
                    className={`px-2 py-0.5 rounded ${
                      r.entity_kind === "measure"
                        ? "bg-purple-500/15 text-purple-300"
                        : "bg-slate-800 text-slate-300"
                    }`}
                  >
                    {r.entity_kind === "measure" ? "MEASURE" : r.data_type}
                  </span>
                </td>
                <td className="p-2.5">
                  <div className="flex items-center gap-1.5">
                    <input
                      type="text"
                      value={edits[r.row_id] ?? r.target_field}
                      onChange={(e) => setEdits({ ...edits, [r.row_id]: e.target.value })}
                      className={`w-44 rounded bg-slate-950 border px-2 py-1 font-mono text-slate-100 ${
                        r.status === "collision"
                          ? "border-rose-500/70"
                          : r.is_manual
                          ? "border-amber-500/60"
                          : "border-slate-700"
                      }`}
                    />
                    {r.status === "collision" && r.suggested_target_field && (
                      <button
                        type="button"
                        onClick={() =>
                          setEdits({ ...edits, [r.row_id]: r.suggested_target_field })
                        }
                        className="px-2 py-1 rounded bg-amber-500/20 border border-amber-500/40 text-amber-200 text-[10px] whitespace-nowrap"
                      >
                        Use {r.suggested_target_field}
                      </button>
                    )}
                    {r.is_manual && (
                      <button
                        type="button"
                        title="Reset to default target identifier"
                        onClick={() => {
                          const next = { ...edits };
                          delete next[r.row_id];
                          setEdits(next);
                        }}
                        className="p-1 rounded bg-slate-800 text-slate-300 hover:text-white"
                      >
                        <RotateCcw className="w-3 h-3" />
                      </button>
                    )}
                  </div>
                </td>
                <td className="p-2.5 space-y-1">
                  <div className="font-mono text-[10px] text-slate-300">{r.target_match_detail}</div>
                  {r.shared_name_tables?.length > 0 && (
                    <div className="text-[10px] text-cyan-300">
                      {r.entity_kind === "column"
                        ? `Same column name exists in: ${r.shared_name_tables.join(", ")}`
                        : `Same name as column in: ${r.shared_name_tables.join(", ")}`}
                    </div>
                  )}
                  {r.same_name_as_metric && (
                    <div className="text-[10px] text-amber-300">
                      Same name as measure &ldquo;{r.same_name_as_metric}&rdquo;
                    </div>
                  )}
                  {r.collision_reason && (
                    <div className="text-[10px] text-rose-300 flex items-center gap-1">
                      <AlertTriangle className="w-3 h-3 shrink-0" />
                      {r.collision_reason}
                    </div>
                  )}
                </td>
                <td className="p-2.5 font-mono text-[10px]">
                  <span
                    className={`inline-flex items-center gap-1 px-2 py-0.5 rounded ${
                      r.status === "collision"
                        ? "bg-rose-500/20 text-rose-300"
                        : r.is_manual
                        ? "bg-amber-500/20 text-amber-300"
                        : "bg-emerald-500/15 text-emerald-300"
                    }`}
                  >
                    {r.status === "collision" ? (
                      <AlertTriangle className="w-3 h-3" />
                    ) : (
                      <CheckCircle2 className="w-3 h-3" />
                    )}
                    {r.status}
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="flex justify-between pt-2">
        <button
          type="button"
          onClick={onBack}
          className="px-3.5 py-2 rounded-md bg-slate-800 text-slate-200"
        >
          Back to Ontology Review
        </button>
        <button
          type="button"
          disabled={busy || collisionCount > 0}
          onClick={() => onSaveAndRunDryRun(edits)}
          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-md bg-cyan-500 hover:bg-cyan-400 disabled:opacity-50 text-slate-950 font-semibold"
        >
          <Sparkles className="w-3.5 h-3.5" />
          {busy
            ? "Compiling SIR & Verifying in DuckDB..."
            : collisionCount > 0
            ? `Resolve ${collisionCount} Collision(s) to Run Dry-Run`
            : "Save Field Mappings & Run SIR Dry-Run →"}
        </button>
      </div>
    </div>
  );
}
