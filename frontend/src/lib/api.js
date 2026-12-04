/**
 * Typed HTTP client for the SemaBridge Control Plane API.
 * Uses relative /api paths so one build works identically on local dev,
 * Azure Container Apps, Snowflake Native App (SPCS), and Databricks Apps.
 */

async function request(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (!(options.body instanceof FormData) && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const resp = await fetch(path, { ...options, headers });
  if (!resp.ok) {
    let detail = `${resp.status} ${resp.statusText}`;
    try {
      const errJson = await resp.json();
      detail = errJson.detail || errJson.error || detail;
    } catch {
      // keep status text
    }
    throw new Error(detail);
  }
  const contentType = resp.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    return resp.json();
  }
  return resp;
}

export const api = {
  getRuntime: () => request("/api/runtime"),
  getHealthReady: () => request("/api/health/ready"),
  getEndpoints: () => request("/api/endpoints"),
  discoverResources: (pluginId, payload) =>
    request(`/api/endpoints/${encodeURIComponent(pluginId)}/discover`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  uploadFile: async (file) => {
    const form = new FormData();
    form.append("file", file);
    return request("/api/uploads", { method: "POST", body: form });
  },

  // Projects & RBAC
  listProjects: () => request("/api/projects"),
  getProject: (projectId) => request(`/api/projects/${projectId}`),
  createProject: (payload) =>
    request("/api/projects", { method: "POST", body: JSON.stringify(payload) }),
  updateProject: (projectId, payload) =>
    request(`/api/projects/${encodeURIComponent(projectId)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  deleteProject: (projectId) =>
    request(`/api/projects/${projectId}`, { method: "DELETE" }),
  checkDuplicateSync: (payload) =>
    request("/api/projects/duplicate-check", { method: "POST", body: JSON.stringify(payload) }),
  runPreflightReview: (projectId) =>
    request(`/api/projects/${encodeURIComponent(projectId)}/preflight-review`, {
      method: "POST",
    }),
  savePreflightOverrides: (projectId, payload) =>
    request(`/api/projects/${encodeURIComponent(projectId)}/preflight-overrides`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  inspectFieldMappings: (projectId) =>
    request(`/api/projects/${encodeURIComponent(projectId)}/field-mappings`, {
      method: "POST",
    }),
  saveFieldOverrides: (projectId, payload) =>
    request(`/api/projects/${encodeURIComponent(projectId)}/field-overrides`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  grantMemberRole: (projectId, payload) =>
    request(`/api/projects/${projectId}/members`, { method: "POST", body: JSON.stringify(payload) }),
  getProjectGraph: (projectId) => request(`/api/projects/${projectId}/graph`),

  // Runs & Queue
  triggerRun: (payload) =>
    request("/api/runs", { method: "POST", body: JSON.stringify(payload) }),
  listRuns: (projectId = "") =>
    request(`/api/runs${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`),
  cancelRun: (runId) => request(`/api/runs/${runId}/cancel`, { method: "POST" }),

  // Settings: Accounts, Watch Folders, AI Providers, Preferences & Storage
  listAccounts: () => request("/api/settings/accounts"),
  importEnvAccounts: () =>
    request("/api/settings/accounts/import-env", { method: "POST" }),
  startDeviceOAuth: (pluginId, payload = {}) =>
    request(`/api/settings/oauth/${encodeURIComponent(pluginId)}/device-start`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  pollDeviceOAuth: (pluginId, flowId) =>
    request(
      `/api/settings/oauth/${encodeURIComponent(pluginId)}/device-poll/${encodeURIComponent(flowId)}`
    ),
  saveAccount: (payload) =>
    request("/api/settings/accounts", { method: "POST", body: JSON.stringify(payload) }),
  deleteAccount: (accountId) =>
    request(`/api/settings/accounts/${accountId}`, { method: "DELETE" }),
  testAccount: (accountId) =>
    request(`/api/settings/accounts/${accountId}/test`, { method: "POST" }),

  listLocalFolders: () => request("/api/settings/folders"),
  addLocalFolder: (payload) =>
    request("/api/settings/folders", { method: "POST", body: JSON.stringify(payload) }),
  deleteLocalFolder: (folderId) =>
    request(`/api/settings/folders/${folderId}`, { method: "DELETE" }),

  listAiProviders: () => request("/api/settings/ai-providers"),
  saveAiProvider: (payload) =>
    request("/api/settings/ai-providers", { method: "POST", body: JSON.stringify(payload) }),
  deleteAiProvider: (providerId) =>
    request(`/api/settings/ai-providers/${providerId}`, { method: "DELETE" }),

  getPreferences: () => request("/api/settings/preferences"),
  updatePreferences: (preferences) =>
    request("/api/settings/preferences", {
      method: "PUT",
      body: JSON.stringify({ preferences }),
    }),
  getStorageSummary: () => request("/api/settings/storage"),

  // Drift Monitoring, Ontology Explorer, Verified Queries & History/Rollback
  listDriftEvents: (projectId = "") =>
    request(`/api/drift/events${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`),
  resolveDriftEvent: (eventId) =>
    request(`/api/drift/events/${eventId}/resolve`, { method: "POST" }),
  triggerDriftCheck: (payload) =>
    request("/api/drift/check", { method: "POST", body: JSON.stringify(payload) }),
  listDriftSchedules: (projectId = "") =>
    request(`/api/drift/schedules${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`),
  saveDriftSchedule: (payload) =>
    request("/api/drift/schedules", { method: "POST", body: JSON.stringify(payload) }),
  deleteDriftSchedule: (scheduleId) =>
    request(`/api/drift/schedules/${scheduleId}`, { method: "DELETE" }),

  getOntology: (projectId) => request(`/api/ontology/${projectId}`),

  listVerifiedQueries: (projectId) => request(`/api/ai/verified-queries/${projectId}`),
  saveVerifiedQuery: (payload) =>
    request("/api/ai/verified-queries", { method: "POST", body: JSON.stringify(payload) }),

  compareSnapshots: (leftSnapshotId, rightSnapshotId) =>
    request("/api/history/compare", {
      method: "POST",
      body: JSON.stringify({
        left_snapshot_id: leftSnapshotId,
        right_snapshot_id: rightSnapshotId,
      }),
    }),
  rollbackSnapshot: (projectId, snapshotId) =>
    request("/api/history/rollback", {
      method: "POST",
      body: JSON.stringify({ project_id: projectId, snapshot_id: snapshotId }),
    }),

  // Governance, Parity, BI-Truth & Blast Radius
  getParity: (projectId) => request(`/api/governance/parity/${projectId}`),
  getLiveParityValues: (projectId, refresh = false) =>
    request(`/api/governance/parity/${projectId}/live-values?refresh=${refresh ? "true" : "false"}`, { method: "POST" }),
  crossCompare: (leftProjectId, rightProjectId) =>
    request("/api/governance/cross-compare", {
      method: "POST",
      body: JSON.stringify({ left_project_id: leftProjectId, right_project_id: rightProjectId }),
    }),
  generateBiTruth: (projectId) =>
    request(`/api/governance/bi-truth/${projectId}/generate`, { method: "POST" }),
  evaluateBiTruth: (projectId) =>
    request(`/api/governance/bi-truth/${projectId}/evaluate`, { method: "POST" }),
  runBlastRadius: (payload) =>
    request("/api/governance/blast-radius", { method: "POST", body: JSON.stringify(payload) }),
  getMergeSuggestions: () => request("/api/governance/merge-suggestions"),
  promoteCanonicalMetric: (projectId, metricId) =>
    request("/api/governance/canonical-metrics", {
      method: "POST",
      body: JSON.stringify({ project_id: projectId, metric_id: metricId }),
    }),
  getConformance: () => request("/api/governance/conformance"),
  approveEvidence: (projectId, notes) =>
    request("/api/governance/evidence/approve", {
      method: "POST",
      body: JSON.stringify({ project_id: projectId, notes }),
    }),
  listEvidenceApprovals: (projectId) =>
    request(`/api/governance/evidence/${projectId}/approvals`),
  evidenceExportUrl: (projectId) => `/api/governance/evidence/${projectId}/export.xlsx`,

  // Audit & Ask AI
  listAudit: (projectId = "") =>
    request(`/api/audit${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`),
  askAi: (projectId, question, allowLocalFallback = true) =>
    request("/api/ai/ask", {
      method: "POST",
      body: JSON.stringify({
        project_id: projectId,
        question,
        allow_local_fallback: allowLocalFallback,
      }),
    }),
  aiResolveMetrics: (projectId, metricIds = null) =>
    request(`/api/projects/${projectId}/ai-resolve`, {
      method: "POST",
      body: JSON.stringify({ metric_ids: metricIds }),
    }),
  getMetricDefinition: (projectId, metricId) =>
    request(`/api/projects/${projectId}/metrics/${encodeURIComponent(metricId)}/definition`),
  updateAiResolvedMetric: (projectId, metricId, expr) =>
    request(`/api/projects/${projectId}/ai-resolve/${encodeURIComponent(metricId)}`, {
      method: "PUT",
      body: JSON.stringify({ expr }),
    }),
  revertAiResolvedMetric: (projectId, metricId) =>
    request(`/api/projects/${projectId}/ai-resolve/${encodeURIComponent(metricId)}`, {
      method: "DELETE",
    }),
};
