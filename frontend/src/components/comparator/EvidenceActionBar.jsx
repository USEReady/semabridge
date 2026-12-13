import React from "react";
import { CheckCircle2, Download } from "lucide-react";
import { api } from "../../lib/api";

export default function EvidenceActionBar({ activeProjectId, approvalsCount = 0, onApprove }) {
  if (!activeProjectId) return null;
  return (
    <div className="flex flex-wrap gap-2">
      {onApprove && (
        <button
          type="button"
          onClick={onApprove}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-medium"
        >
          <CheckCircle2 className="w-3.5 h-3.5" />
          Approve Evidence ({approvalsCount})
        </button>
      )}
      <a
        href={api.evidenceExportUrl(activeProjectId)}
        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-slate-800 hover:bg-slate-700 border border-slate-700 text-xs text-slate-200"
      >
        <Download className="w-3.5 h-3.5 text-cyan-400" />
        Export .xlsx
      </a>
      <a
        href={api.evidencePdfExportUrl(activeProjectId)}
        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-slate-800 hover:bg-slate-700 border border-slate-700 text-xs text-slate-200"
      >
        <Download className="w-3.5 h-3.5 text-amber-400" />
        Export .pdf
      </a>
    </div>
  );
}
