import React, { useMemo, useState } from "react";
import { BookOpen, GitBranch, Layers, Search } from "lucide-react";

/**
 * Interactive pre-sync preview of the extracted SIR ontology on Step 3:
 * Metrics & Formulas, Relationships / Joins, and Entities / Tables.
 */
export function WizardStep3OntologyPreview({ ontology }) {
  const [tab, setTab] = useState("metrics");
  const [showExcluded, setShowExcluded] = useState(false);
  const [query, setQuery] = useState("");

  const metrics = useMemo(() => ontology?.metrics || [], [ontology]);
  const joins = ontology?.joins || [];
  const tables = ontology?.tables || [];

  const deployableCount = useMemo(
    () => metrics.filter((m) => m.status === "deployable").length,
    [metrics]
  );

  const visibleMetrics = useMemo(() => {
    const q = query.trim().toLowerCase();
    return metrics.filter((m) => {
      if (!showExcluded && m.status === "excluded_ui") return false;
      if (!q) return true;
      return (
        (m.name || "").toLowerCase().includes(q) ||
        (m.home_table || "").toLowerCase().includes(q) ||
        (m.formula || "").toLowerCase().includes(q) ||
        (m.description || "").toLowerCase().includes(q)
      );
    });
  }, [metrics, showExcluded, query]);

  if (!ontology) return null;

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-3.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 font-semibold text-sm text-slate-100">
          <BookOpen className="w-4 h-4 text-cyan-400" />
          Extracted Semantic Ontology Preview (Pre-Sync)
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {[
            ["metrics", `Metrics (${deployableCount} SQL / ${metrics.length} total)`],
            ["joins", `Relationships (${joins.length})`],
            ["tables", `Entities (${tables.length})`],
          ].map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => setTab(id)}
              className={`px-2.5 py-1 rounded-md text-[11px] font-medium border transition-colors ${
                tab === id
                  ? "bg-cyan-500/15 text-cyan-300 border-cyan-500/40"
                  : "bg-slate-950/60 text-slate-400 border-slate-800 hover:text-slate-200"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {tab === "metrics" && (
        <div className="space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="relative flex-1 min-w-[200px] max-w-sm">
              <Search className="w-3.5 h-3.5 text-slate-500 absolute left-2.5 top-2" />
              <input aria-label="Filter ontology preview"
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search metric name, table, formula..."
                className="w-full pl-8 pr-3 py-1.5 rounded-md bg-slate-950 border border-slate-800 text-[11px] text-slate-200 focus:border-cyan-400 focus:outline-none"
              />
            </div>
            <label className="inline-flex items-center gap-1.5 text-[11px] text-slate-400 cursor-pointer">
              <input
                type="checkbox"
                checked={showExcluded}
                onChange={(e) => setShowExcluded(e.target.checked)}
                className="rounded border-slate-600 accent-cyan-500"
              />
              Show excluded UI helpers ({metrics.length - deployableCount})
            </label>
          </div>

          <div className="max-h-72 overflow-y-auto rounded-md border border-slate-800 divide-y divide-slate-800/80">
            {visibleMetrics.length === 0 ? (
              <div className="p-4 text-center text-[11px] text-slate-500">
                No metrics match the current filter.
              </div>
            ) : (
              visibleMetrics.map((m) => (
                <div key={m.metric_id} className="p-3 bg-slate-950/60 space-y-1">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <span className="font-semibold text-slate-100">{m.name}</span>
                      {m.home_table && (
                        <span className="text-[10px] font-mono text-cyan-400">{m.home_table}</span>
                      )}
                    </div>
                    <span
                      className={`px-2 py-0.5 rounded text-[10px] font-mono uppercase ${
                        m.status === "deployable"
                          ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                          : m.status === "excluded_ui"
                          ? "bg-slate-800 text-slate-400 border border-slate-700"
                          : "bg-amber-500/15 text-amber-300 border border-amber-500/30"
                      }`}
                    >
                      {m.status === "deployable"
                        ? "SQL Metric"
                        : m.status === "excluded_ui"
                        ? "UI Helper"
                        : "Unresolved"}
                    </span>
                  </div>
                  {(m.sql_preview || m.formula) && (
                    <div className="font-mono text-[11px] text-slate-300 bg-slate-900/70 rounded px-2 py-1 break-all">
                      {m.sql_preview || m.formula}
                    </div>
                  )}
                  {(m.description || m.synonyms?.length > 0) && (
                    <div className="text-[11px] text-slate-400">
                      {m.description}
                      {m.synonyms?.length > 0 && (
                        <span className="ml-2 text-cyan-400">
                          Synonyms: {m.synonyms.join(", ")}
                        </span>
                      )}
                    </div>
                  )}
                </div>
              ))
            )}
          </div>
        </div>
      )}

      {tab === "joins" && (
        <div className="max-h-72 overflow-y-auto rounded-md border border-slate-800 divide-y divide-slate-800/80">
          {joins.length === 0 ? (
            <div className="p-4 text-center text-[11px] text-slate-500">
              No table relationships / joins defined in this semantic model.
            </div>
          ) : (
            joins.map((j, idx) => (
              <div
                key={`${j.from_table}-${j.to_table}-${idx}`}
                className="p-2.5 bg-slate-950/60 flex flex-wrap items-center justify-between gap-2"
              >
                <div className="flex items-center gap-2 font-mono text-[11px] text-slate-200">
                  <GitBranch className="w-3.5 h-3.5 text-cyan-400 shrink-0" />
                  <span className="font-semibold">{j.from_table}</span>
                  <span className="text-slate-500">→</span>
                  <span className="font-semibold">{j.to_table}</span>
                  <span className="text-slate-400">({(j.keys || []).join(", ")})</span>
                </div>
                <div className="flex items-center gap-1.5 text-[10px] font-mono">
                  <span className="px-2 py-0.5 rounded bg-slate-800 text-slate-300">
                    {j.cardinality}
                  </span>
                  <span
                    className={`px-2 py-0.5 rounded ${
                      j.is_active
                        ? "bg-emerald-500/15 text-emerald-300"
                        : "bg-slate-800 text-slate-500"
                    }`}
                  >
                    {j.is_active ? "ACTIVE" : "INACTIVE"}
                  </span>
                </div>
              </div>
            ))
          )}
        </div>
      )}

      {tab === "tables" && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-2 max-h-72 overflow-y-auto">
          {tables.map((t) => (
            <div
              key={t.table_id}
              className="p-3 rounded border border-slate-800 bg-slate-950/60 space-y-1.5"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 font-semibold text-slate-100">
                  <Layers className="w-3.5 h-3.5 text-cyan-400 shrink-0" />
                  {t.name}
                </div>
                <span
                  className={`px-2 py-0.5 rounded text-[10px] font-mono uppercase ${
                    t.is_fact
                      ? "bg-violet-500/15 text-violet-300 border border-violet-500/30"
                      : "bg-slate-800 text-slate-300 border border-slate-700"
                  }`}
                >
                  {t.is_fact ? "Fact" : "Dimension"} · {t.column_count} cols
                </span>
              </div>
              {t.sample_columns?.length > 0 && (
                <div className="text-[11px] font-mono text-slate-400 truncate">
                  {t.sample_columns.join(", ")}
                  {t.column_count > t.sample_columns.length ? " …" : ""}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

