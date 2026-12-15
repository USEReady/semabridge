export type NavPage =
  | 'overview'
  | 'new-migration'
  | 'bulk-migration'
  | 'pipeline'
  | 'code-explorer'
  | 'extraction'
  | 'transfer'
  | 'dashboard'
  | 'deployment'
  | 'validation'
  | 'history'
  | 'settings';

export type NodeStatus = 'Pending' | 'Running' | 'Completed' | 'Failed' | 'Skipped';

export interface PipelineNode {
  id: string;
  title: string;
  script: string;
  function: string;
  status: NodeStatus;
  start_time: string | null;
  end_time: string | null;
  duration_ms: number | null;
  input: unknown;
  output: unknown;
  logs: string[];
  error: string | null;
  retryable: boolean;
}

export interface TableColumnMeta {
  original: string;
  sanitized: string;
  type: string;
}

export interface ExtractedTable {
  original_name: string;
  sanitized_name: string;
  rows: number;
  column_count: number;
  columns: TableColumnMeta[];
  preview: Record<string, unknown>[];
}

export interface IdentifierMapping {
  table: string;
  original: string;
  sanitized: string;
  kind: 'table' | 'column';
}

export interface RelationshipInfo {
  from_table: string;
  from_column: string;
  to_table: string;
  to_column: string;
  active: boolean;
}

export interface MeasureInfo {
  table: string;
  name: string;
  expression: string;
}

export interface VisualEntry {
  visualType: string;
  title: string;
  mappedType: string | null;
  page?: string;
}

export interface ReportPageInfo {
  name: string;
  visualCount: number;
  visuals: VisualEntry[];
}

export interface PbixInspection {
  file_name: string;
  file_path: string;
  file_size_bytes: number;
  has_datamodel: boolean;
  is_thin_report: boolean;
  report_format: 'classic_layout' | 'pbir' | 'none';
  tables: ExtractedTable[];
  total_rows: number;
  date_tables_skipped: string[];
  measure_only_tables_skipped: string[];
  identifier_mappings: IdentifierMapping[];
  relationships: RelationshipInfo[];
  measures: MeasureInfo[];
  calculated_columns: MeasureInfo[];
  report_pages: ReportPageInfo[];
  supported_visuals_count: number;
  unsupported_visuals: VisualEntry[];
  power_query_m?: Array<{ table: string; transforms: string }>;
}

export interface TransferRecord {
  source_table: string;
  target_table: string;
  rows_extracted: number;
  rows_uploaded: number;
  rows_inserted: number;
  failed_records?: number;
  file_size_bytes?: number | null;
  duration_ms: number;
  mode: string;
  status: string;
  validation_status?: string;
}

export interface DashboardConversionInfo {
  lvdash_path: string;
  report_path: string;
  pages_count: number;
  datasets_count: number;
  datasets: Array<{
    name: string;
    displayName?: string;
    query?: string;
    queryLines?: string[];
  }>;
  pages: Array<{
    name: string;
    displayName?: string;
    layout?: unknown[];
  }>;
  migrated_visuals: Array<{
    page?: string;
    title?: string;
    pbi_type?: string;
    db_type?: string;
    visualType?: string;
    lakeviewType?: string;
    dataset?: string;
  }>;
  skipped_visuals: Array<{
    page?: string;
    title?: string;
    visualType: string;
    reason?: string;
  }>;
  measures_needing_translation: Array<
    string | { page?: string; dataset?: string; measure: string }
  >;
  lvdash_json: Record<string, unknown>;
}

export interface DeploymentInfo {
  workspace: string;
  catalog: string;
  schema: string;
  created_tables: string[];
  dashboard_id: string | null;
  dashboard_url: string | null;
  creation_status: string;
  publishing_status: string;
  pre_change_snapshot?: Record<string, unknown> | null;
}

