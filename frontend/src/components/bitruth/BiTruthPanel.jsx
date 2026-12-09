import React, { useState } from "react";
import { api } from "../../lib/api";
import BiTruthContextPanel from "./BiTruthContextPanel";
import BiTruthGateStatus from "./BiTruthGateStatus";
import BiTruthToolbar from "./BiTruthToolbar";
import BiTruthRunReport from "./BiTruthRunReport";
import BiTruthCasesList from "./BiTruthCasesList";
import BiTruthSchedules from "./BiTruthSchedules";
import BiTruthHistoryModal from "./BiTruthHistoryModal";
import InjectDialog from "./InjectDialog";
import TimeWindowEditor from "./TimeWindowEditor";

export default function BiTruthPanel({ activeProjectId, project, parity, ontology, truthGate, truthEval, onRunTruth, onClearTruth, onMessage }) {
  const [filter, setFilter] = useState("all");
  const [historyOpen, setHistoryOpen] = useState(false);
  const [injectOpen, setInjectOpen] = useState(false);
  const [windowOpen, setWindowOpen] = useState(false);
  const [busy, setBusy] = useState(false);

  const passingCount = (truthEval?.results || []).filter((r) => r.passed).length;

  const handleRun = async () => {
    setBusy(true);
    try {
      await onRunTruth();
    } finally {
      setBusy(false);
    }
  };

  const handleClear = async () => {
    if (!activeProjectId) return;
    setBusy(true);
    try {
      const res = await api.clearBiTruthCases(activeProjectId);
      if (onClearTruth) onClearTruth();
      if (onMessage) onMessage(`Cleared ${res.deleted_count ?? 0} BI-Truth case(s).`);
    } finally {
      setBusy(false);
    }
  };

  const handleInject = async () => {
    setBusy(true);
    try {
      const res = await api.injectTruthCases(activeProjectId, []);
      if (onMessage) onMessage(`Injected ${res.injected_count} verified query(ies) into Verified Queries.`);
      setInjectOpen(false);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4">
      <BiTruthContextPanel project={project} parity={parity} />
      <BiTruthGateStatus gate={truthGate} />
      <BiTruthToolbar
        filter={filter}
        onFilterChange={setFilter}
        onRun={handleRun}
        onClear={handleClear}
        hasCases={Boolean((truthEval?.results || []).length)}
        onOpenInject={() => setInjectOpen(true)}
        onOpenHistory={() => setHistoryOpen(true)}
        onOpenWindow={() => setWindowOpen(true)}
        busy={busy}
      />
      {truthEval && (
        <div className="space-y-3">
          <BiTruthRunReport truthEval={truthEval} />
          <BiTruthCasesList results={truthEval.results || []} filter={filter} />
        </div>
      )}
      <BiTruthSchedules />
      <BiTruthHistoryModal open={historyOpen} onClose={() => setHistoryOpen(false)} truthEval={truthEval} />
      <InjectDialog
        open={injectOpen}
        passingCount={passingCount}
        busy={busy}
        onCancel={() => setInjectOpen(false)}
        onConfirm={handleInject}
      />
      <TimeWindowEditor
        open={windowOpen}
        activeProjectId={activeProjectId}
        ontology={ontology}
        onClose={() => setWindowOpen(false)}
        onSaved={(res) => onMessage && onMessage(`Saved windowed case ${res.case_id} (${res.time_window})`)}
      />
    </div>
  );
}
