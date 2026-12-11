import React, { useState } from "react";
import {
  CheckCircle2,
  XCircle,
  Trash2,
  PlugZap,
  Edit3,
  Plus,
  ShieldCheck,
} from "lucide-react";
import { api } from "../../lib/api";
import { FabricDeviceLoginButton } from "../FabricDeviceLoginButton";
import { PLUGIN_PRESETS } from "./accountPresets";
import { LocalWatchFoldersCard } from "./LocalWatchFoldersCard";

export function ConnectionsTab({ accounts = [], folders = [], isAdmin = false, onRefresh }) {
  const [editingId, setEditingId] = useState("");
  const [pluginId, setPluginId] = useState("snowflake");
  const [name, setName] = useState("");
  const [authMode, setAuthMode] = useState("key_pair");
  const [config, setConfig] = useState({});
  const [secrets, setSecrets] = useState({});
  const [busyId, setBusyId] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const preset = PLUGIN_PRESETS[pluginId] || PLUGIN_PRESETS.snowflake;

  const handlePluginSwitch = (nextPlugin) => {
    setPluginId(nextPlugin);
    setAuthMode(PLUGIN_PRESETS[nextPlugin].authModes[0]);
    setConfig({});
    setSecrets({});
    setEditingId("");
  };

  const handleSaveAccount = async (e) => {
    e.preventDefault();
    setError("");
    setNotice("");
    try {
      const cleanSecrets = Object.fromEntries(
        Object.entries(secrets).filter(([, v]) => String(v || "").trim() !== "")
      );
      const saved = await api.saveAccount({
        account_id: editingId,
        name: name.trim() || `${preset.label} Account`,
        plugin_id: pluginId,
        auth_mode: authMode,
        config,
        secrets: cleanSecrets,
      });
      setName("");
      setConfig({});
      setSecrets({});
      setEditingId("");
      setNotice(
        saved.secrets_cleared
          ? "Connection details changed, so the stored credentials were removed: edit the account and re-enter them."
          : "Account encrypted with Fernet Vault and saved."
      );
      await onRefresh();
    } catch (err) {
      setError(err.message);
    }
  };

  const handleEdit = (acc) => {
    setEditingId(acc.account_id);
    setPluginId(acc.plugin_id in PLUGIN_PRESETS ? acc.plugin_id : "snowflake");
    setName(acc.name);
    setAuthMode(acc.auth_mode);
    setConfig(acc.config || {});
    setSecrets({});
  };

  const handleTest = async (accountId) => {
    setBusyId(accountId);
    setError("");
    try {
      const res = await api.testAccount(accountId);
      setNotice(`${res.status.toUpperCase()}: ${res.message}`);
      await onRefresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusyId("");
    }
  };

  return (
    <div className="space-y-6">
      {error && (
        <div role="alert" className="p-3 rounded-md bg-rose-950/60 border border-rose-700/60 text-xs text-rose-200">
          {error}
        </div>
      )}
      {notice && (
        <div role="status" className="p-3 rounded-md bg-emerald-950/50 border border-emerald-600/40 text-xs text-emerald-200 flex items-center gap-2">
          <ShieldCheck className="w-4 h-4 text-emerald-400 shrink-0" />
          {notice}
        </div>
      )}

      {/* Saved Accounts List */}
      <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold text-slate-100">
              Saved Platform Accounts ({accounts.length})
            </h2>
            <p className="text-xs text-slate-400">
              Credentials are encrypted at rest via Fernet Vault and injected per-run via immutable RunCredentials (zero os.environ writes).
            </p>
          </div>
          <button
            type="button"
            onClick={async () => {
              setError("");
              try {
                const res = await api.importEnvAccounts();
                setNotice(`Synced ${res.imported_count} account(s) from workspace .env into Fernet Vault.`);
                await onRefresh();
              } catch (err) {
                setError(err.message);
              }
            }}
            className="px-3 py-1.5 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 text-xs font-medium text-cyan-300"
          >
            Sync Accounts from .env
          </button>
        </div>

        {accounts.length === 0 ? (
          <div className="p-4 rounded border border-dashed border-slate-800 text-xs text-slate-400">
            No saved accounts yet. Use the form below to configure Snowflake, Databricks, Fabric, or Tableau credentials once and reuse across projects.
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {accounts.map((acc) => (
              <div
                key={acc.account_id}
                className="p-3.5 rounded-lg border border-slate-800 bg-slate-950/70 space-y-2 text-xs"
              >
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <div className="font-semibold text-slate-100">{acc.name}</div>
                    <div className="text-[11px] font-mono text-cyan-300">
                      {acc.plugin_id.toUpperCase()}
                      {acc.auth_mode ? ` · ${acc.auth_mode}` : ""}
                    </div>
                  </div>
                  {acc.can_manage !== false && (
                  <span
                    className={`inline-flex items-center gap-1 px-2 py-0.5 rounded text-[10px] font-mono ${
                      acc.last_test_status === "connected"
                        ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                        : acc.last_test_status === "failed"
                        ? "bg-rose-500/15 text-rose-300 border border-rose-500/30"
                        : "bg-slate-800 text-slate-400"
                    }`}
                  >
                    {acc.last_test_status === "connected" ? (
                      <CheckCircle2 className="w-3 h-3" />
                    ) : acc.last_test_status === "failed" ? (
                      <XCircle className="w-3 h-3" />
                    ) : null}
                    {acc.last_test_status}
                  </span>
                  )}
                </div>

                <div className="text-[11px] font-mono text-slate-400 space-y-0.5">
                  {Object.entries(acc.config || {})
                    .filter(([, v]) => v)
                    .slice(0, 4)
                    .map(([k, v]) => (
                      <div key={k}>
                        {k}: <span className="text-slate-200">{String(v)}</span>
                      </div>
                    ))}
                  {Object.entries(acc.masked_secrets || {}).map(([k, v]) => (
                    <div key={k}>
                      {k}: <span className="text-amber-300">{v}</span>
                    </div>
                  ))}
                </div>

                {acc.last_test_message && (
                  <div className="text-[11px] text-slate-400 border-t border-slate-800/80 pt-1.5">
                    {acc.last_test_message}
                  </div>
                )}

                {acc.can_manage === false ? (
                  <div className="text-[11px] text-slate-500 pt-1">
                    Owned by {acc.owner}: only the owner or a tenant admin can test, edit, delete or bind it.
                  </div>
                ) : (
                <div className="flex items-center gap-2 pt-1">
                  <button
                    type="button"
                    disabled={busyId === acc.account_id}
                    onClick={() => handleTest(acc.account_id)}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-500/30 text-cyan-300 text-[11px]"
                  >
                    <PlugZap className="w-3 h-3" />
                    {busyId === acc.account_id ? "Testing..." : "Test Connection"}
                  </button>
                  <button
                    type="button"
                    onClick={() => handleEdit(acc)}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 text-[11px]"
                  >
                    <Edit3 className="w-3 h-3" />
                    Edit
                  </button>
                  <button
                    type="button"
                    onClick={async () => {
                      setError("");
                      try {
                        await api.deleteAccount(acc.account_id);
                        await onRefresh();
                      } catch (err) {
                        setError(err.message);
                      }
                    }}
                    aria-label={`Delete ${acc.name}`}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded bg-rose-950/50 hover:bg-rose-900/60 text-rose-300 text-[11px] ml-auto"
                  >
                    <Trash2 className="w-3 h-3" />
                  </button>
                </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Add / Update Account Form */}
      <form
        onSubmit={handleSaveAccount}
        className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-cyan-300">
            {editingId ? `Edit Account (${editingId})` : "Add Platform Connection"}
          </h3>
          <div className="flex flex-wrap items-center gap-2">
            {pluginId === "fabric" && (
              <FabricDeviceLoginButton
                onAuthenticated={async (acc) => {
                  setNotice(`Signed in to Microsoft Fabric as ${acc.config?.user || acc.name}.`);
                  await onRefresh();
                }}
              />
            )}
            <div className="flex gap-1.5">
              {Object.keys(PLUGIN_PRESETS).map((id) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => handlePluginSwitch(id)}
                  className={`px-2.5 py-1 rounded text-xs font-medium ${
                    pluginId === id
                      ? "bg-cyan-500 text-slate-950"
                      : "bg-slate-800 text-slate-300 hover:bg-slate-700"
                  }`}
                >
                  {id.toUpperCase()}
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
          <div>
            <label htmlFor="conn-connection-display-name" className="block text-slate-300 mb-1">Connection Display Name</label>
            <input id="conn-connection-display-name"
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={`e.g. Prod ${preset.label}`}
              className="w-full rounded bg-slate-950 border border-slate-700 px-3 py-1.5 text-slate-100"
            />
          </div>
          <div>
            <label htmlFor="conn-authentication-mode" className="block text-slate-300 mb-1">Authentication Mode</label>
            <select id="conn-authentication-mode"
              value={authMode}
              onChange={(e) => setAuthMode(e.target.value)}
              className="w-full rounded bg-slate-950 border border-slate-700 px-3 py-1.5 text-slate-100"
            >
              {preset.authModes.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
          </div>
          {preset.configFields.map((f) => (
            <div key={f.key}>
              <label htmlFor={`conn-${f.key}`} className="block text-slate-400 mb-1">{f.label}</label>
              <input id={`conn-${f.key}`}
                type="text"
                value={config[f.key] || ""}
                onChange={(e) => setConfig({ ...config, [f.key]: e.target.value })}
                placeholder={f.placeholder || ""}
                className="w-full rounded bg-slate-950 border border-slate-700 px-3 py-1.5 font-mono text-slate-100"
              />
            </div>
          ))}
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs pt-2 border-t border-slate-800">
          {preset.secretFields.map((sf) => (
            <div key={sf.key} className={sf.textarea ? "md:col-span-2" : ""}>
              <label htmlFor={`conn-secret-${sf.key}`} className="block text-amber-300/90 mb-1">{sf.label} (Encrypted)</label>
              {sf.textarea ? (
                <textarea id={`conn-secret-${sf.key}`}
                  rows={3}
                  value={secrets[sf.key] || ""}
                  onChange={(e) => setSecrets({ ...secrets, [sf.key]: e.target.value })}
                  placeholder="-----BEGIN PRIVATE KEY----- ..."
                  className="w-full rounded bg-slate-950 border border-slate-700 px-3 py-1.5 font-mono text-slate-100"
                />
              ) : (
                <input id={`conn-secret-${sf.key}`}
                  type="password"
                  value={secrets[sf.key] || ""}
                  onChange={(e) => setSecrets({ ...secrets, [sf.key]: e.target.value })}
                  placeholder={editingId ? "Leave blank to keep existing secret" : "Enter secret..."}
                  className="w-full rounded bg-slate-950 border border-slate-700 px-3 py-1.5 font-mono text-slate-100"
                />
              )}
            </div>
          ))}
        </div>

        <div className="flex justify-end gap-2">
          {editingId && (
            <button
              type="button"
              onClick={() => {
                setEditingId("");
                setName("");
                setConfig({});
                setSecrets({});
              }}
              className="px-3 py-1.5 rounded bg-slate-800 text-xs text-slate-300"
            >
              Cancel Edit
            </button>
          )}
          <button
            type="submit"
            className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded bg-cyan-500 hover:bg-cyan-400 text-slate-950 text-xs font-semibold"
          >
            <Plus className="w-3.5 h-3.5" />
            {editingId ? "Update Encrypted Account" : "Save Encrypted Account"}
          </button>
        </div>
      </form>

      <LocalWatchFoldersCard
        folders={folders}
        isAdmin={isAdmin}
        onRefresh={onRefresh}
        onNotice={setNotice}
        onError={setError}
      />
    </div>
  );
}
