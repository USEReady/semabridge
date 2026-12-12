/**
 * Typed HTTP client for the SemaBridge Control Plane API.
 * Uses relative /api paths so one build works identically on local dev,
 * Azure Container Apps, Snowflake Native App (SPCS), and Databricks Apps.
 *
 * Every method takes a trailing `options` object ({ signal, timeoutMs, ... })
 * that is forwarded to the shared request wrapper, so callers can abort on
 * unmount and override the timeout per call.
 */

import { request } from "./httpClient.js";
import { LONG_TIMEOUT_MS, enc, withProjectFilter } from "./requestOptions.js";

const get = (path, options = {}) => request(path, options);
const send = (method, path, payload, options = {}) =>
  request(path, {
    method,
    ...(payload === undefined ? {} : { body: JSON.stringify(payload) }),
    ...options,
  });
/** Long-running operations default to LONG_TIMEOUT_MS; the caller may still override. */
const long = (options) => ({ timeoutMs: LONG_TIMEOUT_MS, ...options });

export const api = {
  getRuntime: (options) => get("/api/runtime", options),
  getHealthReady: (options) => get("/api/health/ready", options),
  getEndpoints: (options) => get("/api/endpoints", options),
  discoverResources: (pluginId, payload, options) =>
    send("POST", `/api/endpoints/${enc(pluginId)}/discover`, payload, options),

  uploadFile: (file, options = {}) => {
    const form = new FormData();
    form.append("file", file);
    return request("/api/uploads", { method: "POST", body: form, ...long(options) });
  },

  // Projects & RBAC
  listProjects: (options) => get("/api/projects", options),
  getProject: (projectId, options) => get(`/api/projects/${enc(projectId)}`, options),
  createProject: (payload, options) => send("POST", "/api/projects", payload, options),
  updateProject: (projectId, payload, options) =>
    send("PUT", `/api/projects/${enc(projectId)}`, payload, options),
  deleteProject: (projectId, options) =>
    send("DELETE", `/api/projects/${enc(projectId)}`, undefined, options),
  checkDuplicateSync: (payload, options) =>
    send("POST", "/api/projects/duplicate-check", payload, options),
  runPreflightReview: (projectId, options) =>
    send("POST", `/api/projects/${enc(projectId)}/preflight-review`, undefined, long(options)),
  savePreflightOverrides: (projectId, payload, options) =>
    send("PUT", `/api/projects/${enc(projectId)}/preflight-overrides`, payload, options),
  inspectFieldMappings: (projectId, options) =>
    send("POST", `/api/projects/${enc(projectId)}/field-mappings`, undefined, options),
  saveFieldOverrides: (projectId, payload, options) =>
    send("PUT", `/api/projects/${enc(projectId)}/field-overrides`, payload, options),
  grantMemberRole: (projectId, payload, options) =>
    send("POST", `/api/projects/${enc(projectId)}/members`, payload, options),
  getProjectGraph: (projectId, options) => get(`/api/projects/${enc(projectId)}/graph`, options),

  // Runs & Queue (dry runs and syncs can take minutes)
  triggerRun: (payload, options) => send("POST", "/api/runs", payload, long(options)),
  listRuns: (projectId = "", options) => get(withProjectFilter("/api/runs", projectId), options),
  cancelRun: (runId, options) => send("POST", `/api/runs/${enc(runId)}/cancel`, undefined, options),

  // Settings: Accounts, Watch Folders, AI Providers, Preferences & Storage
  listAccounts: (options) => get("/api/settings/accounts", options),
  importEnvAccounts: (options) =>
    send("POST", "/api/settings/accounts/import-env", undefined, options),
  startDeviceOAuth: (pluginId, payload = {}, options) =>
    send("POST", `/api/settings/oauth/${enc(pluginId)}/device-start`, payload, options),
  pollDeviceOAuth: (pluginId, flowId, options) =>
    get(`/api/settings/oauth/${enc(pluginId)}/device-poll/${enc(flowId)}`, options),
  saveAccount: (payload, options) => send("POST", "/api/settings/accounts", payload, options),
  deleteAccount: (accountId, options) =>
    send("DELETE", `/api/settings/accounts/${enc(accountId)}`, undefined, options),
  testAccount: (accountId, options) =>
    send("POST", `/api/settings/accounts/${enc(accountId)}/test`, undefined, options),

  listLocalFolders: (options) => get("/api/settings/folders", options),
  addLocalFolder: (payload, options) => send("POST", "/api/settings/folders", payload, options),
  deleteLocalFolder: (folderId, options) =>
    send("DELETE", `/api/settings/folders/${enc(folderId)}`, undefined, options),

  listAiProviders: (options) => get("/api/settings/ai-providers", options),
  saveAiProvider: (payload, options) =>
    send("POST", "/api/settings/ai-providers", payload, options),
  deleteAiProvider: (providerId, options) =>
    send("DELETE", `/api/settings/ai-providers/${enc(providerId)}`, undefined, options),

  getPreferences: (options) => get("/api/settings/preferences", options),
  updatePreferences: (preferences, options) =>
    send("PUT", "/api/settings/preferences", { preferences }, options),
  getStorageSummary: (options) => get("/api/settings/storage", options),

  // Drift Monitoring, Ontology Explorer, Verified Queries & History/Rollback
  listDriftEvents: (projectId = "", options, filters = {}) => {
    const q = new URLSearchParams();
    if (projectId) q.set("project_id", projectId);
    if (filters.state) q.set("state", filters.state);
    if (filters.category) q.set("category", filters.category);
    const qs = q.toString();
    return get(qs ? `/api/drift/events?${qs}` : "/api/drift/events", options);
  },
  resolveDriftEvent: (eventId, options) =>
    send("POST", `/api/drift/events/${enc(eventId)}/resolve`, undefined, options),
  acknowledgeDriftEvent: (eventId, options) =>
    send("POST", `/api/drift/events/${enc(eventId)}/acknowledge`, undefined, options),
  acknowledgeDriftFinding: (findingId, note = "", options) =>
    send("POST", `/api/drift/findings/${enc(findingId)}/acknowledge`, { note }, options),
  approveWarehouseChangeFinding: (findingId, note = "", options) =>
    send("POST", `/api/drift/findings/${enc(findingId)}/approve-warehouse-change`, { note }, options),
  ignoreDriftFinding: (findingId, note = "", options) =>
    send("POST", `/api/drift/findings/${enc(findingId)}/ignore`, { note }, options),
  triggerDriftCheck: (payload, options) => send("POST", "/api/drift/check", payload, options),
  listDriftSchedules: (projectId = "", options) =>
    get(withProjectFilter("/api/drift/schedules", projectId), options),
  saveDriftSchedule: (payload, options) => send("POST", "/api/drift/schedules", payload, options),
  deleteDriftSchedule: (scheduleId, options) =>
    send("DELETE", `/api/drift/schedules/${enc(scheduleId)}`, undefined, options),

  getOntology: (projectId, options) => get(`/api/ontology/${enc(projectId)}`, options),

  listVerifiedQueries: (projectId, options) =>
    get(`/api/ai/verified-queries/${enc(projectId)}`, options),
  saveVerifiedQuery: (payload, options) =>
    send("POST", "/api/ai/verified-queries", payload, options),

  compareSnapshots: (leftSnapshotId, rightSnapshotId, options) =>
    send(
      "POST",
      "/api/history/compare",
      { left_snapshot_id: leftSnapshotId, right_snapshot_id: rightSnapshotId },
      options
    ),
  rollbackSnapshot: (projectId, snapshotId, options) =>
    send("POST", "/api/history/rollback", { project_id: projectId, snapshot_id: snapshotId }, options),

  // Governance, Parity, BI-Truth & Blast Radius
  getParity: (projectId, options) => get(`/api/governance/parity/${enc(projectId)}`, options),
  getLiveParityValues: (projectId, refresh = false, parityDimension = "", options) => {
    const qs = new URLSearchParams({ refresh: refresh ? "true" : "false" });
    if (parityDimension) qs.set("parity_dimension", parityDimension);
    return send(
      "POST",
      `/api/governance/parity/${enc(projectId)}/live-values?${qs.toString()}`,
      undefined,
      long(options)
    );
  },
  crossCompare: (leftProjectId, rightProjectId, options) =>
    send(
      "POST",
      "/api/governance/cross-compare",
      { left_project_id: leftProjectId, right_project_id: rightProjectId },
      options
    ),
  autoCrossCompare: (overlapThreshold = 0.5, options) =>
    get(`/api/governance/cross-compare/auto?overlap_threshold=${enc(overlapThreshold)}`, options),
  generateBiTruth: (projectId, options) =>
    send("POST", `/api/governance/bi-truth/${enc(projectId)}/generate`, undefined, options),
  evaluateBiTruth: (projectId, options) =>
    send("POST", `/api/governance/bi-truth/${enc(projectId)}/evaluate`, undefined, options),
  clearBiTruthCases: (projectId, options) =>
    send("DELETE", `/api/governance/bi-truth/${enc(projectId)}/cases`, undefined, options),
  getBiTruthGate: (projectId, options) =>
    get(`/api/governance/bi-truth/${enc(projectId)}/gate`, options),
  addWindowTruthCase: (projectId, payload, options) =>
    send("POST", `/api/governance/bi-truth/${enc(projectId)}/window-case`, payload, options),
  listWindowTruthCases: (projectId, options) =>
    get(`/api/governance/bi-truth/${enc(projectId)}/window-case`, options),
  listGoldenDatasets: (projectId, options) =>
    get(`/api/governance/golden-dataset/${enc(projectId)}`, options),
  captureGoldenDataset: (projectId, payload, options) =>
    send("POST", `/api/governance/golden-dataset/${enc(projectId)}/capture`, payload, long(options)),
  compareGoldenDataset: (projectId, payload, options) =>
    send("POST", `/api/governance/golden-dataset/${enc(projectId)}/compare`, payload, long(options)),
  injectTruthCases: (projectId, caseIds = [], options) =>
    send("POST", `/api/governance/bi-truth/${enc(projectId)}/inject`, { case_ids: caseIds }, options),
  runDueDriftSchedules: (projectId = "", options) =>
    send("POST", `/api/drift/schedules/run-due${projectId ? `?project_id=${enc(projectId)}` : ""}`, undefined, options),
  getSirLinter: (projectId, options) =>
    get(`/api/governance/linter/${enc(projectId)}`, options),
  simulateAiImpact: (payload, options) =>
    send("POST", "/api/governance/ai-impact", payload, options),
  getSecurityPolicies: (projectId, options) =>
    get(`/api/governance/security/${enc(projectId)}`, options),
  setBiTruthSourceValue: (projectId, caseId, value, options) =>
    send(
      "PUT",
      `/api/governance/bi-truth/${enc(projectId)}/cases/${enc(caseId)}`,
      { expected_source_value: value },
      options
    ),
  runBlastRadius: (payload, options) =>
    send("POST", "/api/governance/blast-radius", payload, options),
  getMergeSuggestions: (options) => get("/api/governance/merge-suggestions", options),
  promoteCanonicalMetric: (projectId, metricId, options) =>
    send(
      "POST",
      "/api/governance/canonical-metrics",
      { project_id: projectId, metric_id: metricId },
      options
    ),
  getConformance: (options) => get("/api/governance/conformance", options),
  approveEvidence: (projectId, notes, options) =>
    send("POST", "/api/governance/evidence/approve", { project_id: projectId, notes }, options),
  listEvidenceApprovals: (projectId, options) =>
    get(`/api/governance/evidence/${enc(projectId)}/approvals`, options),
  evidenceExportUrl: (projectId) => `/api/governance/evidence/${enc(projectId)}/export.xlsx`,
  evidencePdfExportUrl: (projectId) => `/api/governance/evidence/${enc(projectId)}/export.pdf`,

  // Audit & Ask AI
  listAudit: (projectId = "", options) => get(withProjectFilter("/api/audit", projectId), options),
  askAi: (projectId, question, allowLocalFallback = true, options) =>
    send(
      "POST",
      "/api/ai/ask",
      { project_id: projectId, question, allow_local_fallback: allowLocalFallback },
      options
    ),
  aiResolveMetrics: (projectId, metricIds = null, options) =>
    send("POST", `/api/projects/${enc(projectId)}/ai-resolve`, { metric_ids: metricIds }, long(options)),
  getMetricDefinition: (projectId, metricId, options) =>
    get(`/api/projects/${enc(projectId)}/metrics/${enc(metricId)}/definition`, options),
  updateAiResolvedMetric: (projectId, metricId, expr, options) =>
    send("PUT", `/api/projects/${enc(projectId)}/ai-resolve/${enc(metricId)}`, { expr }, options),
  approveAiResolvedMetric: (projectId, metricId, options) =>
    send(
      "POST",
      `/api/projects/${enc(projectId)}/ai-resolve/${enc(metricId)}/approve`,
      undefined,
      options
    ),
  revertAiResolvedMetric: (projectId, metricId, options) =>
    send("DELETE", `/api/projects/${enc(projectId)}/ai-resolve/${enc(metricId)}`, undefined, options),
  listPowerQueryTables: (projectId, options) =>
    get(`/api/projects/${enc(projectId)}/power-query`, long(options)),
  transpilePowerQuery: (projectId, tableId, mode = "view", options) =>
    send("POST", `/api/projects/${enc(projectId)}/power-query/${enc(tableId)}/transpile`, { mode }, long(options)),
  materializePowerQuery: (projectId, tableId, sql, mode = "view", options) =>
    send(
      "POST",
      `/api/projects/${enc(projectId)}/power-query/${enc(tableId)}/materialize`,
      { sql, mode },
      long(options)
    ),
  markPowerQueryMaterialized: (projectId, tableId, materialized = true, options) =>
    send(
      "PUT",
      `/api/projects/${enc(projectId)}/power-query/${enc(tableId)}/mark-materialized`,
      { materialized },
      options
    ),
  getSyncSchedule: (projectId, options) =>
    get(`/api/projects/${enc(projectId)}/sync-schedule`, options),
  saveSyncSchedule: (projectId, payload, options) =>
    send("PUT", `/api/projects/${enc(projectId)}/sync-schedule`, payload, options),
  runSyncScheduleNow: (projectId, options) =>
    send("POST", `/api/projects/${enc(projectId)}/sync-schedule/run-now`, undefined, long(options)),
};
