import React from "react";

export default function InjectDialog({ open, passingCount = 0, onCancel, onConfirm, busy = false }) {
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 bg-black/70 flex items-center justify-center p-4">
      <div className="w-full max-w-md rounded-lg border border-slate-700 bg-slate-900 p-4 space-y-3 text-xs">
        <h3 className="font-semibold text-slate-100 text-sm">Inject Verified BI-Truth Cases</h3>
        <p className="text-slate-300">
          Promote <strong className="text-emerald-300">{passingCount}</strong> passing BI-Truth case(s) into the
          Ask AI Verified Queries library for this project?
        </p>
        <div className="flex justify-end gap-2 pt-2">
          <button type="button" onClick={onCancel} className="px-3 py-1.5 rounded bg-slate-800 text-slate-200">
            Cancel
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={onConfirm}
            className="px-3 py-1.5 rounded bg-emerald-600 hover:bg-emerald-500 text-white font-semibold disabled:opacity-50"
          >
            {busy ? "Injecting..." : "Confirm Injection"}
          </button>
        </div>
      </div>
    </div>
  );
}
