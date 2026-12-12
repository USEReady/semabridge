import React, { useCallback, useEffect, useState } from "react";
import { AlertTriangle, CalendarClock, CheckCircle2, Play, Save } from "lucide-react";
import { api } from "../lib/api";

export function SyncScheduleCard({ projectId, onRunCompleted }) {
  const [sched, setSched] = useState(null);
  const [saving, setSaving] = useState(false);
  const [running, setRunning] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    if (!projectId) return;
    try {
      const res = await api.getSyncSchedule(projectId);
      setSched(res.schedule);
    } catch (err) {
      setError(err?.message || "Could not load sync schedule.");
    }
  }, [projectId]);

  useEffect(() => {
    let cancelled = false;
    Promise.resolve().then(() => {
      if (!cancelled) void load();
    });
    return () => { cancelled = true; };
  }, [load]);

  const handleSave = async (override = null) => {
    if (!sched) return;
    const payload = override || sched;
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const res = await api.saveSyncSchedule(projectId, {
        enabled: Boolean(payload.enabled),
        cadence: payload.cadence,
        hour_utc: Number(payload.hour_utc || 0),
        mode: payload.mode,
        block_on_breaking_removals: Boolean(payload.block_on_breaking_removals),
        webhook_url: payload.webhook_url || "",
      });
      setSched(res.schedule);
      setNotice(res.schedule.enabled ? "Scheduled Upsert Sync saved & active." : "Sync schedule saved (disabled).");
    } catch (err) {
      setError(err?.message || "Could not save schedule.");
    } finally {
      setSaving(false);
    }
  };

  const handleRunNow = async () => {
    setRunning(true);
    setError("");
    setNotice("");
    try {
      const res = await api.runSyncScheduleNow(projectId);
      if (res.schedule) setSched(res.schedule);
      if (res.status === "succeeded" || res.status === "skipped_unchanged") {
        setNotice(res.summary || `Scheduled sync completed (${res.status}).`);
      } else {
        setError(res.summary || `Scheduled sync halted (${res.status}).`);
      }
      if (onRunCompleted) onRunCompleted(res);
    } catch (err) {
      setError(err?.message || "Scheduled sync failed.");
    } finally {
      setRunning(false);
    }
  };

  if (!sched) return null;

  return (
    <div
      className="rounded-lg border p-4 space-y-3 text-xs"
      style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-main)" }}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <CalendarClock className="w-4 h-4" style={{ color: "var(--accent-primary)" }} />
          <div>
            <div className="font-semibold" style={{ color: "var(--text-primary)" }}>
              Scheduled Upsert Sync (Fail-Closed Dry-Run → Deploy)
            </div>
            <div className="text-[11px]" style={{ color: "var(--text-secondary)" }}>
              Runs Dry-Run first; skips DDL if unchanged, halts before deploy on DuckDB failure or breaking removals, and auto-pauses after 3 consecutive failures.
            </div>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={running}
            onClick={handleRunNow}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md border text-xs font-medium disabled:opacity-50"
            style={{ backgroundColor: "var(--bg-button)", borderColor: "var(--border-main)", color: "var(--text-primary)" }}
          >
            <Play className="w-3 h-3" />
            {running ? "Running..." : "Run Scheduled Sync Now"}
          </button>
          <button
            type="button"
            disabled={saving}
            onClick={() => handleSave()}
            className="inline-flex items-center gap-1 px-3 py-1.5 rounded-md text-xs font-semibold text-white disabled:opacity-50"
            style={{ backgroundColor: "var(--accent-primary)" }}
          >
            <Save className="w-3 h-3" />
            {saving ? "Saving..." : "Save Schedule"}
          </button>
        </div>
      </div>

      {sched.paused_reason && (
        <div
          role="alert"
          className="rounded-md border px-3 py-2 flex flex-wrap items-center justify-between gap-2"
          style={{ backgroundColor: "var(--color-warning-bg)", borderColor: "var(--color-warning)", color: "var(--color-warning)" }}
        >
          <span className="flex items-center gap-1.5 font-medium">
            <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
            {sched.paused_reason}
          </span>
          <button
            type="button"
            onClick={() => handleSave({ ...sched, enabled: true })}
            className="px-2.5 py-0.5 rounded bg-amber-600 text-white text-[11px] font-semibold"
          >
            Resume Schedule
          </button>
        </div>
      )}

      {error && (
        <div role="alert" className="rounded border px-3 py-2 font-medium"
          style={{ backgroundColor: "var(--color-error-bg)", borderColor: "var(--color-error)", color: "var(--color-error)" }}>
          {error}
        </div>
      )}
      {notice && (
        <div className="rounded border px-3 py-2 font-medium flex items-center gap-1.5"
          style={{ backgroundColor: "var(--color-success-bg)", borderColor: "var(--color-success)", color: "var(--color-success)" }}>
          <CheckCircle2 className="w-3.5 h-3.5 shrink-0" />
          {notice}
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
        <label className="flex items-center gap-2 font-medium cursor-pointer" style={{ color: "var(--text-primary)" }}>
          <input
            type="checkbox"
            checked={Boolean(sched.enabled)}
            onChange={(e) => setSched((s) => ({ ...s, enabled: e.target.checked }))}
          />
          Enable Scheduled Sync
        </label>

        <div>
          <label htmlFor="sync-sched-cadence" className="block text-[10px] uppercase mb-1" style={{ color: "var(--text-tertiary)" }}>
            Cadence
          </label>
          <select
            id="sync-sched-cadence"
            value={sched.cadence}
            onChange={(e) => setSched((s) => ({ ...s, cadence: e.target.value }))}
            className="w-full rounded border px-2 py-1 text-xs"
            style={{ backgroundColor: "var(--bg-input)", borderColor: "var(--border-main)", color: "var(--text-primary)" }}
          >
            <option value="hourly">Hourly</option>
            <option value="every_6h">Every 6 hours</option>
            <option value="daily">Daily</option>
            <option value="weekly">Weekly</option>
          </select>
        </div>

        <div>
          <label htmlFor="sync-sched-mode" className="block text-[10px] uppercase mb-1" style={{ color: "var(--text-tertiary)" }}>
            Sync Mode
          </label>
          <select
            id="sync-sched-mode"
            value={sched.mode}
            onChange={(e) => setSched((s) => ({ ...s, mode: e.target.value }))}
            className="w-full rounded border px-2 py-1 text-xs"
            style={{ backgroundColor: "var(--bg-input)", borderColor: "var(--border-main)", color: "var(--text-primary)" }}
          >
            <option value="upsert">Upsert (Skip if unchanged)</option>
            <option value="full_override">Force Full Override</option>
          </select>
        </div>

        <div>
          <label htmlFor="sync-sched-hour" className="block text-[10px] uppercase mb-1" style={{ color: "var(--text-tertiary)" }}>
            Run Hour (UTC)
          </label>
          <input
            id="sync-sched-hour"
            type="number"
            min={0}
            max={23}
            value={sched.hour_utc ?? 2}
            onChange={(e) => setSched((s) => ({ ...s, hour_utc: Number(e.target.value) }))}
            className="w-full rounded border px-2 py-1 text-xs"
            style={{ backgroundColor: "var(--bg-input)", borderColor: "var(--border-main)", color: "var(--text-primary)" }}
          />
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
        <label className="flex items-center gap-2 cursor-pointer" style={{ color: "var(--text-secondary)" }}>
          <input
            type="checkbox"
            checked={Boolean(sched.block_on_breaking_removals)}
            onChange={(e) => setSched((s) => ({ ...s, block_on_breaking_removals: e.target.checked }))}
          />
          Halt deploy if tables or metrics are removed (require manual review)
        </label>
        <input
          type="url"
          aria-label="Failure alert webhook URL"
          value={sched.webhook_url || ""}
          onChange={(e) => setSched((s) => ({ ...s, webhook_url: e.target.value }))}
          placeholder="Optional Slack / Webhook URL for Dry-Run failure alerts..."
          className="flex-1 min-w-[240px] rounded border px-2.5 py-1 text-xs"
          style={{ backgroundColor: "var(--bg-input)", borderColor: "var(--border-main)", color: "var(--text-primary)" }}
        />
      </div>

      {(sched.last_status || sched.next_run_at) && (
        <div className="pt-2 border-t flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono" style={{ borderColor: "var(--border-main)", color: "var(--text-secondary)" }}>
          <span>Last: {sched.last_status || "never"}{sched.last_summary ? ` — ${sched.last_summary}` : ""}</span>
          {sched.next_run_at && <span>Next UTC: {sched.next_run_at.replace("T", " ").slice(0, 16)}</span>}
        </div>
      )}
    </div>
  );
}

