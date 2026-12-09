import React from "react";

export default function BiTruthHistoryModal({ open, onClose, truthEval }) {
  if (!open) return null;
  const rows = truthEval?.results || [];
  return (
    <div className="fixed inset-0 z-50 bg-black/70 flex items-center justify-center p-4">
      <div className="w-full max-w-2xl rounded-lg border border-slate-700 bg-slate-900 p-4 space-y-3 text-xs">
        <div className="flex items-center justify-between border-b border-slate-800 pb-2">
          <h3 className="font-semibold text-slate-100">BI-Truth Evaluation History</h3>
          <button type="button" onClick={onClose} className="px-2 py-0.5 rounded bg-slate-800 text-slate-300">
            Close
          </button>
        </div>
        {rows.length === 0 ? (
          <div className="text-slate-400">No evaluated cases in the current session yet.</div>
        ) : (
          <div className="max-h-72 overflow-y-auto divide-y divide-slate-800">
            {rows.map((r) => (
              <div key={r.case_id} className="py-1.5 flex items-center justify-between font-mono text-[11px]">
                <span className="text-slate-200 truncate">{r.question}</span>
                <span className={r.passed ? "text-emerald-300" : "text-rose-300"}>{r.verdict}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
