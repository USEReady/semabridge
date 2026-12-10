import React, { useState } from "react";
import { Plug, Cpu, Sliders, Database, Shield } from "lucide-react";
import { api } from "../lib/api";
import { useAbortableLoad } from "../hooks/useAbortableLoad";
import { ConnectionsTab } from "../components/settings/ConnectionsTab";
import { AiProvidersTab } from "../components/settings/AiProvidersTab";
import { PreferencesAndStorageTab } from "../components/settings/PreferencesAndStorageTab";

const TABS = [
  { id: "connections", label: "Connections & Accounts", icon: Plug },
  { id: "ai", label: "AI Providers", icon: Cpu },
  { id: "preferences", label: "Preferences", icon: Sliders },
  { id: "storage", label: "Storage & History", icon: Database },
  { id: "advanced", label: "Advanced & SPI", icon: Shield },
];

export function SettingsPage({ runtime }) {
  const [tab, setTab] = useState("connections");
  const [accounts, setAccounts] = useState([]);
  const [folders, setFolders] = useState([]);
  const [providers, setProviders] = useState([]);
  const [preferences, setPreferences] = useState(null);
  const [storage, setStorage] = useState(null);
  const [endpoints, setEndpoints] = useState([]);
  const [loadError, setLoadError] = useState("");

  const refreshAll = useAbortableLoad(async (signal) => {
    const options = { signal };
    const results = await Promise.allSettled([
      api.listAccounts(options),
      api.listLocalFolders(options),
      api.listAiProviders(options),
      api.getPreferences(options),
      api.getStorageSummary(options),
      api.getEndpoints(options),
    ]);
    if (signal?.aborted) return;
    const [accs, flds, provs, prefs, stor, eps] = results;
    if (accs.status === "fulfilled") setAccounts(accs.value || []);
    if (flds.status === "fulfilled") setFolders(flds.value || []);
    if (provs.status === "fulfilled") setProviders(provs.value || []);
    if (prefs.status === "fulfilled") setPreferences(prefs.value);
    if (stor.status === "fulfilled") setStorage(stor.value);
    if (eps.status === "fulfilled") setEndpoints(eps.value?.endpoints || []);
    const failed = results.filter((r) => r.status === "rejected" && r.reason?.name !== "AbortError");
    setLoadError(failed.length ? failed.map((f) => f.reason?.message || "Settings section failed to load").join("; ") : "");
  }, "settings");

  return (
    <div className="max-w-7xl mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-100">
            Workspace Settings &amp; Encrypted Account Vault
          </h1>
          <p className="text-xs text-slate-400">
            Configure Snowflake, Databricks, Fabric, and Tableau accounts, watch folders, AI providers, and compiler preferences.
          </p>
        </div>

        <div className="flex flex-wrap gap-1.5 bg-slate-900 p-1 rounded-lg border border-slate-800 text-xs">
          {TABS.map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              type="button"
              onClick={() => setTab(id)}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md font-medium transition-colors ${
                tab === id
                  ? "bg-cyan-500/20 text-cyan-300"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              <Icon className="w-3.5 h-3.5" />
              {label}
            </button>
          ))}
        </div>
      </div>

      {loadError && (
        <div role="alert" className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-200">
          Some settings sections failed to load: {loadError}
        </div>
      )}

      {tab === "connections" && (
        <ConnectionsTab
          accounts={accounts}
          folders={folders}
          isAdmin={Boolean(runtime?.actor?.is_tenant_admin)}
          onRefresh={refreshAll}
        />
      )}
      {tab === "ai" && (
        <AiProvidersTab runtime={runtime} providers={providers} onRefresh={refreshAll} />
      )}
      {(tab === "preferences" || tab === "storage" || tab === "advanced") && preferences && (
        <PreferencesAndStorageTab
          mode={tab}
          runtime={runtime}
          preferences={preferences}
          storage={storage}
          endpoints={endpoints}
          onRefresh={refreshAll}
        />
      )}
    </div>
  );
}

