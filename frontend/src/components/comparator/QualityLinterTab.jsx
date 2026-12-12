import React, { useEffect, useState } from "react";
import { api } from "../../lib/api";

export default function QualityLinterTab({ activeProjectId }) {
  const [linterReport, setLinterReport] = useState(null);
  const [loading, setLoading] = useState(false);

  const loadLinter = async () => {
    if (!activeProjectId) return;
    setLoading(true);
    try {
      setLinterReport(await api.getSirLinter(activeProjectId));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!activeProjectId) return;
    let cancelled = false;
    api.getSirLinter(activeProjectId).then(
      (res) => {
        if (!cancelled) setLinterReport(res);
      },
      () => {
        if (!cancelled) setLinterReport(null);
      }
    );
    return () => {
      cancelled = true;
    };
  }, [activeProjectId]);

  if (loading && !linterReport) {
    return <div className="text-xs text-slate-400">Running SIR Linter...</div>;
  }

  return (
    <div className="space-y-2 text-xs">
      {!linterReport ? (
        <button type="button" onClick={loadLinter} className="px-3 py-1.5 rounded bg-slate-800 text-slate-200">
          Run SIR Linter
        </button>
      ) : (
        <div className="space-y-1">
          <div className={linterReport.passed ? "text-emerald-300 font-semibold" : "text-rose-300 font-semibold"}>
            {linterReport.passed ? "LINTER PASSED" : "LINTER FAILED"} · {linterReport.error_count} error(s),{" "}
            {linterReport.warning_count} warning(s)
          </div>
          {linterReport.findings.slice(0, 12).map((f, idx) => (
            <div key={idx} className="text-slate-300 font-mono">
              [{f.severity}] {f.rule}: {f.message}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
