import React, { useEffect, useState } from "react";
import { BookOpen, Award, Search, Layers, AlertCircle } from "lucide-react";
import { api } from "../lib/api";

export function OntologyExplorerPage({ activeProjectId }) {
  const [data, setData] = useState(null);
  const [merges, setMerges] = useState([]);
  const [query, setQuery] = useState("");
  const [tab, setTab] = useState("metrics");
  const [msg, setMsg] = useState("");

  useEffect(() => {
    if (!activeProjectId) return;
    api.getOntology(activeProjectId).then(setData).catch(() => setData(null));
    api.getMergeSuggestions().then((r) => setMerges(r.suggestions || [])).catch(() => {});
  }, [activeProjectId]);

  const handlePromote = async (metricId) => {
    if (!activeProjectId) return;
    await api.promoteCanonicalMetric(activeProjectId, metricId);
    setMsg(`Promoted '${metricId}' as an Enterprise Canonical KPI.`);
  };

  if (!data || !data.synced) {
    return (
      <div className="max-w-5xl p-6 rounded-lg border border-slate-800 bg-slate-900/40 text-xs text-slate-400">
        Execute a Sync on the active project to populate the Semantic Ontology Catalog, Visual Synonym Provenance, and 12-Rule Semantic Quality Linter.
      </div>
    );
  }

  const q = query.trim().toLowerCase();
  const filteredMetrics = (data.metrics || []).filter(
    (m) =>
      !q ||
      m.name.toLowerCase().includes(q) ||
      m.synonyms.some((s) => s.toLowerCase().includes(q)) ||
      (m.formula || "").toLowerCase().includes(q)
  );
  const filteredTables = (data.tables || []).filter(
    (t) =>
      !q ||
      t.name.toLowerCase().includes(q) ||
      t.columns.some((c) => c.name.toLowerCase().includes(q))
  );

  return (
    <div className="max-w-6xl space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-4">
        <div>
          <h1 className="text-lg font-semibold text-slate-100 flex items-center gap-2">
            <BookOpen className="w-5 h-5 text-cyan-400" />
            Semantic Layer Explorer &amp; 12-Rule Quality Linter
          </h1>
          <p className="text-xs text-slate-400">
            Model: <span className="font-mono text-slate-200">{data.model_name}</span> · Inspect business concepts, visual report synonyms, and AI readiness score.
          </p>
        </div>

        <div className="flex items-center gap-3">
          <div className="px-3.5 py-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/10 text-xs">
            Semantic Quality Score:{" "}
            <span className="font-mono font-bold text-emerald-300">{data.quality_score}/100</span>
          </div>
        </div>
      </div>

      {msg && (
        <div className="p-2.5 rounded bg-emerald-950/50 border border-emerald-600/40 text-xs text-emerald-200">
          {msg}
        </div>
      )}

      {/* Search & Sub-Tabs */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="relative flex-1 min-w-[240px]">
          <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-2.5" />
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Filter measures, tables, columns, or report-visual synonyms..."
            className="w-full rounded-md bg-slate-900 border border-slate-700 pl-8 pr-3 py-1.5 text-xs text-slate-100"
          />
        </div>
        <div className="flex gap-1.5 bg-slate-900 p-1 rounded-lg border border-slate-800 text-xs">
          {[
            ["metrics", `Metrics (${filteredMetrics.length})`],
            ["tables", `Tables & Columns (${filteredTables.length})`],
            ["linter", `Quality Linter (${data.lint_findings.length})`],
            ["merges", `Merge Suggestions (${merges.length})`],
          ].map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => setTab(id)}
              className={`px-3 py-1.5 rounded font-medium ${
                tab === id ? "bg-cyan-500/20 text-cyan-300" : "text-slate-400 hover:text-slate-200"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {tab === "metrics" && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
          {filteredMetrics.map((m) => (
            <div
              key={m.metric_id}
              className="p-4 rounded-lg border border-slate-800 bg-slate-900/40 space-y-2"
            >
              <div className="flex items-center justify-between gap-2">
                <div>
                  <span className="font-semibold text-slate-100">{m.name}</span>
                  <span className="ml-2 px-2 py-0.5 rounded bg-slate-800 font-mono text-[10px] text-cyan-300">
                    {m.kind}
                  </span>
                </div>
                {m.deployable && (
                  <button
                    type="button"
                    onClick={() => handlePromote(m.metric_id)}
                    className="inline-flex items-center gap-1 text-[11px] text-amber-300 hover:underline"
                  >
                    <Award className="w-3 h-3" />
                    Canonical KPI
                  </button>
                )}
              </div>
              {m.formula && (
                <div className="p-2 rounded bg-slate-950 border border-slate-800 font-mono text-[11px] text-slate-300 overflow-x-auto">
                  {m.formula}
                </div>
              )}
              {m.synonyms.length > 0 && (
                <div className="flex flex-wrap gap-1.5 pt-1">
                  {m.synonyms.map((syn) => (
                    <span
                      key={syn}
                      className="px-2 py-0.5 rounded bg-cyan-500/10 border border-cyan-500/30 text-[10px] text-cyan-200 font-mono"
                    >
                      synonym: &ldquo;{syn}&rdquo; ({m.synonym_origins?.[syn] || "model"})
                    </span>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      {tab === "tables" && (
        <div className="space-y-3 text-xs">
          {filteredTables.map((t) => (
            <div
              key={t.table_id}
              className="p-4 rounded-lg border border-slate-800 bg-slate-900/40 space-y-2.5"
            >
              <div className="flex items-center justify-between">
                <div className="font-semibold text-slate-100">
                  {t.name}{" "}
                  <span className="ml-2 px-2 py-0.5 rounded bg-slate-800 font-mono text-[10px] text-amber-300">
                    {t.is_fact ? "FACT" : "DIMENSION"}
                  </span>
                </div>
                <span className="text-[11px] font-mono text-slate-400">
                  {t.column_count} columns
                </span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {t.columns.map((c) => (
                  <span
                    key={c.column_id}
                    className="px-2 py-1 rounded bg-slate-950 border border-slate-800 font-mono text-[11px] text-slate-300"
                  >
                    {c.name} <span className="text-slate-500">({c.data_type})</span>
                  </span>
                ))}
              </div>
            </div>
          ))}
        </div>
      )}

      {tab === "linter" && (
        <div className="rounded-lg border border-slate-800 bg-slate-900/40 divide-y divide-slate-800 text-xs">
          {data.lint_findings.length === 0 ? (
            <div className="p-5 text-emerald-300">Zero lint findings — 100/100 AI readiness!</div>
          ) : (
            data.lint_findings.map((f, idx) => (
              <div key={idx} className="p-3.5 flex items-center justify-between gap-3">
                <div className="flex items-center gap-2.5">
                  <AlertCircle className="w-4 h-4 text-amber-400 shrink-0" />
                  <span className="text-slate-200">{f.message}</span>
                </div>
                <span className="px-2 py-0.5 rounded bg-slate-800 font-mono text-[10px] text-cyan-300 shrink-0">
                  {f.rule}
                </span>
              </div>
            ))
          )}
        </div>
      )}

      {tab === "merges" && (
        <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-3 text-xs">
          <div className="flex items-center gap-2 font-semibold text-slate-100">
            <Layers className="w-4 h-4 text-amber-400" />
            Overlapping Metric View Consolidation Candidates
          </div>
          {merges.length === 0 ? (
            <p className="text-slate-400">
              No overlapping semantic views above consolidation threshold across workspace projects.
            </p>
          ) : (
            merges.map((m, i) => (
              <div key={i} className="p-3 rounded bg-slate-950 border border-slate-800 font-mono">
                {m.left_project_name} + {m.right_project_name} ({Math.round(m.overlap_score * 100)}% table overlap) → consolidates {m.merged_metrics_preview.length} governed metrics
              </div>
            ))
          )}
        </div>
      )}
    </div>
  );
}