export interface ValidationReport {
  data_parity: string;
  structural_parity: string;
  semantic_parity: string;
  visual_parity: string;
  tables_migrated: number;
  total_rows_migrated: number;
  relationships_count: number;
  validation_problems: string[];
  validation_warnings: string[];
  visuals_migrated: number;
  visuals_skipped: number;
  dax_measures_flagged: number;
  datasets_generated?: number;
  row_comparison?: Array<{
    table: string;
    source_rows: number;
    target_rows: number;
    status: string;
  }>;
  dashboard_url: string | null;
}

export interface MigrationRun {
  run_id: string;
  pbix_path: string;
  pbix_name: string;
  catalog: string;
  schema: string;
  scope: 'full' | 'data_only' | 'dashboard_only' | 'extract_only';
  publish_dashboard: boolean;
  workspace_host: string;
  status: 'Running' | 'Completed' | 'Failed' | 'Cancelled';
  created_at: string;
  started_at: string;
  finished_at: string | null;
  duration_ms: number | null;
  nodes: PipelineNode[];
  extraction: PbixInspection | null;
  transfer: TransferRecord[];
  dashboard: DashboardConversionInfo | null;
  deployment: DeploymentInfo | null;
  validation_report: ValidationReport | null;
  errors: Array<{ node_id: string; error: string; time: string }>;
}

export interface OverviewMetrics {
  total_migrations: number;
  successful_migrations: number;
  failed_migrations: number;
  running_migrations: number;
  cancelled_migrations: number;
  total_pbix_processed: number;
  tables_migrated: number;
  visuals_converted: number;
  dashboards_published: number;
  success_rate: number | null;
  avg_duration_ms: number | null;
  recent_errors: Array<{
    run_id: string;
    pbix_name: string;
    node_id: string;
    error: string;
    time: string;
  }>;
  recent_activity: Array<{
    run_id: string;
    pbix_name: string;
    catalog: string;
    schema: string;
    scope: string;
    status: string;
    duration_ms: number | null;
    created_at: string;
    tables_count: number;
    visuals_count: number;
  }>;
}

export interface EnvSettingItem {
  key: string;
  label: string;
  group: string;
  secret: boolean;
  placeholder: string;
  description: string;
  value: string;
  is_set: boolean;
  masked_preview: string;
  source: string;
}

export interface CustomEnvItem {
  key: string;
  value: string;
  secret: boolean;
  is_set: boolean;
  masked_preview: string;
}

export interface EnvSettingsResponse {
  env_file_path: string;
  env_file_exists: boolean;
  items: EnvSettingItem[];
  custom: CustomEnvItem[];
}

export interface CodeNode {
  id: string;
  label: string;
  pipeline_node_id: string;
  file_path: string;
  function_name: string;
  signature: string;
  description: string;
  source_code: string;
  line_start: number | null;
  called_by: string[];
  calls: string[];
}

export interface CodeGroup {
  id: string;
  label: string;
  children: CodeNode[];
}

export interface BulkInventoryReport {
  file_name: string;
  file_path: string;
  file_size_bytes: number;
  has_datamodel: boolean;
  report_format: string;
  tables_count: number;
  total_rows: number;
  pages_count: number;
  supported_visuals: number;
  unsupported_visuals: number;
  measures_count: number;
  table_names: string[];
}

export interface BulkInventoryResponse {
  reports: BulkInventoryReport[];
  shared_tables: Array<{ table: string; reports: string[] }>;
  errors: Array<{ path: string; error: string }>;
  total_reports: number;
  total_tables: number;
  total_rows: number;
  total_visuals: number;
}

export interface BulkJobRunItem {
  run_id: string;
  pbix_name: string;
  schema: string;
  status: string;
  duration_ms: number | null;
  progress_pct: number;
  dashboard_url?: string | null;
  creation_status?: string | null;
  errors: Array<{ node_id: string; error: string; time: string }>;
}

export interface BulkJob {
  job_id: string;
  catalog: string;
  scope: string;
  publish_dashboard: boolean;
  total: number;
  completed: number;
  failed: number;
  running: number;
  status: string;
  runs: BulkJobRunItem[];
}
