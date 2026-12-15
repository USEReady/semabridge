import type {
  BulkInventoryResponse,
  BulkJob,
  CodeGroup,
  EnvSettingsResponse,
  MigrationRun,
  OverviewMetrics,
  PbixInspection,
} from './types';

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const data = await res.json();
      msg = data.detail || data.error || msg;
    } catch {
      // ignore
    }
    throw new Error(msg);
  }
  return res.json() as Promise<T>;
}

export const api = {
  health: () => req<{ status: string; naming_source: string }>('/api/health'),
  overview: () => req<OverviewMetrics>('/api/overview'),
  listMigrations: () => req<{ runs: MigrationRun[] }>('/api/migrations'),
  getMigration: (runId: string) => req<MigrationRun>(`/api/migrations/${runId}`),
  deleteMigration: (runId: string) =>
    req<{ deleted: boolean }>(`/api/migrations/${runId}`, { method: 'DELETE' }),
  cancelMigration: (runId: string) =>
    req<{ cancelled: boolean }>(`/api/migrations/${runId}/cancel`, { method: 'POST' }),
  retryMigration: (runId: string, opts?: { scope?: string; publish_dashboard?: boolean }) =>
    req<MigrationRun>(`/api/migrations/${runId}/retry`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(opts || {}),
    }),
  getSqlArtifacts: (runId: string) =>
    req<{
      schema: string;
      sql_path: string | null;
      create_tables_sql: string | null;
      name_mapping_csv: string | null;
      relationships_json: unknown;
    }>(`/api/migrations/${runId}/artifacts/sql`),

  inspectPbix: (pbixPath: string) =>
    req<PbixInspection>('/api/pbix/inspect', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pbix_path: pbixPath }),
    }),

  uploadPbixWithProgress: (
    file: File,
    onProgress: (pct: number) => void
  ): Promise<{
    upload_id: string;
    file_name: string;
    pbix_path: string;
    file_size_bytes: number;
  }> =>
    new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/pbix/upload');
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) {
          onProgress(Math.round((e.loaded / e.total) * 100));
        }
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(JSON.parse(xhr.responseText));
        } else {
          try {
            const err = JSON.parse(xhr.responseText);
            reject(new Error(err.detail || `Upload failed (${xhr.status})`));
          } catch {
            reject(new Error(`Upload failed (${xhr.status})`));
          }
        }
      };
      xhr.onerror = () => reject(new Error('Network error during PBIX upload'));
      const form = new FormData();
      form.append('file', file);
      xhr.send(form);
    }),

  testDatabricksConnection: (payload: {
    server_hostname?: string;
    http_path?: string;
    catalog?: string;
    auth_type?: string;
    access_token?: string;
    staging_volume?: string;
  }) =>
    req<{
      ok: boolean;
      workspace?: string;
      catalog?: string;
      user?: string;
      auth_type?: string;
      message?: string;
      error?: string;
    }>('/api/databricks/test-connection', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  discoverDatabricks: (payload: {
    server_hostname?: string;
    http_path?: string;
    catalog?: string;
    auth_type?: string;
    access_token?: string;
  }) =>
    req<{
      ok: boolean;
      catalogs: string[];
      schemas: string[];
      volumes: string[];
      error?: string;
    }>('/api/databricks/discover', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  startMigration: (payload: {
    pbix_path: string;
    catalog?: string;
    schema_name: string;
    scope: string;
    publish_dashboard: boolean;
    selected_tables?: string[];
    server_hostname?: string;
    http_path?: string;
    auth_type?: string;
    access_token?: string;
    staging_volume?: string;
  }) =>
    req<MigrationRun>('/api/migrations', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  getCodeExplorer: () => req<{ tree: CodeGroup[] }>('/api/code-explorer'),

  getEnvSettings: () => req<EnvSettingsResponse>('/api/settings/env'),
  saveEnvSettings: (payload: {
    updates: Record<string, string>;
    custom?: Array<{ key: string; value: string }>;
    sync_databricks_json?: boolean;
  }) =>
    req<EnvSettingsResponse>('/api/settings/env', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  clearEnvSecret: (key: string) =>
    req<EnvSettingsResponse>(`/api/settings/env/secret/${encodeURIComponent(key)}`, {
      method: 'DELETE',
    }),

  bulkInventory: (payload: { folder_path?: string; pbix_paths?: string[] }) =>
    req<BulkInventoryResponse>('/api/bulk/inventory', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  bulkStageVolume: (payload: {
    pbix_paths: string[];
    volume_dir: string;
    batch_size?: number;
    clean_package?: boolean;
  }) =>
    req<{
      volume_dir: string;
      staged: Array<{ file_name: string; remote_path: string; bytes: number; artifact_sha256?: string; batch?: string }>;
      failed: Array<{ file_name?: string; file?: string; error: string }>;
      batches?: Array<{ batch: string; volume_dir: string; files: unknown[]; genie_command: string }>;
      genie_command: string;
    }>('/api/bulk/stage-volume', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  bulkExecute: (payload: {
    items: Array<{ pbix_path: string; schema_name: string }>;
    catalog?: string;
    scope: string;
    publish_dashboard: boolean;
  }) =>
    req<BulkJob>('/api/bulk/execute', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  listBulkJobs: () => req<{ jobs: BulkJob[] }>('/api/bulk/jobs'),
  getBulkJob: (jobId: string) => req<BulkJob>(`/api/bulk/jobs/${jobId}`),

  testDatasetSql: (runId: string, sql: string) =>
    req<{ ok: boolean; columns?: string[]; rows?: Record<string, unknown>[]; row_count?: number; error?: string }>(
      `/api/migrations/${runId}/datasets/test-sql`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sql }),
      }
    ),

  updateDatasetSql: (runId: string, datasetName: string, query: string, pushToDatabricks: boolean) =>
    req<{ ok: boolean; run: MigrationRun; dashboard_url?: string | null }>(
      `/api/migrations/${runId}/datasets/${encodeURIComponent(datasetName)}`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query, push_to_databricks: pushToDatabricks }),
      }
    ),
  lockPlan: (plan: Record<string, unknown>, approver = 'local-approver') =>
    req<{ manifest_sha256: string; approver: string }>('/api/plan/lock', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ plan, approver }),
    }),

  rollbackDashboard: (runId: string) =>
    req<{ ok: boolean; dashboard_url: string; run: MigrationRun }>(`/api/migrations/${runId}/rollback`, {
      method: 'POST',
    }),
};

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms == null) return '—';
  if (ms < 1000) return `${ms} ms`;
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(1)} s`;
  const m = Math.floor(s / 60);
  const rem = Math.round(s % 60);
  return `${m}m ${rem}s`;
}
