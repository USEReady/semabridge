import React, { useCallback, useEffect, useState } from "react";
import {
  Activity,
  Bell,
  CheckCircle2,
  Clock,
  Play,
  Plus,
  Trash2,
  AlertTriangle,
} from "lucide-react";
import { api } from "../lib/api";

export function DriftMonitoringPage({ activeProjectId, projects = [] }) {
  const [events, setEvents] = useState([]);
  const [schedules, setSchedules] = useState([]);
  const [direction, setDirection] = useState("bi_side");
  const [cronExpr, setCronExpr] = useState("0 */6 * * *");
  const [schedDir, setSchedDir] = useState("both");
  const [webhookUrl, setWebhookUrl] = useState("");
  const [slackUrl, setSlackUrl] = useState("");
  const [emailTo, setEmailTo] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      const [evts, scheds] = await Promise.all([
        api.listDriftEvents(activeProjectId || ""),
        api.listDriftSchedules(activeProjectId || ""),
      ]);
      setEvents(evts);
      setSchedules(scheds);
    } catch {
      // ignore offline
    }
  }, [activeProjectId]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const handleCheckNow = async () => {
    if (!activeProjectId) return;
    setBusy(true);
    setError("");
    setMsg("");
    try {
      const res = await api.triggerDriftCheck({
        project_id: activeProjectId,
        direction,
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

  const activeProj = projects.find((p) => p.project_id === activeProjectId);

  return (
    <div className="max-w-6xl space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-4">
        <div>
          <h1 className="text-lg font-semibold text-slate-100 flex items-center gap-2">
            <Activity className="w-5 h-5 text-cyan-400" />
            Bidirectional Drift Monitoring &amp; Alerts
          </h1>
          <p className="text-xs text-slate-400">
            Detect BI-side formula/column mutations and warehouse-side view/table schema drift against your deployed SIR Merkle snapshot.
          </p>
        </div>

        <div className="flex items-center gap-2 text-xs">
          <select
            value={direction}
            onChange={(e) => setDirection(e.target.value)}
            className="rounded-md bg-slate-900 border border-slate-700 px-3 py-2 text-slate-100"
          >
            <option value="bi_side">BI-Side Drift (Power BI / Fabric / Tableau)</option>
            <option value="data_side">Warehouse-Side Drift (Snowflake / Databricks)</option>
          </select>
          <button
            type="button"
            disabled={!activeProjectId || busy}
            onClick={handleCheckNow}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-md bg-cyan-500 hover:bg-cyan-400 disabled:opacity-50 text-slate-950 font-semibold"
          >
            <Play className="w-3.5 h-3.5" />
            {busy ? "Scanning Merkle DAG..." : "Run Live Drift Check"}
          </button>
        </div>
      </div>

      {error && (
        <div className="p-3 rounded-md bg-rose-950/60 border border-rose-700/60 text-xs text-rose-200">
          {error}
        </div>
      )}
      {msg && (
        <div className="p-3 rounded-md bg-emerald-950/50 border border-emerald-600/40 text-xs text-emerald-200">
          {msg}
        </div>
      )}

      {/* Persistent Drift Schedules & Webhook/Slack Alerting */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <form
          onSubmit={handleSaveSchedule}
          className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-3.5 text-xs"
        >
          <div className="flex items-center gap-2 font-semibold text-slate-100 text-sm">
            <Bell className="w-4 h-4 text-amber-400" />
            Schedule Automated Drift Checks &amp; Webhooks
          </div>
          <div className="text-[11px] text-slate-400">
            Target Project:{" "}
            <span className="font-mono text-cyan-300">
              {activeProj ? activeProj.name : "Select a project in top bar"}
            </span>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-slate-300 mb-1">Cron Schedule</label>
              <select
                value={cronExpr}
                onChange={(e) => setCronExpr(e.target.value)}
                className="w-full rounded bg-slate-950 border border-slate-700 px-2.5 py-1.5 font-mono text-slate-100"
              >
                <option value="0 * * * *">Every Hour (0 * * * *)</option>
                <option value="0 */6 * * *">Every 6 Hours (0 */6 * * *)</option>
                <option value="0 0 * * *">Daily Midnight UTC (0 0 * * *)</option>
                <option value="0 8 * * 1">Weekly Monday 08:00 (0 8 * * 1)</option>
              </select>
            </div>
            <div>
              <label className="block text-slate-300 mb-1">Direction</label>
              <select
                value={schedDir}
                onChange={(e) => setSchedDir(e.target.value)}
                className="w-full rounded bg-slate-950 border border-slate-700 px-2.5 py-1.5 text-slate-100"
              >
                <option value="both">Bidirectional (BI + Warehouse)</option>
                <option value="bi_side">BI Source Only</option>
                <option value="data_side">Warehouse Target Only</option>
              </select>
            </div>
          </div>
          <div>
            <label className="block text-slate-400 mb-1">Slack Incoming Webhook URL (optional)</label>
            <input
              type="text"
              value={slackUrl}
              onChange={(e) => setSlackUrl(e.target.value)}
              placeholder="https://hooks.slack.com/services/..."
              className="w-full rounded bg-slate-950 border border-slate-700 px-3 py-1.5 font-mono text-slate-100"
            />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-slate-400 mb-1">PagerDuty / Generic Webhook URL</label>
              <input
                type="text"
                value={webhookUrl}
                onChange={(e) => setWebhookUrl(e.target.value)}
                placeholder="https://events.pagerduty.com/..."
                className="w-full rounded bg-slate-950 border border-slate-700 px-3 py-1.5 font-mono text-slate-100"
              />
            </div>
            <div>
              <label className="block text-slate-400 mb-1">Notification Email</label>
              <input
                type="text"
                value={emailTo}
                onChange={(e) => setEmailTo(e.target.value)}
                placeholder="bi-governance@company.com"
                className="w-full rounded bg-slate-950 border border-slate-700 px-3 py-1.5 font-mono text-slate-100"
              />
            </div>
          </div>
          <button
            type="submit"
            disabled={!activeProjectId}
            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-100 font-medium"
          >
            <Plus className="w-3.5 h-3.5 text-cyan-400" />
            Save Drift Schedule
          </button>
        </form>

        <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-3 text-xs">
          <div className="flex items-center gap-2 font-semibold text-slate-100 text-sm">
            <Clock className="w-4 h-4 text-cyan-400" />
            Active Drift Schedules ({schedules.length})
          </div>
          {schedules.length === 0 ? (
            <p className="text-slate-400">No recurring drift schedules configured yet.</p>
          ) : (
            <div className="divide-y divide-slate-800 border border-slate-800 rounded">
              {schedules.map((s) => (
                <div key={s.schedule_id} className="p-3 flex items-center justify-between gap-2">
                  <div>
                    <div className="font-mono text-cyan-300">
                      {s.cron_expr} · <span className="text-slate-200">{s.direction}</span>
                    </div>
                    <div className="text-[11px] text-slate-400">
                      Project: {s.project_id}
                      {s.email_to ? ` · ${s.email_to}` : ""}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={async () => {
                      await api.deleteDriftSchedule(s.schedule_id);
                      await refresh();
                    }}
                    className="p-1.5 rounded bg-rose-950/50 text-rose-300 hover:bg-rose-900/60"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Drift Event Timeline */}
      <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-3">
        <h2 className="text-sm font-semibold text-slate-100">
          Drift Detection Feed ({events.length})
        </h2>
        {events.length === 0 ? (
          <div className="p-6 text-center text-xs text-slate-400">
            No drift events recorded yet. Sync a project and click &ldquo;Run Live Drift Check&rdquo; to verify schema &amp; measure alignment.
          </div>
        ) : (
          <div className="divide-y divide-slate-800 border border-slate-800 rounded text-xs">
            {events.map((ev) => (
              <div key={ev.event_id} className="p-3.5 flex items-start justify-between gap-4">
                <div className="space-y-1">
                  <div className="flex items-center gap-2">
                    <span
                      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded font-mono text-[10px] uppercase ${
                        ev.severity === "clean"
                          ? "bg-emerald-500/15 text-emerald-300"
                          : ev.severity === "breaking"
                          ? "bg-rose-500/15 text-rose-300"
                          : "bg-amber-500/15 text-amber-300"
                      }`}
                    >
                      {ev.severity === "clean" ? (
                        <CheckCircle2 className="w-3 h-3" />
                      ) : (
                        <AlertTriangle className="w-3 h-3" />
                      )}
                      {ev.severity}
                    </span>
                    <span className="font-mono text-cyan-300">{ev.direction}</span>
                    <span className="text-slate-400">
                      {new Date(ev.created_at).toLocaleString()}
                    </span>
                    {ev.resolved && (
                      <span className="px-2 py-0.5 rounded bg-slate-800 text-emerald-300 text-[10px]">
                        Resolved
                      </span>
                    )}
                  </div>
                  <div className="text-slate-200">{ev.summary}</div>
                </div>
                {!ev.resolved && ev.severity !== "clean" && (
                  <button
                    type="button"
                    onClick={async () => {
                      await api.resolveDriftEvent(ev.event_id);
                      await refresh();
                    }}
                    className="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 text-[11px] shrink-0"
                  >
                    Mark Resolved
                  </button>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

