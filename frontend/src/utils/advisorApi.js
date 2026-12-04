import { authFetch, tryRefreshToken } from './api';

const API_BASE = (import.meta.env.VITE_API_BASE_URL || '/api').replace(/\/$/, '');

async function parseJsonOrThrow(res, fallbackMsg) {
  let activeRes = res;
  if (activeRes.status === 401 && activeRes._retryFn) {
    const newToken = await tryRefreshToken();
    if (newToken) {
      activeRes = await activeRes._retryFn(newToken);
    }
  }
  const data = await activeRes.json().catch(() => null);
  if (!activeRes.ok) {
    const detail = data?.detail || data?.error || data?.message || `${fallbackMsg} (HTTP ${activeRes.status})`;
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
  }
  return data;
}

export const advisorApi = {
  async getOptions(identityId = null) {
    const qs = identityId ? `?identity_id=${encodeURIComponent(identityId)}` : '';
    const res = await authFetch(`${API_BASE}/advisor/options${qs}`);
    return parseJsonOrThrow(res, 'Failed to load advisor connection options');
  },

  async getSnowflakeSchemas(database, identityId = null) {
    const params = new URLSearchParams({ database });
    if (identityId) params.set('identity_id', identityId);
    const res = await authFetch(`${API_BASE}/advisor/snowflake/schemas?${params.toString()}`);
    return parseJsonOrThrow(res, 'Failed to load Snowflake schemas');
  },

  async scanWorkspace(payload) {
    const res = await authFetch(`${API_BASE}/advisor/scan`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      timeoutMs: 300000,
    });
    return parseJsonOrThrow(res, 'Workspace scan failed');
  },

  async startScan(payload) {
    const res = await authFetch(`${API_BASE}/advisor/scan/start`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      timeoutMs: 30000,
    });
    return parseJsonOrThrow(res, 'Failed to start workspace scan');
  },

  async getScanJob(jobId) {
    const res = await authFetch(`${API_BASE}/advisor/scan/jobs/${encodeURIComponent(jobId)}`, {
      timeoutMs: 30000,
    });
    return parseJsonOrThrow(res, 'Failed to check scan status');
  },

  async listAssessments(limit = 10) {
    const res = await authFetch(`${API_BASE}/advisor/assessments?limit=${limit}`);
    return parseJsonOrThrow(res, 'Failed to load saved assessments');
  },

  async decideConflict(assessmentId, conflictId, resolved, canonicalChoice = 'source') {
    const res = await authFetch(
      `${API_BASE}/advisor/assessments/${encodeURIComponent(assessmentId)}/conflicts/${encodeURIComponent(conflictId)}/decision`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ resolved, canonical_choice: canonicalChoice }),
      },
    );
    return parseJsonOrThrow(res, 'Failed to save conflict decision');
  },

  async batchSync(assessmentId, modelIds, dryRun = false) {
    const res = await authFetch(
      `${API_BASE}/advisor/assessments/${encodeURIComponent(assessmentId)}/batch-sync`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ model_ids: modelIds, dry_run: dryRun }),
        timeoutMs: 180000,
      },
    );
    return parseJsonOrThrow(res, 'Batch sync request failed');
  },
};

