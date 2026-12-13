import { request } from "./httpClient.js";
import { LONG_TIMEOUT_MS, enc } from "./requestOptions.js";

/**
 * Migration Advisor client: every call goes through the shared request wrapper
 * and accepts a trailing `options` ({ signal, timeoutMs, ... }).
 * Workspace scans and batch syncs default to LONG_TIMEOUT_MS.
 */
export const advisorApi = {
  getOptions: (options = {}) => request("/api/advisor/options", options),

  getResources: (pluginId, resourceType, extra = {}, options = {}) => {
    const params = new URLSearchParams({ plugin_id: pluginId, resource_type: resourceType, ...extra });
    return request(`/api/advisor/resources?${params.toString()}`, options);
  },

  scanWorkspace: (payload, options = {}) =>
    request("/api/advisor/scan", {
      method: "POST",
      body: JSON.stringify(payload),
      timeoutMs: LONG_TIMEOUT_MS,
      ...options,
    }),

  listAssessments: (limit = 10, options = {}) =>
    request(`/api/advisor/assessments?limit=${enc(limit)}`, options),

  decideConflict: (assessmentId, conflictId, resolved, canonicalChoice = "source", options = {}) =>
    request(`/api/advisor/assessments/${enc(assessmentId)}/conflicts/${enc(conflictId)}/decision`, {
      method: "POST",
      body: JSON.stringify({ resolved, canonical_choice: canonicalChoice }),
      ...options,
    }),

  getAssessment: (assessmentId, options = {}) =>
    request(`/api/advisor/assessments/${enc(assessmentId)}`, { ...options }),

  exportAssessmentUrl: (assessmentId) => `/api/advisor/assessments/${enc(assessmentId)}/export`,

  batchSync: (assessmentId, modelIds, dryRun = false, options = {}) =>
    request(`/api/advisor/assessments/${enc(assessmentId)}/batch-sync`, {
      method: "POST",
      body: JSON.stringify({ model_ids: modelIds, dry_run: dryRun }),
      timeoutMs: LONG_TIMEOUT_MS,
      ...options,
    }),
};
