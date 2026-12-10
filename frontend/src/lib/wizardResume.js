import { api } from "./api";

const KEY_PREFIX = "semabridge-wizard-step:";

export function saveWizardBookmark(projectId, stepNum) {
  if (!projectId || !stepNum) return;
  try {
    const prev = readWizardBookmark(projectId);
    if (stepNum >= prev) {
      localStorage.setItem(`${KEY_PREFIX}${projectId}`, String(stepNum));
    }
  } catch {
    // Ignore storage quota / privacy mode errors
  }
}

export function readWizardBookmark(projectId) {
  if (!projectId) return 0;
  try {
    const raw = localStorage.getItem(`${KEY_PREFIX}${projectId}`);
    const parsed = Number.parseInt(raw || "0", 10);
    return Number.isFinite(parsed) ? parsed : 0;
  } catch {
    return 0;
  }
}

function hasKeys(obj) {
  return Boolean(obj && typeof obj === "object" && Object.keys(obj).length > 0);
}

/**
 * Load an existing project and hydrate the furthest wizard step it had reached:
 * - Step 5 if a succeeded dry_run with a saved summary exists
 * - Step 4 if ontology/field overrides were saved or bookmark >= 4
 * - Step 3 if bookmark >= 3
 * - Step 2 otherwise
 */
export async function resumeProjectWizard(projectId, signal) {
  const options = signal ? { signal } : {};
  const [proj, runs] = await Promise.all([
    api.getProject(projectId, options),
    api.listRuns(projectId, options).catch(() => []),
  ]);
  const bookmark = readWizardBookmark(projectId);
  const tcfg = proj.target_config || {};

  const latestDryRun = (runs || []).find(
    (r) =>
      r.run_kind === "dry_run" &&
      r.status === "succeeded" &&
      r.summary &&
      typeof r.summary === "object" &&
      r.summary.readiness_status
  );

  if (latestDryRun) {
    return {
      proj,
      step: 5,
      maxUnlocked: 6,
      dryRunResult: latestDryRun.summary,
      preflightReview: null,
      mappingData: null,
      resumedNote: "Resumed at Step 5 (SIR Dry Run) from latest dry-run snapshot.",
    };
  }

  if (hasKeys(tcfg.field_overrides) || hasKeys(tcfg.ontology_overrides) || bookmark >= 4) {
    try {
      const mappingData = await api.inspectFieldMappings(projectId, options);
      return {
        proj,
        step: 4,
        maxUnlocked: 4,
        dryRunResult: null,
        preflightReview: null,
        mappingData,
        resumedNote: "Resumed at Step 4 (Column & Target Match).",
      };
    } catch {
      // Fall back to Step 2 if live inspection fails
    }
  }

  if (bookmark >= 3) {
    try {
      const preflightReview = await api.runPreflightReview(projectId, options);
      return {
        proj,
        step: 3,
        maxUnlocked: 3,
        dryRunResult: null,
        preflightReview,
        mappingData: null,
        resumedNote: "Resumed at Step 3 (Ontology Review).",
      };
    } catch {
      // Fall back to Step 2 if preflight fails
    }
  }

  return {
    proj,
    step: 2,
    maxUnlocked: 2,
    dryRunResult: null,
    preflightReview: null,
    mappingData: null,
    resumedNote: "",
  };
}

