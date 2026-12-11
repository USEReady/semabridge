import React, { useState } from "react";
import { Cpu, Plus, Trash2, Sparkles } from "lucide-react";
import { api } from "../../lib/api";

const PROVIDER_KINDS = [
  {
    id: "snowflake_cortex",
    label: "Snowflake Cortex LLM (Host-Native)",
    models: ["claude-3-5-sonnet", "llama3.1-70b", "mistral-large2", "snowflake-arctic"],
  },
  {
    id: "databricks_fmapi",
    label: "Databricks Foundation Model API (Host-Native)",
    models: [
      "databricks-claude-3-7-sonnet",
      "databricks-meta-llama-3-3-70b-instruct",
      "databricks-dbrx-instruct",
    ],
  },
  {
    id: "azure_openai",
    label: "Azure OpenAI Service",
    models: ["gpt-4o", "gpt-4.1", "o3-mini", "gpt-4o-mini"],
  },
  {
    id: "openai",
    label: "OpenAI API",
    models: ["gpt-4o", "gpt-4.1", "o3-mini", "gpt-4o-mini"],
  },
  {
    id: "anthropic",
    label: "Anthropic Claude",
    models: ["claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"],
  },
  {
    id: "ollama",
    label: "Local Ollama (Air-Gapped)",
    models: ["llama3.3", "qwen2.5-coder:32b", "deepseek-r1:14b"],
  },
];

