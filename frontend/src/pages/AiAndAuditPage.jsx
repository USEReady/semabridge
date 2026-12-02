import React, { useCallback, useEffect, useState } from "react";
import { Send, BookmarkCheck, ShieldCheck, Play } from "lucide-react";
import { api } from "../lib/api";

export function AiAndAuditPage({ activeProjectId }) {
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState(null);
  const [verified, setVerified] = useState([]);
  const [parity, setParity] = useState(null);
  const [sampleMetrics, setSampleMetrics] = useState([]);
  const [savedMsg, setSavedMsg] = useState("");

  const loadContext = useCallback(async () => {
    if (!activeProjectId) return;
    api.listVerifiedQueries(activeProjectId).then(setVerified).catch(() => setVerified([]));
    api.getParity(activeProjectId).then(setParity).catch(() => setParity(null));
    api
      .getOntology(activeProjectId)
      .then((ont) => setSampleMetrics((ont.metrics || []).filter((m) => m.deployable).slice(0, 6)))
      .catch(() => setSampleMetrics([]));
  }, [activeProjectId]);

  useEffect(() => {
    loadContext();
  }, [loadContext]);

  const runQuestion = async (qText) => {
    if (!activeProjectId || !qText.trim()) return;
    setSavedMsg("");
    const res = await api.askAi(activeProjectId, qText.trim(), true);
    setAnswer({ ...res, askedQuestion: qText.trim() });
  };

  const handleAsk = async (e) => {
    e.preventDefault();
    await runQuestion(question);
  };

  const handleSaveVerified = async () => {
    if (!activeProjectId || !answer?.generated_sql) return;
    await api.saveVerifiedQuery({
      project_id: activeProjectId,
      question: answer.askedQuestion || question,
      sql_text: answer.generated_sql,
    });
    setSavedMsg("Saved to Verified Queries Library for Cortex Analyst & Genie grounding.");
    await loadContext();
  };

  return (
    <div className="space-y-6 max-w-5xl">
      <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-semibold text-slate-100">
              Ask AI Studio (Snowflake Cortex Analyst &amp; Databricks AI/BI Genie)
            </h1>
            <p className="text-xs text-slate-400">
              Routes business questions to your native warehouse AI agent first, with clearly labelled SIR compiler fallback when offline.
            </p>
          </div>
          {parity?.deployed_view && (
            <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded bg-emerald-500/15 border border-emerald-500/30 text-emerald-300 font-mono text-[11px]">
              <ShieldCheck className="w-3.5 h-3.5" />
              Governed View: {parity.deployed_view} ({parity.target_kind})
            </span>
          )}
        </div>

        <form onSubmit={handleAsk} className="flex gap-2">
          <input
            type="text"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            placeholder="Ask a governed business question (e.g. What are Gross Bookings or Total Sales?)..."
            className="flex-1 rounded-md bg-slate-900 border border-slate-700 px-3 py-2 text-xs text-slate-100 focus:border-cyan-400 focus:outline-none"
          />
          <button
            type="submit"
            disabled={!activeProjectId}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-md bg-cyan-500 hover:bg-cyan-400 text-slate-950 text-xs font-semibold"
          >
            <Send className="w-3.5 h-3.5" />
            Ask AI
          </button>
        </form>

        {sampleMetrics.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
            <span className="text-slate-400">Select metric question:</span>
            {sampleMetrics.map((m) => {
              const qLabel = `What is ${m.synonyms?.[0] || m.name}?`;
              return (
                <button
                  key={m.metric_id}
                  type="button"
                  onClick={() => {
                    setQuestion(qLabel);
                    runQuestion(qLabel);
                  }}
                  className="px-2.5 py-0.5 rounded-full bg-slate-900 hover:bg-slate-800 border border-slate-700 text-cyan-300"
                >
                  {qLabel}
                </button>
              );
            })}
          </div>
        )}

        {savedMsg && (
          <div className="p-2.5 rounded bg-emerald-950/50 border border-emerald-600/40 text-xs text-emerald-200">
            {savedMsg}
          </div>
        )}

        {answer && (
          <div className="p-4 rounded-md bg-slate-950 border border-slate-800 space-y-2.5 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold text-cyan-300">{answer.source}</span>
              <div className="flex items-center gap-2">
                <span className="font-mono text-[11px] text-slate-400">
                  View: {answer.deployed_view}
                </span>
                {answer.generated_sql && (
                  <button
                    type="button"
                    onClick={handleSaveVerified}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-emerald-600/20 hover:bg-emerald-600/30 border border-emerald-500/40 text-emerald-300 text-[11px]"
                  >
                    <BookmarkCheck className="w-3.5 h-3.5" />
                    Save as Verified Query
                  </button>
                )}
              </div>
            </div>
            <p className="text-slate-300">{answer.explanation}</p>
            {answer.generated_sql && (
              <pre className="p-2.5 rounded bg-slate-900 border border-slate-800 font-mono text-[11px] text-emerald-300 overflow-x-auto">
                {answer.generated_sql}
              </pre>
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
                    onClick={() => {
                      setQuestion(vq.question);
                      runQuestion(vq.question);
                    }}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-cyan-300 text-[11px]"
                  >
                    <Play className="w-3 h-3" />
                    Re-Run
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
