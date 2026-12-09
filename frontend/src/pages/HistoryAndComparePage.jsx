import React, { useState } from "react";
import { History, RotateCcw, GitCompare, Users } from "lucide-react";
import { api } from "../lib/api";
import { useAbortableLoad } from "../hooks/useAbortableLoad";

export function HistoryAndComparePage({ activeProjectId, onRefresh }) {
  const [project, setProject] = useState(null);
  const [leftSnap, setLeftSnap] = useState("");
  const [rightSnap, setRightSnap] = useState("");
  const [diffResult, setDiffResult] = useState(null);
  const [memberUser, setMemberUser] = useState("");
  const [memberRole, setMemberRole] = useState("viewer");
  const [audits, setAudits] = useState([]);
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");

  const loadAll = useAbortableLoad(async (signal) => {
    try {
      const aud = await api.listAudit(activeProjectId || "", { signal });
      setAudits(aud);
      if (activeProjectId) {
        const proj = await api.getProject(activeProjectId, { signal });
        setProject(proj);
        const snaps = proj.snapshots || [];
        if (snaps.length >= 2) {
          setLeftSnap(snaps[1].snapshot_id);
          setRightSnap(snaps[0].snapshot_id);
        } else if (snaps.length === 1) {
          setLeftSnap(snaps[0].snapshot_id);
          setRightSnap(snaps[0].snapshot_id);
        }
      }
    } catch {
      // Offline or cancelled: keep the last loaded history.
    }
  }, activeProjectId);

  const handleCompare = async () => {
    if (!leftSnap || !rightSnap) return;
    setError("");
    try {
      const res = await api.compareSnapshots(leftSnap, rightSnap);
      setDiffResult(res);
    } catch (err) {
      setError(err.message);
    }
  };

  const handleRollback = async (snapshotId, version) => {
    if (!activeProjectId) return;
    setError("");
    try {
      const res = await api.rollbackSnapshot(activeProjectId, snapshotId);
      setMsg(`Rolled back project to Snapshot v${version} (created new head v${res.version}).`);
      await loadAll();
      if (onRefresh) await onRefresh();
    } catch (err) {
      setError(err.message);
    }
  };

  const handleGrantRole = async (e) => {
    e.preventDefault();
    if (!activeProjectId || !memberUser.trim()) return;
    await api.grantMemberRole(activeProjectId, {
      user_id: memberUser.trim(),
      role: memberRole,
    });
    setMsg(`Granted '${memberRole}' access to ${memberUser.trim()}.`);
    setMemberUser("");
    await loadAll();
  };

  const snapshots = project?.snapshots || [];

  return (
    <div className="max-w-6xl space-y-6">
      <div className="border-b border-slate-800 pb-4">
        <h1 className="text-lg font-semibold text-slate-100 flex items-center gap-2">
          <History className="w-5 h-5 text-cyan-400" />
          Versioned SIR Snapshots, Rollback, RBAC &amp; Audit Trail
        </h1>
        <p className="text-xs text-slate-400">
          Compare Merkle-hashed SIR versions side-by-side, execute one-click rollbacks, manage project RBAC, and inspect immutable audit logs.
        </p>
      </div>

      {error && (
        <div role="alert" className="p-3 rounded bg-rose-950/60 border border-rose-700/60 text-xs text-rose-200">
          {error}
        </div>
      )}
      {msg && (
        <div role="status" className="p-3 rounded bg-emerald-950/50 border border-emerald-600/40 text-xs text-emerald-200">
          {msg}
        </div>
      )}

      {/* Snapshot Timeline + One-Click Rollback */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5 text-xs">
        <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-3">
          <h2 className="text-sm font-semibold text-slate-100">
            SIR Snapshot Timeline ({snapshots.length})
          </h2>
          {snapshots.length === 0 ? (
            <p className="text-slate-400">No snapshots saved yet. Execute a Sync to record v1.</p>
          ) : (
            <div className="divide-y divide-slate-800 border border-slate-800 rounded max-h-64 overflow-y-auto">
              {snapshots.map((s, idx) => (
                <div key={s.snapshot_id} className="p-3 flex items-center justify-between gap-2">
                  <div>
                    <div className="font-semibold text-slate-100">
                      v{s.version}{" "}
                      <span className="font-mono text-[11px] text-cyan-300">({s.snapshot_id})</span>
                    </div>
                    <div className="text-[11px] font-mono text-slate-400">
                      Merkle: {s.model_hash.slice(0, 16)}… · by {s.created_by}
                    </div>
                  </div>
                  {idx > 0 && (
                    <button
                      type="button"
                      onClick={() => handleRollback(s.snapshot_id, s.version)}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-amber-500/15 hover:bg-amber-500/25 border border-amber-500/30 text-amber-300 text-[11px]"
                    >
                      <RotateCcw className="w-3 h-3" />
                      Rollback
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Snapshot Diff Comparator */}
        <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-3">
          <h2 className="text-sm font-semibold text-slate-100 flex items-center gap-2">
            <GitCompare className="w-4 h-4 text-cyan-400" />
            Snapshot Version Diff Comparator
          </h2>
          <div className="grid grid-cols-2 gap-2">
            <select aria-label="Left snapshot"
              value={leftSnap}
              onChange={(e) => setLeftSnap(e.target.value)}
              className="rounded bg-slate-950 border border-slate-700 px-2.5 py-1.5 font-mono text-slate-100"
            >
              <option value="">Base Snapshot...</option>
              {snapshots.map((s) => (
                <option key={s.snapshot_id} value={s.snapshot_id}>
                  v{s.version} ({s.snapshot_id})
                </option>
              ))}
            </select>
            <select aria-label="Right snapshot"
              value={rightSnap}
              onChange={(e) => setRightSnap(e.target.value)}
              className="rounded bg-slate-950 border border-slate-700 px-2.5 py-1.5 font-mono text-slate-100"
            >
              <option value="">Target Snapshot...</option>
              {snapshots.map((s) => (
                <option key={s.snapshot_id} value={s.snapshot_id}>
                  v{s.version} ({s.snapshot_id})
                </option>
              ))}
            </select>
          </div>
          <button
            type="button"
            disabled={!leftSnap || !rightSnap}
            onClick={handleCompare}
            className="px-3.5 py-1.5 rounded bg-cyan-500 text-slate-950 font-semibold"
          >
            Compare Snapshots
          </button>

          {diffResult && (
            <div className="p-3 rounded bg-slate-950 border border-slate-800 font-mono text-[11px] space-y-1">
              <div className="text-slate-200">
                Comparing v{diffResult.left_version} → v{diffResult.right_version}:{" "}
                <span className={diffResult.is_clean ? "text-emerald-300" : "text-amber-300"}>
                  {diffResult.is_clean ? "IDENTICAL MERKLE GRAPH" : "DELTA DETECTED"}
                </span>
              </div>
              {diffResult.changed_tables.length > 0 && (
                <div className="text-cyan-300">
                  Changed Tables: {diffResult.changed_tables.join(", ")}
                </div>
              )}
              {diffResult.dirty_metrics.length > 0 && (
                <div className="text-amber-300">
                  Modified Metrics: {diffResult.dirty_metrics.join(", ")}
                </div>
              )}
              {diffResult.removed_metrics.length > 0 && (
                <div className="text-rose-300">
                  Removed Metrics: {diffResult.removed_metrics.join(", ")}
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* Project RBAC */}
      <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-3 text-xs">
        <div className="flex items-center gap-2 font-semibold text-slate-200">
          <Users className="w-4 h-4 text-cyan-400" />
          Project Role-Based Access Control (Viewer · Editor · Admin)
        </div>
        <form onSubmit={handleGrantRole} className="flex flex-wrap gap-2">
          <input aria-label="Member user ID or email"
            type="text"
            value={memberUser}
            onChange={(e) => setMemberUser(e.target.value)}
            placeholder="User ID or email (e.g. analyst@company.com)"
            className="flex-1 rounded bg-slate-950 border border-slate-700 px-3 py-1.5 text-slate-100"
          />
          <select aria-label="Member role"
            value={memberRole}
            onChange={(e) => setMemberRole(e.target.value)}
            className="rounded bg-slate-950 border border-slate-700 px-3 py-1.5 text-slate-100"
          >
            <option value="viewer">Viewer (Inspect &amp; Ask AI)</option>
            <option value="editor">Editor (Dry-Run &amp; Sync)</option>
            <option value="admin">Admin (Manage Config &amp; Roles)</option>
          </select>
          <button
            type="submit"
            disabled={!activeProjectId}
            className="px-3.5 py-1.5 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-100 font-medium"
          >
            Grant Access
          </button>
        </form>
      </div>

      {/* Audit Trail */}
      <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-3 text-xs">
        <h2 className="font-semibold text-slate-200">
          Immutable Control-Plane Audit Trail ({audits.length})
        </h2>
        <div className="divide-y divide-slate-800 border border-slate-800 rounded max-h-72 overflow-y-auto">
          {audits.map((a) => (
            <div key={a.audit_id} className="px-3 py-2 flex items-center justify-between">
              <div>
                <span className="font-mono text-cyan-300">{a.action}</span>{" "}
                <span className="text-slate-400">on {a.object_type}:</span>{" "}
                <span className="font-mono text-slate-200">{a.object_id}</span>
              </div>
              <div className="text-[11px] font-mono text-slate-400">
                {a.actor} · {new Date(a.created_at).toLocaleString()}
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

