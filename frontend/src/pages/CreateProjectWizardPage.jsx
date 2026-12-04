import React, { useEffect, useMemo, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { Check } from "lucide-react";
import { api } from "../lib/api";
import { WizardStep1Endpoints } from "../components/WizardStep1Endpoints";
import { WizardStep2Config } from "../components/WizardStep2Config";
import { WizardStep3PreflightReview } from "../components/WizardStep3PreflightReview";
import { WizardStep4FieldMappings } from "../components/WizardStep4FieldMappings";
import { DryRunSummaryCard } from "../components/DryRunSummaryCard";

const STEPS = [
  { num: 1, title: "Endpoints" },
  { num: 2, title: "Configure" },
  { num: 3, title: "Ontology Review" },
  { num: 4, title: "Column & Target Match" },
  { num: 5, title: "SIR Dry Run" },
  { num: 6, title: "Staged Deploy" },
];

export function CreateProjectWizardPage({ runtime, onCreated }) {
  const navigate = useNavigate();
  const { projectId: routeProjectId } = useParams();
  const [step, setStep] = useState(1);
  const [maxUnlocked, setMaxUnlocked] = useState(1);
  const [endpoints, setEndpoints] = useState([]);
  const [sampleFiles, setSampleFiles] = useState([]);
  const [accounts, setAccounts] = useState([]);

  const [direction, setDirection] = useState("bi_to_data");
  const [name, setName] = useState("");
  const [sourceId, setSourceId] = useState("powerbi");
  const [targetId, setTargetId] = useState("snowflake");
  const [sourceAccountId, setSourceAccountId] = useState("");
  const [targetAccountId, setTargetAccountId] = useState("");
  const [sourceCfg, setSourceCfg] = useState({});
  const [targetCfg, setTargetCfg] = useState({});

  const [dupResult, setDupResult] = useState(null);
  const [createdProject, setCreatedProject] = useState(null);
  const [preflightReview, setPreflightReview] = useState(null);
  const [mappingData, setMappingData] = useState(null);
  const [dryRunResult, setDryRunResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const reloadAccounts = async () => {
    const accs = await api.listAccounts().catch(() => []);
    setAccounts(accs);
  };

  useEffect(() => {
    Promise.all([
      api.getEndpoints(),
      api.listAccounts().catch(() => []),
      api.listLocalFolders().catch(() => []),
    ]).then(([epRes, accs, folders]) => {
      setEndpoints(epRes.endpoints || []);
      const folderFiles = folders.flatMap((f) => f.discovered_files || []);
      setSampleFiles(Array.from(new Set([...(epRes.sample_files || []), ...folderFiles])));
      setAccounts(accs);
      if (runtime?.auto_bound_endpoint) {
        setTargetId(runtime.auto_bound_endpoint);
      }
    });
  }, [runtime]);

  const biPlugins = useMemo(() => endpoints.filter((e) => e.role === "bi"), [endpoints]);
  const dataPlugins = useMemo(() => endpoints.filter((e) => e.role === "data"), [endpoints]);
  const sourceOptions = direction === "bi_to_data" ? biPlugins : dataPlugins;
  const targetOptions = direction === "bi_to_data" ? dataPlugins : biPlugins;

  const activeSourceSchema = endpoints.find((e) => e.plugin_id === sourceId);
  const activeTargetSchema = endpoints.find((e) => e.plugin_id === targetId);
  const sourceAccounts = accounts.filter(
    (a) => a.plugin_id === sourceId || (sourceId === "powerbi" && a.plugin_id === "fabric")
  );
  const targetAccounts = accounts.filter(
    (a) => a.plugin_id === targetId || (targetId === "powerbi" && a.plugin_id === "fabric")
  );

  useEffect(() => {
    if (!sourceAccountId && sourceAccounts.length > 0) {
      setSourceAccountId(sourceAccounts[0].account_id);
    }
  }, [sourceId, sourceAccounts.length]);

  useEffect(() => {
    if (!targetAccountId && targetAccounts.length > 0) {
      setTargetAccountId(targetAccounts[0].account_id);
    }
  }, [targetId, targetAccounts.length]);

  const handleDirectionChange = (nextDir) => {
    setDirection(nextDir);
    setSourceAccountId("");
    setTargetAccountId("");
    if (nextDir === "bi_to_data") {
      setSourceId("powerbi");
      setTargetId(runtime?.auto_bound_endpoint || "snowflake");
    } else {
      setSourceId(runtime?.auto_bound_endpoint || "snowflake");
      setTargetId("powerbi");
    }
  };

  const modelKey =
    sourceCfg.pbix_path ||
    sourceCfg.dataset_id ||
    sourceCfg.workbook_path ||
    sourceCfg.view_name ||
    "";

  useEffect(() => {
    if (!routeProjectId) return;
    api
      .getProject(routeProjectId)
      .then((proj) => {
        setCreatedProject(proj);
        setName(proj.name || "");
        setSourceId(proj.source_plugin);
        setTargetId(proj.target_plugin);
        setDirection(["snowflake", "databricks"].includes(proj.source_plugin) ? "data_to_bi" : "bi_to_data");
        setSourceAccountId(proj.source_account_id || "");
        setTargetAccountId(proj.target_account_id || "");
        setSourceCfg(proj.source_config || {});
        setTargetCfg(proj.target_config || {});
        setDupResult(null);
        setStep(2);
        setMaxUnlocked(2);
      })
      .catch((e) => setError(e.message));
  }, [routeProjectId]);

  useEffect(() => {
    if (!modelKey || !targetId) {
      setDupResult(null);
      return;
    }
    const excludeId = createdProject?.project_id || routeProjectId || "";
    api
      .checkDuplicateSync({
        source_model_key: modelKey,
        target_plugin: targetId,
        exclude_project_id: excludeId,
      })
      .then(setDupResult)
      .catch(() => setDupResult(null));
  }, [modelKey, targetId, createdProject?.project_id, routeProjectId]);

  const advanceTo = (nextStep) => {
    setStep(nextStep);
    setMaxUnlocked((prev) => Math.max(prev, nextStep));
  };

  const handleInspectOntologyAndTarget = async () => {
    setBusy(true);
    setError("");
    try {
      const cleanSourceCfg = { ...sourceCfg };
      const cleanTargetCfg = { ...targetCfg };
      (activeTargetSchema?.target_fields || []).forEach((f) => {
        if (cleanTargetCfg[f.name] === undefined && f.default !== null && f.default !== undefined) {
          cleanTargetCfg[f.name] = f.default;
        }
      });

      const payload = {
        name: name.trim() || `${sourceId.toUpperCase()} to ${targetId.toUpperCase()}`,
        source_plugin: sourceId,
        target_plugin: targetId,
        source_account_id: sourceAccountId,
        target_account_id: targetAccountId,
        source_model_key: modelKey,
        source_config: cleanSourceCfg,
        target_config: cleanTargetCfg,
      };
      const proj = createdProject
        ? await api.updateProject(createdProject.project_id, payload)
        : await api.createProject(payload);
      setCreatedProject(proj);
      const rev = await api.runPreflightReview(proj.project_id);
      setPreflightReview(rev);
      await onCreated(proj.project_id);
      advanceTo(3);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const handleSaveOntologyAndCheckColumns = async (overrides) => {
    if (!createdProject) return;
    setBusy(true);
    setError("");
    try {
      await api.savePreflightOverrides(createdProject.project_id, overrides);
      const maps = await api.inspectFieldMappings(createdProject.project_id);
      setMappingData(maps);
      advanceTo(4);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const handleSaveFieldMappingsAndDryRun = async (fieldEdits) => {
    if (!createdProject) return;
    setBusy(true);
    setError("");
    try {
      await api.saveFieldOverrides(createdProject.project_id, fieldEdits);
      const dry = await api.triggerRun({ project_id: createdProject.project_id, run_kind: "dry_run" });
      setDryRunResult(dry);
      advanceTo(5);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const handleDeploySync = async () => {
    if (!createdProject) return;
    setBusy(true);
    setError("");
    try {
      await api.triggerRun({ project_id: createdProject.project_id, run_kind: "sync" });
      await onCreated(createdProject.project_id);
      navigate("/projects");
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="max-w-5xl space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-4">
        <div>
          <h1 className="text-lg font-semibold text-slate-100">Create Semantic Sync Project</h1>
          <p className="text-xs text-slate-400">
            Ontology review · Column &amp; target match · Collision check · 50ms DuckDB verification
          </p>
        </div>

        <div className="flex items-center gap-1.5">
          {STEPS.map((s, idx) => {
            const unlocked = s.num <= maxUnlocked;
            const active = step === s.num;
            return (
              <React.Fragment key={s.num}>
                <button
                  type="button"
                  disabled={!unlocked}
                  onClick={() => unlocked && setStep(s.num)}
                  title={`${s.num}. ${s.title}`}
                  className={`w-8 h-8 rounded-full text-xs font-semibold flex items-center justify-center transition-all ${
                    active
                      ? "bg-cyan-500 text-slate-950 ring-4 ring-cyan-500/20"
                      : s.num < step
                      ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/50 cursor-pointer"
                      : unlocked
                      ? "bg-slate-800 text-slate-200 border border-slate-700 cursor-pointer"
                      : "bg-slate-900 text-slate-600 border border-slate-800 cursor-not-allowed"
                  }`}
                >
                  {s.num < step ? <Check className="w-3.5 h-3.5" /> : s.num}
                </button>
                {idx < STEPS.length - 1 && (
                  <div className={`w-4 h-0.5 ${s.num < maxUnlocked ? "bg-emerald-500/50" : "bg-slate-800"}`} />
                )}
              </React.Fragment>
            );
          })}
        </div>
      </div>

      {error && (
        <div className="p-3 rounded-md bg-rose-950/60 border border-rose-700/60 text-xs text-rose-200">
          {error}
        </div>
      )}

      {step === 1 && (
        <WizardStep1Endpoints
          name={name}
          onChangeName={setName}
          direction={direction}
          onChangeDirection={handleDirectionChange}
          sourceId={sourceId}
          onChangeSourceId={(val) => {
            setSourceId(val);
            setSourceAccountId("");
            setSourceCfg({});
          }}
          targetId={targetId}
          onChangeTargetId={(val) => {
            setTargetId(val);
            setTargetAccountId("");
            setTargetCfg({});
          }}
          sourceOptions={sourceOptions}
          targetOptions={targetOptions}
          onNext={() => advanceTo(2)}
        />
      )}

      {step === 2 && (
        <WizardStep2Config
          dupResult={dupResult}
          activeSourceSchema={activeSourceSchema}
          activeTargetSchema={activeTargetSchema}
          sourceAccounts={sourceAccounts}
          targetAccounts={targetAccounts}
          sourceAccountId={sourceAccountId}
          onSelectSourceAccount={setSourceAccountId}
          targetAccountId={targetAccountId}
          onSelectTargetAccount={setTargetAccountId}
          onAccountsChanged={reloadAccounts}
          sourceCfg={sourceCfg}
          onChangeSourceCfg={setSourceCfg}
          targetCfg={targetCfg}
          onChangeTargetCfg={setTargetCfg}
          sampleFiles={sampleFiles}
          busy={busy}
          onBack={() => setStep(1)}
          onSubmitDryRun={handleInspectOntologyAndTarget}
        />
      )}

      {step === 3 && preflightReview && (
        <WizardStep3PreflightReview
          review={preflightReview}
          busy={busy}
          onBack={() => setStep(2)}
          onRunDryRunWithOverrides={handleSaveOntologyAndCheckColumns}
        />
      )}

      {step === 4 && mappingData && (
        <WizardStep4FieldMappings
          mappingData={mappingData}
          busy={busy}
          onBack={() => setStep(3)}
          onSaveAndRunDryRun={handleSaveFieldMappingsAndDryRun}
        />
      )}

      {step === 5 && dryRunResult && (
        <DryRunSummaryCard
          projectId={createdProject?.project_id}
          dryRunResult={dryRunResult}
          onDryRunUpdated={setDryRunResult}
          onBack={() => setStep(4)}
          onProceed={() => advanceTo(6)}
        />
      )}

      {step === 6 && createdProject && (
        <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-6 space-y-4">
          <h2 className="text-sm font-semibold text-slate-100">Ready for Staged Warehouse Deployment</h2>
          <p className="text-xs text-slate-400">
            SemaBridge will acquire an exclusive project lease, stage objects in the restricted staging schema, verify definitions, promote to production, apply ownership tags, and record a versioned SIR snapshot.
          </p>
          <div className="flex justify-between pt-2">
            <button type="button" onClick={() => setStep(5)} className="px-3.5 py-2 rounded-md bg-slate-800 text-slate-200 text-xs">
              Back to Dry-Run
            </button>
            <button type="button" disabled={busy} onClick={handleDeploySync} className="px-5 py-2 rounded-md bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-xs font-semibold">
              {busy ? "Deploying..." : "Execute Staged Sync Now"}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
