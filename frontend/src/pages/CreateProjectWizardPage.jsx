import React, { useMemo, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { Check } from "lucide-react";
import { api } from "../lib/api";
import { isCancelled } from "../lib/requestOptions";
import { useAbortableLoad } from "../hooks/useAbortableLoad";
import { useDuplicateSyncCheck } from "../hooks/useDuplicateSyncCheck";
import {
  runBatchPreflight,
  runBatchMappings,
  runBatchDryRuns,
  runBatchDeploys,
  multiModelScope,
} from "../lib/wizardBatch";
import { resumeProjectWizard, saveWizardBookmark } from "../lib/wizardResume";
import { WizardStep1Endpoints } from "../components/WizardStep1Endpoints";
import { WizardStep2Config } from "../components/WizardStep2Config";
import { WizardStep3PreflightReview } from "../components/WizardStep3PreflightReview";
import { WizardStep4FieldMappings } from "../components/WizardStep4FieldMappings";
import { DryRunSummaryCard } from "../components/DryRunSummaryCard";
import { WizardBatchSwitcher } from "../components/WizardBatchSwitcher";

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
  // "" means "not chosen yet": the first matching account is used as the default.
  const [chosenSourceAccountId, setSourceAccountId] = useState("");
  const [chosenTargetAccountId, setTargetAccountId] = useState("");
  const [sourceCfg, setSourceCfg] = useState({});
  const [targetCfg, setTargetCfg] = useState({});

  const [createdProject, setCreatedProject] = useState(null);
  const [preflightReview, setPreflightReview] = useState(null);
  const [mappingData, setMappingData] = useState(null);
  const [dryRunResult, setDryRunResult] = useState(null);
  const [multiMode, setMultiMode] = useState(false);
  const [modelSelection, setModelSelection] = useState({ scope: "", models: [] });
  const [batchItems, setBatchItems] = useState([]);
  const [activeBatchIdx, setActiveBatchIdx] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [resumedNote, setResumedNote] = useState("");

  const reloadAccounts = async () => {
    const accs = await api.listAccounts().catch(() => []);
    setAccounts(accs);
  };

  useAbortableLoad(async (signal) => {
    const options = { signal };
    const orEmpty = (err) => {
      if (isCancelled(err)) throw err;
      return [];
    };
    try {
      const [epRes, accs, folders] = await Promise.all([
        api.getEndpoints(options),
        api.listAccounts(options).catch(orEmpty),
        api.listLocalFolders(options).catch(orEmpty),
      ]);
      setEndpoints(epRes.endpoints || []);
      const folderFiles = folders.flatMap((f) => f.discovered_files || []);
      setSampleFiles(Array.from(new Set([...(epRes.sample_files || []), ...folderFiles])));
      setAccounts(accs);
      if (runtime?.auto_bound_endpoint) {
        setTargetId(runtime.auto_bound_endpoint);
      }
    } catch (err) {
      if (!isCancelled(err)) setError(`Could not load endpoints: ${err?.message || err}`);
    }
  }, runtime?.auto_bound_endpoint || "");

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

  // A model selection only applies to the source it was made in (derived, no reset effect).
  const selectionScope = multiModelScope(sourceId, sourceCfg);
  const selectedModels =
    selectionScope && modelSelection.scope === selectionScope ? modelSelection.models : [];
  const setSelectedModels = (models) => setModelSelection({ scope: selectionScope, models });

  const sourceAccountId = chosenSourceAccountId || sourceAccounts[0]?.account_id || "";
  const targetAccountId = chosenTargetAccountId || targetAccounts[0]?.account_id || "";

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

  useAbortableLoad(async (signal) => {
    if (!routeProjectId) return;
    setBusy(true);
    try {
      const res = await resumeProjectWizard(routeProjectId, signal);
      const { proj } = res;
      setCreatedProject(proj);
      setName(proj.name || "");
      setSourceId(proj.source_plugin);
      setTargetId(proj.target_plugin);
      setDirection(["snowflake", "databricks"].includes(proj.source_plugin) ? "data_to_bi" : "bi_to_data");
      setSourceAccountId(proj.source_account_id || "");
      setTargetAccountId(proj.target_account_id || "");
      setSourceCfg(proj.source_config || {});
      setTargetCfg(proj.target_config || {});
      setPreflightReview(res.preflightReview);
      setMappingData(res.mappingData);
      setDryRunResult(res.dryRunResult);
      setResumedNote(res.resumedNote);
      setStep(res.step);
      setMaxUnlocked(res.maxUnlocked);
    } catch (e) {
      if (!isCancelled(e)) setError(e.message);
    } finally {
      setBusy(false);
    }
  }, routeProjectId);

  const dupResult = useDuplicateSyncCheck(
    modelKey,
    targetId,
    createdProject?.project_id || routeProjectId || ""
  );

  const advanceTo = (nextStep, pidOverride = "") => {
    setStep(nextStep);
    setMaxUnlocked((prev) => Math.max(prev, nextStep));
    saveWizardBookmark(pidOverride || createdProject?.project_id || routeProjectId, nextStep);
  };

  const navigateToStep = async (targetStep) => {
    const pid = createdProject?.project_id || routeProjectId;
    if ((targetStep === 3 && !preflightReview) || (targetStep === 4 && !mappingData)) {
      if (pid) {
        setBusy(true);
        try {
          if (targetStep === 3) setPreflightReview(await api.runPreflightReview(pid));
          else setMappingData(await api.inspectFieldMappings(pid));
        } catch (e) { setError(e.message); return; } finally { setBusy(false); }
      }
    }
    setStep(targetStep);
  };

  const selectBatchModel = (idx) => {
    const it = batchItems[idx];
    if (!it) return;
    setActiveBatchIdx(idx);
    setCreatedProject(it.project);
    setPreflightReview(it.preflightReview || null);
    setMappingData(it.mappingData || null);
    setDryRunResult(it.dryRunResult || null);
  };

  const handleInspectOntologyAndTarget = async () => {
    setBusy(true);
    setError("");
    try {
      const built = await runBatchPreflight({
        name, sourceId, targetId, sourceAccountId, targetAccountId,
        sourceCfg, targetCfg, activeTargetSchema, modelKey,
        multiMode, selectedModels, createdProject,
      });
      setBatchItems(built);
      setActiveBatchIdx(0);
      setCreatedProject(built[0].project);
      setPreflightReview(built[0].preflightReview);
      await onCreated(built[0].project.project_id);
      advanceTo(3, built[0].project.project_id);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const handleSaveOntologyAndCheckColumns = async (overrides) => {
    const activeList = batchItems.length > 0 ? batchItems : createdProject ? [{ project: createdProject, preflightReview }] : [];
    if (!activeList.length) return;
    setBusy(true);
    setError("");
    try {
      const next = await runBatchMappings(activeList, activeBatchIdx, overrides);
      setBatchItems(next);
      setMappingData(next[activeBatchIdx]?.mappingData || next[0].mappingData);
      advanceTo(4);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const handleSaveFieldMappingsAndDryRun = async (fieldEdits) => {
    const activeList = batchItems.length > 0 ? batchItems : createdProject ? [{ project: createdProject, preflightReview, mappingData }] : [];
    if (!activeList.length) return;
    setBusy(true);
    setError("");
    try {
      const next = await runBatchDryRuns(activeList, activeBatchIdx, fieldEdits);
      setBatchItems(next);
      setDryRunResult(next[activeBatchIdx]?.dryRunResult || next[0].dryRunResult);
      advanceTo(5);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const handleDeploySync = async () => {
    const activeList = batchItems.length > 0 ? batchItems : createdProject ? [{ project: createdProject }] : [];
    if (!activeList.length) return;
    setBusy(true);
    setError("");
    try {
      await runBatchDeploys(activeList);
      await onCreated(activeList[0].project.project_id);
      navigate("/projects");
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="max-w-7xl mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-100">Create Semantic Sync Project</h1>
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
                  disabled={!unlocked || busy}
                  onClick={() => unlocked && navigateToStep(s.num)}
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

      {resumedNote && (
        <div className="px-3 py-2 rounded-md border border-cyan-500/30 bg-cyan-950/20 text-xs text-cyan-200 flex items-center justify-between gap-2">
          <span>{resumedNote}</span>
          <button type="button" onClick={() => setResumedNote("")} className="text-[11px] underline opacity-80">Dismiss</button>
        </div>
      )}
      {error && (
        <div role="alert" className="p-3 rounded-md bg-rose-950/60 border border-rose-700/60 text-xs text-rose-200">
          {error}
        </div>
      )}

      {step === 1 && (
        <WizardStep1Endpoints
          name={name} onChangeName={setName} direction={direction} onChangeDirection={handleDirectionChange}
          sourceId={sourceId} targetId={targetId} sourceOptions={sourceOptions} targetOptions={targetOptions}
          onChangeSourceId={(val) => { setSourceId(val); setSourceAccountId(""); setSourceCfg({}); }}
          onChangeTargetId={(val) => { setTargetId(val); setTargetAccountId(""); setTargetCfg({}); }}
          onNext={() => advanceTo(2)}
        />
      )}

      {step === 2 && (
        <WizardStep2Config
          dupResult={dupResult} activeSourceSchema={activeSourceSchema} activeTargetSchema={activeTargetSchema}
          sourceAccounts={sourceAccounts} targetAccounts={targetAccounts}
          sourceAccountId={sourceAccountId} onSelectSourceAccount={setSourceAccountId}
          targetAccountId={targetAccountId} onSelectTargetAccount={setTargetAccountId}
          onAccountsChanged={reloadAccounts} sourceCfg={sourceCfg} onChangeSourceCfg={setSourceCfg}
          targetCfg={targetCfg} onChangeTargetCfg={setTargetCfg} sampleFiles={sampleFiles}
          isEditing={Boolean(createdProject || routeProjectId)} multiMode={multiMode} onToggleMultiMode={setMultiMode}
          selectedModels={selectedModels} onChangeSelectedModels={setSelectedModels}
          busy={busy} onBack={() => setStep(1)} onSubmitDryRun={handleInspectOntologyAndTarget}
        />
      )}

      {step >= 3 && <WizardBatchSwitcher items={batchItems} activeIdx={activeBatchIdx} onSelect={selectBatchModel} />}

      {step === 3 && preflightReview && (
        <WizardStep3PreflightReview review={preflightReview} busy={busy} onBack={() => setStep(2)} onRunDryRunWithOverrides={handleSaveOntologyAndCheckColumns} />
      )}

      {step === 4 && mappingData && (
        <WizardStep4FieldMappings mappingData={mappingData} busy={busy} onBack={() => navigateToStep(3)} onSaveAndRunDryRun={handleSaveFieldMappingsAndDryRun} />
      )}

      {step === 5 && dryRunResult && (
        <DryRunSummaryCard projectId={createdProject?.project_id} dryRunResult={dryRunResult} onDryRunUpdated={setDryRunResult} onBack={() => navigateToStep(4)} onProceed={() => advanceTo(6)} />
      )}

      {step === 6 && createdProject && (
        <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-6 space-y-4">
          <h2 className="text-sm font-semibold text-slate-100">Ready for Staged Warehouse Deployment</h2>
          <p className="text-xs text-slate-400">
            SemaBridge will acquire an exclusive project lease, stage objects in the restricted staging schema, verify definitions, promote to production, apply ownership tags, and record a versioned SIR snapshot.
            {targetCfg.create_genie_space ? " Post-promotion, SemaBridge will also create/sync the AI/BI Genie Space and auto-link its Space ID for Ask AI." : ""}
          </p>
          <div className="flex justify-between pt-2">
            <button type="button" onClick={() => setStep(5)} className="px-3.5 py-2 rounded-md bg-slate-800 text-slate-200 text-xs">
              Back to Dry-Run
            </button>
            <button type="button" disabled={busy} onClick={handleDeploySync} className="px-5 py-2 rounded-md bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-xs font-semibold">
              {busy ? "Deploying..." : batchItems.length > 1 ? `Execute Staged Sync (${batchItems.length} Models) Now` : "Execute Staged Sync Now"}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
