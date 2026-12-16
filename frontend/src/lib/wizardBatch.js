import { api } from "./api";

// Saved by other screens, not the wizard form; never sent back on an edit (the server keeps them).
const OWNED_ELSEWHERE = [
  "project_group", "ontology_overrides", "field_overrides", "ai_resolved_metrics",
  "materialized_power_query_tables", "sync_schedule",
];

export async function runBatchPreflight({
  name,
  sourceId,
  targetId,
  sourceAccountId,
  targetAccountId,
  sourceCfg,
  targetCfg,
  activeTargetSchema,
  modelKey,
  multiMode,
  selectedModels,
  createdProject,
  batchItems = [],
}) {
  const cleanTargetCfg = { ...targetCfg };
  (activeTargetSchema?.target_fields || []).forEach((f) => {
    if (cleanTargetCfg[f.name] === undefined && f.default !== null && f.default !== undefined) {
      cleanTargetCfg[f.name] = f.default;
    }
  });
  OWNED_ELSEWHERE.forEach((k) => delete cleanTargetCfg[k]);

  const isFabric = sourceId === "fabric" || sourceId === "powerbi_fabric";
  const modelField = isFabric ? "dataset_id" : "pbix_path";

  // Back to step 2 on an existing batch: update every project, each keeping its own name and model.
  if (createdProject && multiMode && batchItems.length > 0) {
    const built = [];
    for (const it of batchItems) {
      const p = it.project;
      const proj = await api.updateProject(p.project_id, {
        name: p.name,
        source_plugin: sourceId,
        target_plugin: targetId,
        source_account_id: sourceAccountId,
        target_account_id: targetAccountId,
        source_model_key: p.source_model_key,
        source_config: { ...sourceCfg, [modelField]: p.source_config?.[modelField] },
        target_config: cleanTargetCfg,
      });
      const rev = await api.runPreflightReview(proj.project_id);
      built.push({ project: proj, preflightReview: rev, mappingData: null, dryRunResult: null });
    }
    return built;
  }

  const isBatch = multiMode && selectedModels.length > 0 && !createdProject;
  if (isBatch) {
    cleanTargetCfg.project_group = name.trim() || `${sourceId.toUpperCase()} → ${targetId.toUpperCase()} Batch`;
  }
  const targets = isBatch
    ? selectedModels
    : [{ value: modelKey, label: name.trim() || `${sourceId.toUpperCase()} to ${targetId.toUpperCase()}` }];

  const built = [];
  for (const item of targets) {
    const cleanSourceCfg = isBatch
      ? { ...sourceCfg, [modelField]: item.value }
      : { ...sourceCfg };
    const cleanLabel = String(item.label || item.value || "Model").replace(/\.pbix$/i, "").slice(0, 60);
    const payload = {
      name: isBatch ? cleanLabel : name.trim() || cleanLabel,
      source_plugin: sourceId,
      target_plugin: targetId,
      source_account_id: sourceAccountId,
      target_account_id: targetAccountId,
      source_model_key: item.value || modelKey,
      source_config: cleanSourceCfg,
      target_config: cleanTargetCfg,
    };
    const proj =
      createdProject && targets.length === 1
        ? await api.updateProject(createdProject.project_id, payload)
        : await api.createProject(payload);
    const rev = await api.runPreflightReview(proj.project_id);
    built.push({ project: proj, preflightReview: rev, mappingData: null, dryRunResult: null });
  }
  return built;
}

export async function runBatchMappings(activeList, activeIdx, overrides) {
  const next = [];
  for (let i = 0; i < activeList.length; i += 1) {
    const it = activeList[i];
    if (i === activeIdx) {
      await api.savePreflightOverrides(it.project.project_id, overrides);
    }
    const maps = await api.inspectFieldMappings(it.project.project_id);
    next.push({ ...it, mappingData: maps });
  }
  return next;
}

export async function runBatchDryRuns(activeList, activeIdx, fieldEdits) {
  const next = [];
  for (let i = 0; i < activeList.length; i += 1) {
    const it = activeList[i];
    if (i === activeIdx) {
      await api.saveFieldOverrides(it.project.project_id, fieldEdits);
    }
    const dry = await api.triggerRun({ project_id: it.project.project_id, run_kind: "dry_run" });
    next.push({ ...it, dryRunResult: dry });
  }
  return next;
}

export async function runBatchDeploys(activeList, { forceFullOverride = false } = {}) {
  for (const it of activeList) {
    await api.triggerRun({
      project_id: it.project.project_id,
      run_kind: "sync",
      force_full_override: Boolean(forceFullOverride),
    });
  }
}


/**
 * Identifies where a multi-model selection comes from (Fabric workspace or the
 * local Power BI folder). "" means the source cannot list models, so any
 * selection made under another scope no longer applies.
 */
export function multiModelScope(sourcePluginId, sourceCfg) {
  if (sourcePluginId === "fabric" || sourcePluginId === "powerbi_fabric") {
    return sourceCfg?.workspace_id ? `${sourcePluginId}:${sourceCfg.workspace_id}` : "";
  }
  return sourcePluginId === "powerbi" ? "powerbi" : "";
}