export function AiProvidersTab({ runtime, providers = [], onRefresh }) {
  const [providerKind, setProviderKind] = useState("anthropic");
  const [displayName, setDisplayName] = useState("");
  const [modelName, setModelName] = useState("claude-sonnet-5-5");
  const [customModel, setCustomModel] = useState(false);
  const [endpointUrl, setEndpointUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [isDefault, setIsDefault] = useState(true);
  const [msg, setMsg] = useState("");
  const isAdmin = Boolean(runtime?.actor?.is_tenant_admin);

  const activeProvider = PROVIDER_KINDS.find((k) => k.id === providerKind) || PROVIDER_KINDS[0];

  const handleProviderChange = (nextKind) => {
    setProviderKind(nextKind);
    const nextSpec = PROVIDER_KINDS.find((k) => k.id === nextKind);
    if (nextSpec?.models?.length) {
      setModelName(nextSpec.models[0]);
      setCustomModel(false);
    }
  };

  const handleSave = async (e) => {
    e.preventDefault();
    try {
      await api.saveAiProvider({
        provider_kind: providerKind,
        display_name: displayName.trim() || `${providerKind} (${modelName})`,
        model_name: modelName.trim(),
        endpoint_url: endpointUrl.trim(),
        api_key: apiKey,
        is_default: isDefault,
      });
      setDisplayName("");
      setApiKey("");
      setMsg("AI Provider saved with Fernet-encrypted API key.");
      await onRefresh();
    } catch (err) {
      setMsg(err.message);
    }
  };

  const handleDelete = async (providerId) => {
    try {
      await api.deleteAiProvider(providerId);
      await onRefresh();
    } catch (err) {
      setMsg(err.message);
    }
  };

  return (
    <div className="space-y-6">
      <div className="p-4 rounded-lg border border-cyan-500/30 bg-cyan-950/20 flex items-center justify-between text-xs">
        <div className="flex items-center gap-2.5">
          <Cpu className="w-4 h-4 text-cyan-400" />
          <div>
            <div className="font-semibold text-slate-100">
              Active Host-Native AI Binding:{" "}
              <span className="font-mono text-cyan-300">{runtime?.llm_provider || "local"}</span>
            </div>
            <div className="text-slate-400">
              Neuro-symbolic AI Lifter repairs complex tier-4 formulas into typed SIR AST nodes and verifies them symbolically in DuckDB before acceptance.
            </div>
          </div>
        </div>
      </div>

      {msg && (
        <div role="status" className="p-2.5 rounded bg-emerald-950/50 border border-emerald-600/40 text-xs text-emerald-200">
          {msg}
        </div>
      )}

      <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-3">
        <h2 className="text-sm font-semibold text-slate-100">
          Configured AI / LLM Providers ({providers.length})
        </h2>
        {providers.length === 0 ? (
          <p className="text-xs text-slate-400">
            No custom external LLM providers registered. Host-native Cortex / Genie / local symbolic compiler is active.
          </p>
        ) : (
          <div className="divide-y divide-slate-800 border border-slate-800 rounded text-xs">
            {providers.map((p) => (
              <div key={p.provider_id} className="p-3 flex items-center justify-between gap-3">
                <div>
                  <div className="font-semibold text-slate-100 flex items-center gap-2">
                    {p.display_name}
                    {p.is_default && (
                      <span className="px-2 py-0.5 rounded bg-cyan-500/20 text-cyan-300 text-[10px] font-mono">
                        DEFAULT
                      </span>
                    )}
                  </div>
                  <div className="text-[11px] font-mono text-slate-400">
                    {p.provider_kind} · model={p.model_name} · key={p.masked_api_key || "host-managed"}
                  </div>
                </div>
                {isAdmin && (
                  <button
                    type="button"
                    aria-label={`Delete ${p.display_name}`}
                    onClick={() => handleDelete(p.provider_id)}
                    className="p-1.5 rounded bg-rose-950/50 text-rose-300 hover:bg-rose-900/60"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {!isAdmin ? (
        <div className="p-3 rounded border border-slate-800 text-xs text-amber-300">
          Only tenant administrators can add or remove AI providers.
        </div>
      ) : (
      <form
        onSubmit={handleSave}
        className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4 text-xs"
      >
        <h3 className="text-xs font-semibold uppercase tracking-wider text-cyan-300 flex items-center gap-1.5">
          <Sparkles className="w-3.5 h-3.5" />
          Add Neuro-Symbolic Lifter / Ask AI Provider
        </h3>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <div>
            <label htmlFor="aiprov-provider-kind" className="block text-slate-300 mb-1">Provider Kind</label>
            <select id="aiprov-provider-kind"
              value={providerKind}
              onChange={(e) => handleProviderChange(e.target.value)}
              className="w-full rounded bg-slate-950 border border-slate-700 px-3 py-1.5 text-slate-100"
            >
              {PROVIDER_KINDS.map((k) => (
                <option key={k.id} value={k.id}>
                  {k.label}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label htmlFor="aiprov-display-name" className="block text-slate-300 mb-1">Display Name</label>
            <input id="aiprov-display-name"
              type="text"
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              placeholder="e.g. Enterprise Azure GPT-4o"
              className="w-full rounded bg-slate-950 border border-slate-700 px-3 py-1.5 text-slate-100"
            />
          </div>
          <div>
            <label htmlFor="aiprov-model" className="block text-slate-300 mb-1">Model</label>
            {!customModel ? (
              <select id="aiprov-model"
                value={modelName}
                onChange={(e) => {
                  if (e.target.value === "__custom__") {
                    setCustomModel(true);
                    setModelName("");
                  } else {
                    setModelName(e.target.value);
                  }
                }}
                className="w-full rounded bg-slate-950 border border-slate-700 px-3 py-1.5 font-mono text-slate-100"
              >
                {activeProvider.models.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
                <option value="__custom__">+ Enter custom deployment / model name...</option>
              </select>
            ) : (
              <div className="flex gap-2">
                <input id="aiprov-model"
                  type="text"
                  value={modelName}
                  onChange={(e) => setModelName(e.target.value)}
                  placeholder="Enter custom model or deployment ID..."
                  className="flex-1 rounded bg-slate-950 border border-cyan-500/60 px-3 py-1.5 font-mono text-slate-100"
                />
                <button
                  type="button"
                  onClick={() => {
                    setCustomModel(false);
                    setModelName(activeProvider.models[0]);
                  }}
                  className="px-2.5 py-1.5 rounded bg-slate-800 text-cyan-300"
                >
                  Presets
                </button>
              </div>
            )}
          </div>
          <div>
            <label htmlFor="aiprov-endpoint-url-optional" className="block text-slate-300 mb-1">Endpoint URL (optional)</label>
            <input id="aiprov-endpoint-url-optional"
              type="text"
              value={endpointUrl}
              onChange={(e) => setEndpointUrl(e.target.value)}
              placeholder="https://your-resource.openai.azure.com"
              className="w-full rounded bg-slate-950 border border-slate-700 px-3 py-1.5 font-mono text-slate-100"
            />
          </div>
          <div className="md:col-span-2">
            <label htmlFor="aiprov-api-key-token-fernet-encrypted" className="block text-amber-300/90 mb-1">API Key / Token (Fernet Encrypted)</label>
            <input id="aiprov-api-key-token-fernet-encrypted"
              type="password"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder="Leave blank if using host-managed identity"
              className="w-full rounded bg-slate-950 border border-slate-700 px-3 py-1.5 font-mono text-slate-100"
            />
          </div>
        </div>
        <div className="flex items-center justify-between pt-2">
          <label className="inline-flex items-center gap-2 text-slate-300">
            <input
              type="checkbox"
              checked={isDefault}
              onChange={(e) => setIsDefault(e.target.checked)}
            />
            Set as default workspace AI provider
          </label>
          <button
            type="submit"
            className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-semibold"
          >
            <Plus className="w-3.5 h-3.5" />
            Save AI Provider
          </button>
        </div>
      </form>
      )}
    </div>
  );
}
