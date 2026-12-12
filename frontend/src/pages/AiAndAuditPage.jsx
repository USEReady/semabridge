import React, { useState } from "react";
import { Send, BookmarkCheck, ShieldCheck, Play, Table2, CheckCircle2, AlertTriangle, Loader2 } from "lucide-react";
import { api } from "../lib/api";
import { unlessCancelled } from "../lib/requestOptions";
import { useAbortableLoad } from "../hooks/useAbortableLoad";

function formatCellValue(val) {
  if (val === null || val === undefined) return "NULL";
  if (typeof val === "number") {
    return Number.isInteger(val)
      ? val.toLocaleString()
      : val.toLocaleString(undefined, { maximumFractionDigits: 4 });
  }
  return String(val);
}

export function AiAndAuditPage({ activeProjectId }) {
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [verified, setVerified] = useState([]);
  const [parity, setParity] = useState(null);
  const [sampleMetrics, setSampleMetrics] = useState([]);
  const [savedMsg, setSavedMsg] = useState("");

  const loadContext = useAbortableLoad(async (signal) => {
    if (!activeProjectId) return;
    const options = { signal };
    await Promise.all([
      api
        .listVerifiedQueries(activeProjectId, options)
        .then(setVerified, unlessCancelled(() => setVerified([]))),
      api.getParity(activeProjectId, options).then(setParity, unlessCancelled(() => setParity(null))),
      api.getOntology(activeProjectId, options).then(
        (ont) => setSampleMetrics((ont.metrics || []).filter((m) => m.deployable).slice(0, 6)),
        unlessCancelled(() => setSampleMetrics([]))
      ),
    ]);
  }, activeProjectId);

  const runQuestion = async (qText) => {
    if (!activeProjectId || !qText.trim()) return;
    setSavedMsg("");
    setError("");
    setBusy(true);
    try {
      const res = await api.askAi(activeProjectId, qText.trim(), true);
      setAnswer({ ...res, askedQuestion: qText.trim() });
    } catch (err) {
      setError(err.message || "Failed to execute Ask AI query.");
    } finally {
      setBusy(false);
    }
  };

  const handleAsk = async (e) => {
    e.preventDefault();
    await runQuestion(question);
  };

  const canSaveVerified = answer?.execution_status === "succeeded";

  const handleSaveVerified = async () => {
    if (!activeProjectId || !answer?.generated_sql || !canSaveVerified) return;
    setError("");
    try {
      await api.saveVerifiedQuery({
        project_id: activeProjectId,
        question: answer.askedQuestion || question,
        sql_text: answer.generated_sql,
        execution_status: answer.execution_status,
        execution_error: answer.execution_error || "",
      });
      setSavedMsg("Saved to Verified Queries Library for Cortex Analyst & Genie grounding.");
      await loadContext();
    } catch (err) {
      setError(err?.message || String(err));
    }
  };

  const resultCols = answer?.columns || [];
  const resultRows = answer?.rows || [];
  const showKpiCards =
    answer?.execution_status === "succeeded" &&
    resultRows.length === 1 &&
    resultCols.length >= 1 &&
    resultCols.length <= 4;

  return (
    <div className="space-y-6 max-w-7xl mx-auto">
      <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-2xl font-bold tracking-tight text-slate-100">
              Ask AI Studio (Snowflake Cortex Analyst &amp; Databricks AI/BI Genie)
            </h1>
            <p className="text-xs text-slate-400">
              Compiles or routes governed business questions and executes the resulting SQL live against your deployed semantic view.
            </p>
          </div>
          {parity?.deployed_view ? (
            <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded bg-emerald-500/15 border border-emerald-500/30 text-emerald-300 font-mono text-[11px]">
              <ShieldCheck className="w-3.5 h-3.5" />
              Governed View: {parity.deployed_view} ({parity.target_kind})
            </span>
          ) : parity ? (
            <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded bg-amber-500/10 border border-amber-500/30 text-amber-300 font-mono text-[11px]">
              No deployed view — run Sync
            </span>
          ) : null}
        </div>

        <form onSubmit={handleAsk} className="flex gap-2">
          <input aria-label="Business question"
            type="text"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            placeholder="Ask a governed business question (e.g. What is Total Units? or What is Sales $ by Region?)..."
            className="flex-1 rounded-md bg-slate-900 border border-slate-700 px-3 py-2 text-xs text-slate-100 focus:border-cyan-400 focus:outline-none"
          />
          <button
            type="submit"
            disabled={!activeProjectId || busy}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-md bg-cyan-500 hover:bg-cyan-400 disabled:opacity-60 text-slate-950 text-xs font-semibold"
          >
            {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Send className="w-3.5 h-3.5" />}
            {busy ? "Running..." : "Ask AI"}
          </button>
        </form>

        {sampleMetrics.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
            <span className="text-slate-400">Select metric question:</span>
            {sampleMetrics.map((m) => {
              const qLabel = `What is ${m.name || m.synonyms?.[0]}?`;
              return (
                <button
                  key={m.metric_id}
                  type="button"
                  disabled={busy}
                  onClick={() => {
                    setQuestion(qLabel);
                    runQuestion(qLabel);
                  }}
                  className="px-2.5 py-0.5 rounded-full bg-slate-900 hover:bg-slate-800 border border-slate-700 text-cyan-300 disabled:opacity-50"
                >
                  {qLabel}
                </button>
              );
            })}
          </div>
        )}

        {error && (
          <div role="alert" className="p-2.5 rounded bg-rose-950/50 border border-rose-700/50 text-xs text-rose-200">
            {error}
          </div>
        )}

        {savedMsg && (
          <div className="p-2.5 rounded bg-emerald-950/50 border border-emerald-600/40 text-xs text-emerald-200">
            {savedMsg}
          </div>
        )}

        {answer && (
          <div className="p-4 rounded-md bg-slate-950 border border-slate-800 space-y-4 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 pb-3">
              <div className="flex items-center gap-2">
                <span className="font-semibold text-cyan-300">{answer.source}</span>
                {answer.execution_status === "succeeded" && (
                  <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-emerald-500/15 border border-emerald-500/30 text-emerald-300 font-mono text-[10px]">
                    <CheckCircle2 className="w-3 h-3" />
                    Live Result · {answer.row_count} row{answer.row_count === 1 ? "" : "s"}
                    {answer.execution_ms != null ? ` · ${answer.execution_ms}ms` : ""}
                  </span>
                )}
                {answer.execution_status === "error" && (
                  <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-rose-500/15 border border-rose-500/30 text-rose-300 font-mono text-[10px]">
                    <AlertTriangle className="w-3 h-3" />
                    SQL Execution Error
                  </span>
                )}
              </div>
              <div className="flex items-center gap-2">
                <span className="font-mono text-[11px] text-slate-400">
                  View: {answer.deployed_view}
                </span>
                {answer.generated_sql && (
                  <button
                    type="button"
                    disabled={!canSaveVerified}
                    onClick={handleSaveVerified}
                    title={canSaveVerified ? "Save to Verified Queries Library" : "Cannot certify: live SQL execution must succeed first"}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-emerald-600/20 hover:bg-emerald-600/30 disabled:opacity-45 disabled:cursor-not-allowed border border-emerald-500/40 text-emerald-300 text-[11px]"
                  >
                    <BookmarkCheck className="w-3.5 h-3.5" />
                    Save as Verified Query
                  </button>
                )}
              </div>
            </div>

            <p className="text-slate-300">{answer.explanation}</p>

            {/* Live Warehouse Query Output */}
            {answer.execution_status === "succeeded" && (
              <div className="space-y-3">
                <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-emerald-300">
                  <Table2 className="w-3.5 h-3.5" />
                  Query Output
                </div>
                {answer.truncated && (
                  <p role="note" className="text-[11px] text-amber-300">
                    Results truncated at {answer.row_limit ?? answer.row_count} rows.
                  </p>
                )}

                {showKpiCards && (
                  <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-3">
                    {resultCols.map((col) => (
                      <div key={col} className="rounded-md bg-slate-900/80 border border-slate-800 px-3.5 py-2.5">
                        <div className="text-[10px] font-mono uppercase tracking-wider text-slate-400">
                          {col}
                        </div>
                        <div className="text-xl font-semibold font-mono text-emerald-300 mt-0.5">
                          {formatCellValue(resultRows[0][col])}
                        </div>
                      </div>
                    ))}
                  </div>
                )}

                {resultRows.length === 0 ? (
                  <div className="p-3 rounded bg-slate-900 border border-slate-800 text-slate-400 font-mono text-[11px]">
                    Query executed cleanly against {answer.deployed_view} and returned 0 rows.
                  </div>
                ) : (
                  <div className="overflow-x-auto max-h-64 rounded border border-slate-800">
                    <table className="w-full text-left border-collapse font-mono text-[11px]">
                      <thead className="bg-slate-900 text-slate-300">
                        <tr>
                          {resultCols.map((col) => (
                            <th key={col} className="py-2 px-3 border-b border-slate-800">
                              {col}
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-800/70 bg-slate-950/60">
                        {resultRows.map((row, idx) => (
                          <tr key={idx} className="hover:bg-slate-900/50">
                            {resultCols.map((col) => (
                              <td key={col} className="py-1.5 px-3 text-slate-200">
                                {formatCellValue(row[col])}
                              </td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                {answer.empty_backing_table && (
                  <div className="p-2.5 rounded bg-amber-950/30 border border-amber-500/30 text-[11px] text-amber-200">
                    {String(answer.source || answer.provider || "").toLowerCase().includes("databricks") ||
                    String(answer.deployed_view || answer.view_ref || "").toLowerCase().includes("metric_view")
                      ? "Metric View executed cleanly on Databricks"
                      : "Semantic View executed cleanly on Snowflake"}{" "}
                    — aggregate returned <span className="font-mono">NULL</span> because the underlying physical table currently has 0 rows loaded.
                  </div>
                )}
              </div>
            )}

            {answer.execution_status === "error" && answer.execution_error && (
              <div className="p-3 rounded bg-rose-950/40 border border-rose-700/50 font-mono text-[11px] text-rose-200">
                {answer.execution_error}
              </div>
            )}

            {answer.execution_status === "offline" && (
              <div className="p-2.5 rounded bg-slate-900/70 border border-slate-800 text-[11px] text-slate-400">
                Link a live warehouse account on this project to execute the generated SQL and view live row results.
              </div>
            )}

            {answer.generated_sql && (
              <div className="space-y-1.5">
                <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                  Generated Governed SQL
                </div>
                <pre className="p-2.5 rounded bg-slate-900 border border-slate-800 font-mono text-[11px] text-emerald-300 overflow-x-auto">
                  {answer.generated_sql}
                </pre>
              </div>
            )}
          </div>
        )}
      </div>

      {/* Verified Queries Library */}
      <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-3 text-xs">
        <div className="flex items-center gap-2 font-semibold text-slate-100 text-sm">
          <BookmarkCheck className="w-4 h-4 text-emerald-400" />
          Verified Queries Library ({verified.length})
        </div>
        {verified.length === 0 ? (
          <p className="text-slate-400">
            No certified queries saved yet. Ask a question above and click &ldquo;Save as Verified Query&rdquo; to build golden SQL examples for Cortex Analyst &amp; Genie.
          </p>
        ) : (
          <div className="divide-y divide-slate-800 border border-slate-800 rounded">
            {verified.map((vq) => (
              <div key={vq.query_id} className="p-3.5 space-y-1.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-slate-100">{vq.question}</span>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => {
                      setQuestion(vq.question);
                      runQuestion(vq.question);
                    }}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-cyan-300 text-[11px]"
                  >
                    <Play className="w-3 h-3" />
                    Re-Run Live
                  </button>
                </div>
                <pre className="p-2 rounded bg-slate-950 border border-slate-800 font-mono text-[11px] text-slate-300 overflow-x-auto">
                  {vq.sql_text}
                </pre>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
