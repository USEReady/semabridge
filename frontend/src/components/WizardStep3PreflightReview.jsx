import React, { useState } from "react";
import {
  CheckCircle2,
  AlertTriangle,
  Database,
  GitMerge,
  Sparkles,
  Info,
  Layers,
} from "lucide-react";
import { WizardStep3OntologyPreview } from "./WizardStep3OntologyPreview";
import { PowerQueryDrawerModal } from "./PowerQueryDrawerModal";

export function WizardStep3PreflightReview({
  review,
  busy,
  onBack,
  onRunDryRunWithOverrides,
}) {
  const initialMerges = review?.saved_overrides?.merge_into || {};
  const [mergeInto, setMergeInto] = useState(initialMerges);
  const [pqDrawerTable, setPqDrawerTable] = useState(null);
  const [pqUpdated, setPqUpdated] = useState(false);

  if (!review) return null;
  const s = review.summary || {};
  const tc = review.target_check || {};
  const pqPendingTables = (tc.tables || []).filter(
    (t) => t.has_power_query_transform && !t.power_query_materialized
  );

  const toggleGroupMerge = (group, shouldMerge) => {
    const next = { ...mergeInto };
    group.members.slice(1).forEach((m) => {
      if (shouldMerge) {
        next[m.metric_id] = group.primary_metric_id;
      } else {
        delete next[m.metric_id];
      }
    });
    setMergeInto(next);
  };

  const isGroupMerged = (group) =>
    group.members.slice(1).every((m) => mergeInto[m.metric_id] === group.primary_metric_id);

  return (
    <div className="space-y-5 text-xs">
      {/* Top 5 Ontology & Target KPI Cards */}
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
        {[
          [
            "Measures Found",
            s.total_measures,
            `→ ${s.business_metrics} SQL metrics (${s.ui_helpers_excluded} UI text helpers)`,
            "text-slate-100",
          ],
          [
            "Duplicate Formulas",
            s.duplicate_groups,
            "same formula, multiple names",
            s.duplicate_groups > 0 ? "text-amber-300" : "text-emerald-300",
          ],
          [
            "Ontology Conflicts",
            s.conflicts,
            "same name, different formula",
            s.conflicts > 0 ? "text-rose-300" : "text-emerald-300",
          ],
          [
            "Already Governed",
            s.governed_matches,
            "match existing workspace KPIs",
            "text-cyan-300",
          ],
          [
            "Glossary & Synonyms",
            `${s.glossary_or_synonym_pct}%`,
            "have description or synonym",
            "text-emerald-300",
          ],
        ].map(([title, val, sub, tone]) => (
          <div
            key={title}
            className="p-3.5 rounded-lg border border-slate-800 bg-slate-900/50 space-y-1 min-w-0"
          >
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              {title}
            </div>
            <div className={`text-xl font-bold font-mono ${tone}`}>{val}</div>
            <div className="text-[11px] text-slate-400">{sub}</div>
          </div>
        ))}
      </div>

      {/* Section 1: Target Warehouse Existing Objects & Physical Table Binding Check */}
      <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-3.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 font-semibold text-sm text-slate-100">
            <Database className="w-4 h-4 text-cyan-400" />
            Target Warehouse Pre-Check ({tc.target_namespace})
          </div>
          <span
            className={`inline-flex items-center gap-1 px-2.5 py-0.5 rounded font-mono text-[11px] ${
              tc.view_already_exists
                ? "bg-amber-500/15 text-amber-300 border border-amber-500/30"
                : "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
            }`}
          >
            {tc.view_already_exists
              ? `Existing Target View (${tc.planned_view_name}) — Will Safely Update`
              : `New Target View (${tc.planned_view_name}) — Will Create`}
          </span>
        </div>

        {tc.live_check_error && (
          <div role="alert" className="p-2.5 rounded bg-amber-950/40 border border-amber-600/40 text-[11px] text-amber-200">
            Target tables {tc.live_check_error}
          </div>
        )}
        {(review.review_warnings || []).length > 0 && (
          <ul role="alert" className="p-2.5 rounded bg-amber-950/40 border border-amber-600/40 text-[11px] text-amber-200 list-disc pl-5">
            {review.review_warnings.map((w) => <li key={w}>{w}</li>)}
          </ul>
        )}
        {!tc.live_warehouse_inspected && (
          <div className="p-2.5 rounded bg-slate-950 border border-slate-800 text-[11px] text-slate-400 flex items-center gap-2">
            <Info className="w-3.5 h-3.5 text-cyan-400 shrink-0" />
            Showing expected target table bindings ({tc.tables?.length || 0} physical tables). Connect live warehouse credentials to verify table existence before deploy.
          </div>
        )}

        {pqPendingTables.length > 0 && review.project_id && (
          <div className="p-3 rounded-lg bg-amber-950/30 border border-amber-500/40 flex flex-wrap items-center justify-between gap-2 text-[11px]">
            <div className="flex items-center gap-2 text-amber-200">
              <Layers className="w-4 h-4 text-amber-400 shrink-0" />
              <span>
                <strong>{pqPendingTables.length} table(s)</strong> ({pqPendingTables.map((t) => t.source_name).join(", ")}) have
                Power Query M transforms that are not yet materialized in the target warehouse.
                {pqUpdated && " (Updated — changes apply on next step.)"}
              </span>
            </div>
            <button
              type="button"
              onClick={() => setPqDrawerTable(pqPendingTables[0].table_id)}
              className="px-2.5 py-1 rounded bg-amber-500 hover:bg-amber-400 text-slate-950 font-semibold text-[11px] shrink-0"
            >
              Materialize / Mark Materialized →
            </button>
          </div>
        )}

        <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
          {(tc.tables || []).map((t) => (
            <div
              key={t.table_id}
              className="p-2.5 rounded border border-slate-800 bg-slate-950/70 flex items-center justify-between gap-2 min-w-0"
            >
              <div className="min-w-0">
                <div className="font-medium text-slate-200 truncate">
                  {t.source_name}{" "}
                  <span className="text-slate-500 font-mono text-[10px]">
                    ({t.column_count} cols{t.has_calculated_columns ? " + *_ENRICHED view" : ""})
                  </span>
                </div>
                <div className="font-mono text-[10px] text-slate-400 truncate">
                  → {t.expected_target_table}
                </div>
              </div>
              <div className="flex items-center gap-1.5 shrink-0">
                {t.has_power_query_transform && review.project_id && (
                  <button
                    type="button"
                    onClick={() => setPqDrawerTable(t.table_id)}
                    title={t.power_query_summary || "Open Power Query Materializer"}
                    className={`px-2 py-0.5 rounded font-mono text-[10px] border ${
                      t.power_query_materialized
                        ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/30"
                        : "bg-amber-500/15 text-amber-300 border-amber-500/40 hover:bg-amber-500/25"
                    }`}
                  >
                    {t.power_query_materialized ? "PQ MATERIALIZED" : "POWER QUERY M"}
                  </button>
                )}
                <span
                  className={`px-2 py-0.5 rounded font-mono text-[10px] shrink-0 ${
                    t.status === "exists_in_target"
                      ? "bg-emerald-500/15 text-emerald-300"
                      : t.status === "missing_in_target"
                      ? "bg-rose-500/15 text-rose-300"
                      : "bg-slate-800 text-slate-300"
                  }`}
                >
                  {t.status === "exists_in_target"
                    ? "EXISTS IN TARGET"
                    : t.status === "missing_in_target"
                    ? "MISSING IN TARGET"
                    : "PLANNED BINDING"}
                </span>
              </div>
            </div>
          ))}
        </div>
        {pqDrawerTable !== null && review.project_id && (
          <PowerQueryDrawerModal
            projectId={review.project_id}
            initialTableId={pqDrawerTable}
            onClose={() => setPqDrawerTable(null)}
            onChanged={() => setPqUpdated(true)}
          />
        )}
      </div>

      {/* Section 2: Duplicate Formula Groups -> Merge as Synonym vs Keep Separate */}
      {review.duplicate_groups?.length > 0 && (
        <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-3">
          <div className="font-semibold text-sm text-slate-100 flex items-center gap-2">
            <GitMerge className="w-4 h-4 text-amber-400" />
            Duplicate Measure Formulas in Model ({review.duplicate_groups.length} group(s))
          </div>
          <p className="text-[11px] text-slate-400">
            These measures compute the exact same analytical expression under multiple names. Merge them to keep one governed warehouse metric while preserving the extra names as NLP synonyms.
          </p>
          <div className="space-y-2.5">
            {review.duplicate_groups.map((g, idx) => {
              const merged = isGroupMerged(g);
              return (
                <div
                  key={idx}
                  className={`p-3 rounded-lg border space-y-2 ${
                    merged
                      ? "border-emerald-500/40 bg-emerald-950/20"
                      : "border-slate-800 bg-slate-950/60"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="font-medium text-slate-100">
                      {g.members.map((m) => m.name).join("  ≡  ")}
                    </div>
                    <div className="flex gap-1.5">
                      <button
                        type="button"
                        onClick={() => toggleGroupMerge(g, true)}
                        className={`px-2.5 py-1 rounded text-[11px] font-medium ${
                          merged
                            ? "bg-emerald-500 text-slate-950"
                            : "bg-slate-800 text-slate-300 hover:bg-slate-700"
                        }`}
                      >
                        Merge into &ldquo;{g.primary_name}&rdquo; (+ Synonyms)
                      </button>
                      <button
                        type="button"
                        onClick={() => toggleGroupMerge(g, false)}
                        className={`px-2.5 py-1 rounded text-[11px] font-medium ${
                          !merged
                            ? "bg-cyan-500/20 text-cyan-300 border border-cyan-500/40"
                            : "bg-slate-800 text-slate-400 hover:bg-slate-700"
                        }`}
                      >
                        Keep Separate
                      </button>
                    </div>
                  </div>
                  <div className="font-mono text-[11px] text-cyan-300 truncate">{g.formula}</div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Section 3: Cross-Project / Canonical Ontology Formula Conflicts */}
      {review.conflicts?.length > 0 && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-950/20 p-5 space-y-3">
          <div className="font-semibold text-sm text-rose-200 flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 text-rose-400" />
            Ontology Formula Conflicts vs Existing Governed Metrics ({review.conflicts.length})
          </div>
          {review.conflicts.map((c) => (
            <div
              key={c.metric_id}
              className="p-3 rounded bg-slate-950 border border-slate-800 space-y-1.5"
            >
              <div className="font-semibold text-slate-100">
                {c.name} <span className="text-slate-400 font-normal">vs {c.origin}</span>
              </div>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-2 font-mono text-[11px]">
                <div className="p-2 rounded bg-slate-900 text-amber-300">
                  Incoming: {c.incoming_formula}
                </div>
                <div className="p-2 rounded bg-slate-900 text-emerald-300">
                  Existing Governed: {c.governed_formula}
                </div>
              </div>
            </div>
          ))}
        </div>
      )}

      <WizardStep3OntologyPreview ontology={review.ontology} />

      {review.conflicts?.length === 0 && review.governed_matches?.length > 0 && (
        <div className="p-3 rounded-lg border border-emerald-500/30 bg-emerald-950/20 text-emerald-200 flex items-center gap-2">
          <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0" />
          {review.governed_matches.length} metric(s) match existing governed KPI definitions with zero formula divergence.
        </div>
      )}

      <div className="flex justify-between pt-2">
        <button
          type="button"
          onClick={onBack}
          className="px-3.5 py-2 rounded-md bg-slate-800 text-slate-200"
        >
          Back to Configuration
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => onRunDryRunWithOverrides({ merge_into: mergeInto })}
          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-md bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-semibold"
        >
          <Sparkles className="w-3.5 h-3.5" />
          {busy ? "Building Column & Target Match..." : "Save Ontology & Check Column Mappings →"}
        </button>
      </div>
    </div>
  );
}

