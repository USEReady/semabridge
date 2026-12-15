import React, { useEffect, useState } from 'react';
import {
  CheckCircle2,
  Eye,
  EyeOff,
  KeyRound,
  Plus,
  RefreshCw,
  Save,
  ShieldCheck,
  Trash2,
  Wifi,
  XCircle,
} from 'lucide-react';
import { api } from '../api';
import type { EnvSettingsResponse } from '../types';

export function SettingsPage() {
  const [data, setData] = useState<EnvSettingsResponse | null>(null);
  const [formValues, setFormValues] = useState<Record<string, string>>({});
  const [customVars, setCustomVars] = useState<Array<{ key: string; value: string }>>([]);
  const [syncJson, setSyncJson] = useState(true);
  const [showSecrets, setShowSecrets] = useState<Record<string, boolean>>({});
  const [saving, setSaving] = useState(false);
  const [saveMsg, setSaveMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; text: string } | null>(null);

  const load = async () => {
    const res = await api.getEnvSettings();
    setData(res);
    const initial: Record<string, string> = {};
    for (const item of res.items) {
      initial[item.key] = item.secret ? '' : item.value;
    }
    setFormValues(initial);
    setCustomVars(res.custom.map((c) => ({ key: c.key, value: c.secret ? '' : c.value })));
  };

  useEffect(() => {
    load();
  }, []);

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setSaveMsg(null);
    try {
      const updated = await api.saveEnvSettings({
        updates: formValues,
        custom: customVars.filter((c) => c.key.trim() !== ''),
        sync_databricks_json: syncJson,
      });
      setData(updated);
      const nextVals: Record<string, string> = {};
      for (const item of updated.items) {
        nextVals[item.key] = item.secret ? '' : item.value;
      }
      setFormValues(nextVals);
      setSaveMsg({ ok: true, text: `Saved configuration to ${updated.env_file_path}` });
    } catch (err: unknown) {
      setSaveMsg({ ok: false, text: err instanceof Error ? err.message : 'Save failed' });
    } finally {
      setSaving(false);
    }
  };

  const handleTestConnection = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      const res = await api.testDatabricksConnection({
        server_hostname: formValues.DATABRICKS_SERVER_HOSTNAME || undefined,
        http_path: formValues.DATABRICKS_HTTP_PATH || undefined,
        catalog: formValues.DATABRICKS_CATALOG || undefined,
        auth_type: formValues.DATABRICKS_AUTH_TYPE || undefined,
        access_token: formValues.DATABRICKS_TOKEN || undefined,
        staging_volume: formValues.DATABRICKS_STAGING_VOLUME || undefined,
      });
      setTestResult({
        ok: res.ok,
        text: res.ok
          ? `Connected to ${res.workspace} (catalog: ${res.catalog}, user: ${res.user || 'OAuth/PAT'})`
          : res.error || 'Connection failed',
      });
    } catch (err: unknown) {
      setTestResult({ ok: false, text: err instanceof Error ? err.message : 'Connection test failed' });
    } finally {
      setTesting(false);
    }
  };

  const handleClearSecret = async (key: string) => {
    const updated = await api.clearEnvSecret(key);
    setData(updated);
    setSaveMsg({ ok: true, text: `Cleared secret ${key}` });
  };

  if (!data) {
    return <div className="text-sm text-zinc-400">Loading environment settings...</div>;
  }

  const groups = [
    { id: 'databricks', title: 'Databricks Workspace & Unity Catalog', desc: 'Connection parameters used by load_pbix_databricks.py and export_pbix_dashboard.py.' },
    { id: 'migration', title: 'Migration Defaults', desc: 'Default schema and upload limits.' },
    { id: 'app', title: 'Application Runtime', desc: 'Backend logging and diagnostics.' },
  ];

  return (
    <form onSubmit={handleSave} className="space-y-6 max-w-4xl">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold text-zinc-100">Environment &amp; .env Settings</h2>
          <p className="text-xs text-zinc-400 mt-0.5">
            Target file: <span className="font-mono text-zinc-300">{data.env_file_path}</span>{' '}
            ({data.env_file_exists ? 'active' : 'will be created on save'}). Secrets are masked and never returned in plaintext.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={handleTestConnection}
            disabled={testing}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-[#272d3a] bg-[#161a22] text-xs font-medium text-zinc-200 hover:bg-[#1c212b] disabled:opacity-50"
          >
            {testing ? <RefreshCw className="h-3.5 w-3.5 animate-spin" /> : <Wifi className="h-3.5 w-3.5 text-sky-400" />}
            Test Databricks Connection
          </button>
          <button
            type="submit"
            disabled={saving}
            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-md bg-orange-500 text-xs font-semibold text-zinc-950 hover:bg-orange-400 disabled:opacity-50"
          >
            <Save className="h-3.5 w-3.5" />
            {saving ? 'Saving...' : 'Save .env'}
          </button>
        </div>
      </div>

      {saveMsg && (
        <div
          className={`rounded-md border px-3.5 py-2.5 text-xs flex items-center gap-2 ${
            saveMsg.ok
              ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
              : 'border-rose-500/30 bg-rose-500/10 text-rose-300'
          }`}
        >
          {saveMsg.ok ? <CheckCircle2 className="h-4 w-4" /> : <XCircle className="h-4 w-4" />}
          {saveMsg.text}
        </div>
      )}

      {testResult && (
        <div
          className={`rounded-md border px-3.5 py-2.5 text-xs flex items-center gap-2 ${
            testResult.ok
              ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
              : 'border-rose-500/30 bg-rose-500/10 text-rose-300'
          }`}
        >
          {testResult.ok ? <ShieldCheck className="h-4 w-4" /> : <XCircle className="h-4 w-4" />}
          {testResult.text}
        </div>
      )}

      {groups.map((grp) => {
        const items = data.items.filter((i) => i.group === grp.id);
        return (
          <div key={grp.id} className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
            <div className="px-4 py-3 border-b border-[#272d3a] bg-[#161a22]">
              <h3 className="text-sm font-semibold text-zinc-100">{grp.title}</h3>
              <p className="text-xs text-zinc-400 mt-0.5">{grp.desc}</p>
            </div>
            <div className="p-4 space-y-4">
              {items.map((item) => (
                <div key={item.key} className="grid grid-cols-1 md:grid-cols-12 gap-2 items-start">
                  <div className="md:col-span-5">
                    <div className="flex items-center gap-2">
                      <label className="text-xs font-medium text-zinc-200">{item.label}</label>
                      {item.secret && <KeyRound className="h-3 w-3 text-amber-400" />}
                    </div>
                    <div className="text-[11px] font-mono text-zinc-500">{item.key}</div>
                    <div className="text-[11px] text-zinc-400 mt-0.5">{item.description}</div>
                  </div>
                  <div className="md:col-span-7 flex items-center gap-2">
                    <div className="relative flex-1">
                      <input
                        type={item.secret && !showSecrets[item.key] ? 'password' : 'text'}
                        value={formValues[item.key] ?? ''}
                        onChange={(e) =>
                          setFormValues((prev) => ({ ...prev, [item.key]: e.target.value }))
                        }
                        placeholder={
                          item.secret && item.is_set
                            ? `Configured (${item.masked_preview}) — leave blank to keep`
                            : item.placeholder
                        }
                        className="w-full rounded-md border border-[#272d3a] bg-[#0b0d10] px-3 py-2 text-xs font-mono text-zinc-100 placeholder:text-zinc-600 focus:border-orange-500/60 focus:outline-none"
                      />
                    </div>
                    {item.secret && (
                      <button
                        type="button"
                        onClick={() =>
                          setShowSecrets((prev) => ({ ...prev, [item.key]: !prev[item.key] }))
                        }
                        className="p-2 rounded-md border border-[#272d3a] bg-[#161a22] text-zinc-400 hover:text-zinc-200"
                        title="Toggle visibility"
                      >
                        {showSecrets[item.key] ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
                      </button>
                    )}
                    {item.secret && item.is_set && (
                      <button
                        type="button"
                        onClick={() => handleClearSecret(item.key)}
                        className="p-2 rounded-md border border-[#272d3a] bg-[#161a22] text-rose-400 hover:bg-rose-500/10"
                        title="Clear stored secret"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>
        );
      })}

      {/* Custom .env variables */}
      <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
        <div className="px-4 py-3 border-b border-[#272d3a] bg-[#161a22] flex items-center justify-between">
          <div>
            <h3 className="text-sm font-semibold text-zinc-100">Custom Environment Variables</h3>
            <p className="text-xs text-zinc-400 mt-0.5">Additional key-value pairs persisted in .env.</p>
          </div>
          <button
            type="button"
            onClick={() => setCustomVars((prev) => [...prev, { key: '', value: '' }])}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md border border-[#272d3a] bg-[#1c212b] text-xs text-zinc-200 hover:bg-[#272d3a]"
          >
            <Plus className="h-3.5 w-3.5" /> Add Variable
          </button>
        </div>
        <div className="p-4 space-y-2.5">
          {customVars.length === 0 ? (
            <div className="text-xs text-zinc-500">No custom variables configured.</div>
          ) : (
            customVars.map((cv, idx) => (
              <div key={idx} className="flex items-center gap-2">
                <input
                  type="text"
                  value={cv.key}
                  onChange={(e) =>
                    setCustomVars((prev) =>
                      prev.map((item, i) => (i === idx ? { ...item, key: e.target.value } : item))
                    )
                  }
                  placeholder="ENV_KEY"
                  className="w-1/3 rounded-md border border-[#272d3a] bg-[#0b0d10] px-3 py-1.5 text-xs font-mono text-zinc-100"
                />
                <input
                  type="text"
                  value={cv.value}
                  onChange={(e) =>
                    setCustomVars((prev) =>
                      prev.map((item, i) => (i === idx ? { ...item, value: e.target.value } : item))
                    )
                  }
                  placeholder="value"
                  className="flex-1 rounded-md border border-[#272d3a] bg-[#0b0d10] px-3 py-1.5 text-xs font-mono text-zinc-100"
                />
                <button
                  type="button"
                  onClick={() => setCustomVars((prev) => prev.filter((_, i) => i !== idx))}
                  className="p-1.5 rounded-md border border-[#272d3a] text-rose-400 hover:bg-rose-500/10"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            ))
          )}
        </div>
      </div>

      <label className="flex items-center gap-2 text-xs text-zinc-300 cursor-pointer">
        <input
          type="checkbox"
          checked={syncJson}
          onChange={(e) => setSyncJson(e.target.checked)}
          className="rounded border-[#272d3a] bg-[#0b0d10] text-orange-500"
        />
        Also sync non-secret Databricks settings to <span className="font-mono">databricks_config.json</span>
      </label>
    </form>
  );
}
