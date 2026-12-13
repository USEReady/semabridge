import React, { useState } from "react";
import { Activity, Bell, Play, Plus } from "lucide-react";
import { api } from "../lib/api";
import { useAbortableLoad } from "../hooks/useAbortableLoad";
import DriftStatusCard from "../components/drift/DriftStatusCard";
import DriftModeToggle from "../components/drift/DriftModeToggle";
import DriftSchedules from "../components/drift/DriftSchedules";
import DriftFindingsList from "../components/drift/DriftFindingsList";
import DriftFindingsTable from "../components/drift/DriftFindingsTable";
import GroupedProjectList from "../components/drift/GroupedProjectList";
import AIImpactModal from "../components/drift/AIImpactModal";

export function DriftMonitoringPage({ activeProjectId, projects = [], onSelectProject }) {
  const [events, setEvents] = useState([]);
  const [schedules, setSchedules] = useState([]);
  const [direction, setDirection] = useState("bi_side");
  const [cronExpr, setCronExpr] = useState("0 */6 * * *");
  const [schedDir, setSchedDir] = useState("both");
  const [webhookUrl, setWebhookUrl] = useState("");
  const [slackUrl, setSlackUrl] = useState("");
  const [emailTo, setEmailTo] = useState("");
  const [viewMode, setViewMode] = useState("list");
  const [stateFilter, setStateFilter] = useState("");
  const [categoryFilter, setCategoryFilter] = useState("");
  const [aiModalOpen, setAiModalOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");

  const refresh = useAbortableLoad(async (signal) => {
    try {
      const [evts, scheds] = await Promise.all([
        api.listDriftEvents(activeProjectId || "", { signal }, { state: stateFilter, category: categoryFilter }),
        api.listDriftSchedules(activeProjectId || "", { signal }),
      ]);
      setEvents(evts);
      setSchedules(scheds);
    } catch {
      // Keep last loaded events when offline or aborted.
    }
  }, `${activeProjectId || ""}:${stateFilter}:${categoryFilter}`);

  const handleCheckNow = async () => {
    if (!activeProjectId) return;
    setBusy(true);
    setError("");
    setMsg("");
    try {
      const res = await api.triggerDriftCheck({
        project_id: activeProjectId,
        direction,
        force_refresh: true,
        webhook_url: webhookUrl,
        slack_webhook_url: slackUrl,
      });
      setMsg(`Drift check completed (${res.severity.toUpperCase()}): ${res.summary}`);
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const handleSaveSchedule = async (e) => {
    e.preventDefault();
    if (!activeProjectId) return;
    setError("");
    try {
      await api.saveDriftSchedule({
        project_id: activeProjectId,
        cron_expr: cronExpr,
        direction: schedDir,
        webhook_url: webhookUrl,
        slack_webhook_url: slackUrl,
        email_to: emailTo,
      });
      setMsg(`Scheduled bidirectional drift monitor (${cronExpr}) saved.`);
      await refresh();
    } catch (err) {
      setError(err.message);
    }
  };

  const handleRunDue = async () => {
    setBusy(true);
    setError("");
    try {
      const res = await api.runDueDriftSchedules(activeProjectId || "");
      setMsg(`Executed ${res.executed_count} scheduled drift check(s).`);
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const activeProj = projects.find((p) => p.project_id === activeProjectId);
  const stateBreakdown = events.reduce((acc, ev) => {
    const st = ev.state || (ev.resolved ? "resolved" : "pending");
    acc[st] = (acc[st] || 0) + 1;
    return acc;
  }, {});
  const stateText = Object.entries(stateBreakdown)
    .map(([k, v]) => `${v} ${k}`)
    .join(", ");

  return (
    <div className="max-w-7xl mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-100 flex items-center gap-2">
            <Activity className="w-5 h-5 text-cyan-400" />
            Bidirectional Drift Monitoring &amp; Alerts
          </h1>
          <p className="text-xs text-slate-400">
            Detect BI-side formula/column mutations and warehouse-side schema drift against your deployed SIR Merkle snapshot.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          {onSelectProject && (
            <GroupedProjectList projects={projects} activeProjectId={activeProjectId} onSelect={onSelectProject} />
          )}
          <DriftModeToggle direction={direction} onChange={setDirection} />
          <button
            type="button"
            disabled={!activeProjectId}
            onClick={() => setAiModalOpen(true)}
            className="px-3 py-2 rounded-md bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200 font-medium disabled:opacity-50"
          >
            AI Impact
          </button>
          <button
            type="button"
            disabled={!activeProjectId || busy}
            onClick={handleCheckNow}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-md bg-cyan-500 hover:bg-cyan-400 disabled:opacity-50 text-slate-950 font-semibold"
          >
            <Play className="w-3.5 h-3.5" />
            {busy ? "Scanning..." : "Run Live Drift Check"}
          </button>
        </div>
      </div>

      <DriftStatusCard latestEvent={events[0]} activeProject={activeProj} direction={direction} />

      {error && <div role="alert" className="p-3 rounded-md bg-rose-950/60 border border-rose-700/60 text-xs text-rose-200">{error}</div>}
      {msg && <div role="status" className="p-3 rounded-md bg-emerald-950/50 border border-emerald-600/40 text-xs text-emerald-200">{msg}</div>}

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <form onSubmit={handleSaveSchedule} className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-3 text-xs">
          <div className="flex items-center gap-2 font-semibold text-slate-100 text-sm">
            <Bell className="w-4 h-4 text-amber-400" />
            Schedule Automated Drift Checks &amp; Webhooks
          </div>
          <div className="grid grid-cols-2 gap-3">
            <select value={cronExpr} onChange={(e) => setCronExpr(e.target.value)} className="rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-slate-100">
              <option value="0 * * * *">Every Hour</option>
              <option value="0 */6 * * *">Every 6 Hours</option>
              <option value="0 8 * * *">Daily at 08:00 UTC</option>
            </select>
            <select value={schedDir} onChange={(e) => setSchedDir(e.target.value)} className="rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-slate-100">
              <option value="both">Bidirectional</option>
              <option value="bi_side">BI-Side Only</option>
              <option value="data_side">Warehouse-Side Only</option>
            </select>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <input value={slackUrl} onChange={(e) => setSlackUrl(e.target.value)} placeholder="Slack Webhook URL (optional)" className="rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-slate-100" />
            <input value={webhookUrl} onChange={(e) => setWebhookUrl(e.target.value)} placeholder="Generic Webhook URL (optional)" className="rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-slate-100" />
          </div>
          <div className="flex items-center justify-between gap-3">
            <input value={emailTo} onChange={(e) => setEmailTo(e.target.value)} placeholder="Notification email (optional)" className="flex-1 rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-slate-100" />
            <button type="submit" disabled={!activeProjectId} className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-100 font-medium">
              <Plus className="w-3.5 h-3.5 text-cyan-400" />
              Save Drift Schedule
            </button>
          </div>
        </form>

        <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5">
          <DriftSchedules
            schedules={schedules}
            busy={busy}
            onRunDue={handleRunDue}
            onDelete={async (id) => {
              setError("");
              try {
                await api.deleteDriftSchedule(id);
                await refresh();
              } catch (err) {
                setError(err?.message || String(err));
              }
            }}
          />
        </div>
      </div>

      <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-semibold text-slate-100 text-sm">
            Drift Detection Feed ({events.length}){stateText ? ` — ${stateText}` : ""}
          </h2>
          <div className="flex items-center gap-2 text-xs">
            <select
              aria-label="Filter by state"
              value={stateFilter}
              onChange={(e) => setStateFilter(e.target.value)}
              className="rounded bg-slate-900 border border-slate-700 px-2 py-0.5 text-slate-200"
            >
              <option value="">All states</option>
              <option value="pending">pending</option>
              <option value="acknowledged">acknowledged</option>
              <option value="approved">approved</option>
              <option value="ignored">ignored</option>
              <option value="resolved">resolved</option>
            </select>
            <select
              aria-label="Filter by category"
              value={categoryFilter}
              onChange={(e) => setCategoryFilter(e.target.value)}
              className="rounded bg-slate-900 border border-slate-700 px-2 py-0.5 text-slate-200"
            >
              <option value="">All categories</option>
              <option value="ADDITION">ADDITION</option>
              <option value="DESCRIPTION_DRIFT">DESCRIPTION_DRIFT</option>
              <option value="MODIFIED">MODIFIED</option>
              <option value="REMOVED">REMOVED</option>
              <option value="JOIN_CHANGED">JOIN_CHANGED</option>
            </select>
            <div className="inline-flex rounded border border-slate-700 bg-slate-900 p-0.5 text-xs">
            {["list", "table"].map((m) => (
              <button
                key={m}
                type="button"
                onClick={() => setViewMode(m)}
                className={`px-2 py-0.5 rounded capitalize ${viewMode === m ? "bg-cyan-500/20 text-cyan-300" : "text-slate-400"}`}
              >
                {m}
              </button>
            ))}
            </div>
          </div>
        </div>
        {viewMode === "table" ? (
          <DriftFindingsTable
            events={events}
            onReviewFinding={async (findingId, action) => {
              setError("");
              try {
                if (action === "acknowledge") await api.acknowledgeDriftFinding(findingId);
                else if (action === "approve_warehouse_change") await api.approveWarehouseChangeFinding(findingId);
                else if (action === "ignore") await api.ignoreDriftFinding(findingId);
                await refresh();
              } catch (err) {
                setError(err?.message || String(err));
              }
            }}
          />
        ) : (
          <DriftFindingsList
            events={events}
            onAcknowledge={async (id) => {
              setError("");
              try {
                await api.acknowledgeDriftEvent(id);
                await refresh();
              } catch (err) {
                setError(err?.message || String(err));
              }
            }}
            onResolve={async (id) => {
              setError("");
              try {
                await api.resolveDriftEvent(id);
                await refresh();
              } catch (err) {
                setError(err?.message || String(err));
              }
            }}
            onReviewFinding={async (findingId, action) => {
              setError("");
              try {
                if (action === "acknowledge") await api.acknowledgeDriftFinding(findingId);
                else if (action === "approve_warehouse_change") await api.approveWarehouseChangeFinding(findingId);
                else if (action === "ignore") await api.ignoreDriftFinding(findingId);
                await refresh();
              } catch (err) {
                setError(err?.message || String(err));
              }
            }}
          />
        )}
      </div>
      <AIImpactModal open={aiModalOpen} activeProjectId={activeProjectId} onClose={() => setAiModalOpen(false)} />
    </div>
  );
}
