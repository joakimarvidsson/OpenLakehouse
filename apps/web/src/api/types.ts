// Types mirror docs/api-contract.md (v0, M1). The live OpenAPI document is authoritative.

export type Role = "admin" | "engineer" | "analyst" | "viewer";
export type Layer = "bronze" | "silver" | "gold" | "platform" | "sandbox" | "other" | (string & {});

export interface User {
  id: number | string;
  username: string;
  display_name: string | null;
  role: Role;
  disabled: boolean;
  created_at: string;
  /** "local" (password) or "oidc" (single sign-on); older APIs omit it. */
  auth_source?: "local" | "oidc";
  last_login_at?: string | null;
}

export interface LoginResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  user: User;
}

export interface ServiceHealth {
  name: string;
  status: "up" | "down" | (string & {});
  detail: string | null;
  latency_ms: number | null;
}

export interface Health {
  status: "ok" | "degraded" | (string & {});
  services: ServiceHealth[];
}

export type RunStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled" | (string & {});
export type RunTrigger = "manual" | "schedule" | "retry" | "backfill" | (string & {});

export interface RunStep {
  name: string;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  rows_in: number | null;
  rows_out: number | null;
  snapshot_id: number | string | null;
  message: string | null;
}

/** A pipeline whose latest finished run failed (ADR-0072). */
export interface DataSource {
  pipeline: string;
  title: string;
  description: string;
  state: "loaded" | "loading" | "failed" | "not_loaded";
  blocked: string | null;
  terms: string | null;
  run_id: string | null;
  loaded_at: string | null;
  dashboard_template: string | null;
  /** A question that the data answers. */
  example: string | null;
  /** The schedule that would keep the data up to date (ADR-0129). */
  refresh: { name: string; cron: string; timezone: string; params: Record<string, unknown> } | null;
  schedule: { id: string; enabled: boolean; next_run_at: string | null } | null;
}

export interface FailingPipeline {
  pipeline: string;
  environment: string;
  run_id: string;
  error: string | null;
  failed_at: string;
  since: string;
  failed_runs: number;
  explanation: string | null;
}

export interface Run {
  id: string;
  pipeline: string;
  status: RunStatus;
  params: Record<string, unknown>;
  triggered_by: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  error: string | null;
  steps: RunStep[];
  /** Why it failed, as the assistant found out without being asked (ADR-0071); only on a single run. */
  explanation?: { text: string; model: string | null; same_as: string | null; created_at: string } | null;
  // Orchestration fields (optional so older payloads and fixtures still type-check).
  trigger?: RunTrigger;
  /** 1-based attempt number; a run with max_retries=N can have up to N+1 attempts. */
  attempt?: number;
  max_retries?: number;
  /** Id of the previous attempt this run retries. */
  retry_of?: string | null;
  /** Queued run that will not start before this time (a pending automatic retry). */
  not_before?: string | null;
  schedule_id?: string | null;
  backfill_id?: string | null;
  backfill_index?: number | null;
  /** Catalog environment the run wrote to (ADR-0034); "prod" when absent. */
  environment?: string;
  /** Execution backend (ADR-0017): "inprocess" (lite) or "dagster" (full profile). */
  executor?: string | null;
  /** Dagster run id once the run was launched/claimed on Dagster. */
  external_run_id?: string | null;
  /** Link to the run in the Dagster UI. */
  external_url?: string | null;
}

export interface StartRunOptions {
  max_retries?: number;
  retry_delay_s?: number;
  environment?: string;
}

export interface TableFreshness {
  namespace: string;
  table: string;
  layer: Layer;
  last_updated: string | null;
  current_snapshot_id: number | string | null;
  total_records: number | null;
}

export type QueryStatus = "running" | "succeeded" | "failed" | "cancelled" | (string & {});

export interface QueryHistory {
  id: string;
  sql: string;
  status: QueryStatus;
  engine: string;
  elapsed_ms: number | null;
  row_count: number | null;
  error: string | null;
  username: string;
  started_at: string;
}

export interface Alert {
  level: "error" | "warning" | "info" | (string & {});
  message: string;
  at: string;
  link?: string | null;
}

export interface Gpu {
  index: number;
  name: string;
  memory_total: number | null;
  memory_used: number | null;
  utilization: number | null;
}

export interface Worker {
  name: string;
  kind: string;
  status: string;
  running: number | boolean | null;
}

export interface Compute {
  cpu_count: number;
  cpu_percent: number;
  load_avg: number[];
  mem_total: number;
  mem_used: number;
  disk_total: number;
  disk_used: number;
  gpus: Gpu[];
  gpu_note: string | null;
  workers: Worker[];
  queue: { running: number; queued: number };
  limits: { max_concurrent_runs: number; query_timeout_s: number; max_result_rows: number };
}

export interface Overview {
  services: ServiceHealth[];
  recent_runs: Run[];
  tables: TableFreshness[];
  recent_queries: QueryHistory[];
  alerts: Alert[];
  resources: Compute;
}

export type CapabilityStatus = "implemented" | "partial" | "planned" | "unsupported";

export interface Capability {
  area: string;
  feature: string;
  status: CapabilityStatus | (string & {});
  milestone: string | null;
  note: string | null;
}

export interface Project {
  id: number | string;
  name: string;
  description: string | null;
  template: string | null;
  created_by: string | null;
  created_at: string;
}

export interface ProjectTemplate {
  name: string;
  title: string;
  description: string;
}

export interface Namespace {
  name: string;
  layer: Layer;
  properties: Record<string, string>;
  restricted?: boolean;
}

export interface ProjectImport {
  applied: boolean;
  state: string;
  changes: { kind: "model" | "dashboard" | "notebook"; name: string; action: "create" | "update" | "unchanged" | "only_here"; changes: string[] }[];
  ignored: string[];
}

export interface RestrictedSchema {
  name: string;
  reason: string;
  created_by: string;
  created_at: string;
  enforced: boolean;
  people?: string[]; // users it is shared with (ADR-0110)
  groups?: Group[]; // groups it is shared with (ADR-0114)
}

/** A group that the identity provider keeps up to date. */
export interface Group {
  id: string;
  name: string;
  members: number;
}

export interface TableRef {
  namespace: string;
  name: string;
  layer: Layer;
}

export interface Column {
  id: number;
  name: string;
  type: string;
  required: boolean;
  doc: string | null;
}

export interface Snapshot {
  snapshot_id: number | string;
  parent_id: number | string | null;
  timestamp: string;
  operation: string | null;
  summary: Record<string, string>;
}

export interface TableDetail {
  namespace: string;
  name: string;
  layer: Layer;
  location: string;
  format_version: number;
  table_uuid: string;
  schema: Column[];
  partition_spec: { source: string; transform: string; name: string }[];
  sort_order: unknown[];
  properties: Record<string, string>;
  current_snapshot_id: number | string | null;
  snapshots: Snapshot[];
  total_records: number | null;
  total_files: number | null;
  total_size_bytes: number | null;
  last_updated: string | null;
}

/** How a table joins to another one (ADR-0134). `column` is its own; `matches` says how many rows one row finds. */
export interface TableJoin {
  column: string;
  table: string;
  table_column: string;
  matches: "one" | "many";
}

export type Cell = string | number | boolean | null | Record<string, unknown> | unknown[];

export interface ResultSet {
  columns: { name: string; type: string }[];
  rows: Cell[][];
  row_count: number;
}

export interface ExecuteResult extends ResultSet {
  query_id: string;
  engine: string;
  elapsed_ms: number;
  truncated: boolean;
  statement_type: string;
  environment?: string;
}

export interface CatalogEnvironment {
  name: string;
  catalog: string;
  default: boolean;
  /** Minimum role needed to promote a table INTO this environment. */
  promote_requires: Role;
}

export interface PromoteResult {
  table: string;
  from_environment: string;
  to_environment: string;
  source_snapshot_id: string;
  snapshot_id: string | null;
  rows: number;
  created: boolean;
}

export interface ColumnProfile {
  name: string;
  type: string;
  null_count: number | null;
  distinct_approx: number | null;
  min: Cell;
  max: Cell;
  /** The live API returns a string (e.g. "86.5" or a timestamp for dates). */
  mean: number | string | null;
}

export interface TableProfile {
  row_count: number;
  columns: ColumnProfile[];
}

export interface QualityCheck {
  check: string;
  status: "passed" | "failed" | "warning" | (string & {});
  observed: Cell;
  expected: Cell;
  run_id: string | null;
  at: string | null;
}

/** A check whose latest result did not pass (ADR-0066). */
export interface QualityIssue extends QualityCheck {
  namespace: string;
  table: string;
  since: string | null;
  pipeline: string | null;
}

/** Something that reads a table (ADR-0068). `columns` is null when it reads all of them or it is not known. */
export interface TableUse {
  kind: "model" | "dashboard" | "saved_query" | "pipeline" | "metric";
  name: string;
  columns: string[] | null;
  id?: string;
  project?: string | null;
  widget?: string;
  table?: string;
}

/** Another table with one row per key, whose columns a metric can be split by (ADR-0103). */
export interface MetricLookup {
  table: string;
  /** The column of the metric's own table that holds the key. */
  on: string;
  key: string;
  columns: string[];
}

/** What a metric should reach in each period (ADR-0111). */
export interface MetricGoal {
  period: "week" | "month" | "quarter" | "year";
  direction: "at_least" | "at_most";
  value: number;
}

/** Whether the current period will reach it. */
export interface MetricGoalProgress {
  metric: string;
  unit: string;
  period: MetricGoal["period"];
  direction: MetricGoal["direction"];
  goal: number;
  since: string;
  until: string;
  data_until: string | null;
  so_far: number | null;
  expected: number | null;
  low: number | null;
  high: number | null;
  status: "reached" | "on_track" | "close" | "behind" | "missed" | "unknown";
}

/** An aggregate over one table that people and assistants ask for by name (ADR-0096). */
export interface MetricIn {
  name: string;
  description: string;
  table: string;
  expression: string;
  filter: string;
  time_column: string | null;
  dimensions: string[];
  lookups?: MetricLookup[];
  unit: string;
  goal?: MetricGoal | null;
}

export interface Metric extends MetricIn {
  /** Dashboards that show it. */
  dashboards: { id: string; name: string }[];
  created_by: string;
  created_at: string;
  updated_by: string | null;
  updated_at: string | null;
}

export type MetricGrain = "day" | "week" | "month" | "quarter" | "year";

export interface MetricQuery {
  by?: string[];
  grain?: MetricGrain | null;
  since?: string | null;
  until?: string | null;
}

/** What the model makes of a few rows before a run of AI columns (ADR-0098). */
export interface AiColumnsPreview {
  fields: string[];
  rows: { key: unknown; input: Record<string, unknown>; output: Record<string, string | null> }[];
}

/** Rows of a table that are closest to a question in meaning (ADR-0099). */
export interface RowSearch {
  table: string;
  key: string;
  columns: string[];
  rows: Cell[][];
}

export interface MetricSuggestions {
  metrics: MetricIn[];
  rejected: { name: string; reason: string }[];
  model: string;
}

/** A limit on a metric that is checked on a schedule (ADR-0097). Only its owner sees it. */
export interface MetricUsual {
  low: number;
  high: number;
  periods: number;
}

export type NotifyKind = "webhook" | "slack" | "ntfy" | "email";
export type NotifyEvent = "run_failed" | "alert" | "answer";

/** Where people are told about failed runs and alerts outside the platform. The address itself is never returned. */
export interface NotifyTarget {
  id: string;
  name: string;
  kind: NotifyKind;
  shown: string;
  events: NotifyEvent[];
  enabled: boolean;
  last_sent_at: string | null;
  last_error: string | null;
  created_by: string;
  created_at: string;
}

export interface NotifyTargetIn {
  name: string;
  kind: NotifyKind;
  events: NotifyEvent[];
  url?: string;
  secret?: string;
  email?: { host: string; port: number; security: "starttls" | "tls"; username: string | null; sender: string; to: string[] };
}

export interface MetricAlertIn {
  metric: string;
  /** `unusual`: how far it is from its own history, in times the usual spread (ADR-0107). */
  measure: "value" | "change_pct" | "unusual";
  period: MetricGrain | null;
  op: "above" | "below";
  threshold: number;
  filters?: { column: string; op: string; value: unknown }[];
  cron: string;
  timezone: string;
}

export interface MetricAlert extends MetricAlertIn {
  id: string;
  filters: { column: string; op: string; value: unknown }[];
  unit: string;
  enabled: boolean;
  /** Also told outside the platform, where an admin set that up (ADR-0202). */
  tell?: boolean;
  next_check_at: string | null;
  checked_at: string | null;
  state: "ok" | "alert" | "no_data" | "error" | null;
  state_since: string | null;
  value: number | null;
  /** What the limit was compared with: the value, its change in percent, or its distance from what is usual. */
  compared: number | null;
  /** For `unusual`: the usual range, and how many earlier periods it comes from. */
  usual?: MetricUsual | null;
  /** The groups that made the difference since the period before, when it reached its limit (ADR-0105). */
  why?: { by: string; change: number; change_pct: number | null; rows: MetricGroupChange[] } | null;
  error: string | null;
}

/** What a dashboard widget shows of a metric. */
export interface WidgetMetric extends MetricQuery {
  name: string;
}

export type MetricReviewPeriod = Exclude<MetricGrain, "year">;

/** How all metrics did in the last complete period, the unusual ones first (ADR-0108). */
export interface MetricReviewResult {
  period: MetricReviewPeriod;
  since: string;
  until: string;
  before: string;
  metrics: {
    metric: string;
    unit: string;
    error?: string;
    value?: number | null;
    before?: number | null;
    change_pct?: number | null;
    usual?: MetricUsual | null;
    unusual?: boolean;
  }[];
  goals?: MetricGoalProgress[];
  without_time: string[];
  left_out: number;
}

/** What a metric will probably be next, from its own past (ADR-0109). */
export interface MetricForecastResult {
  metric: string;
  unit: string;
  period: MetricReviewPeriod;
  history: [string, number][];
  forecast: { since: string; until: string; value: number; low: number; high: number; current: boolean }[];
  total: number | null;
  method: string;
  off_by_pct: number | null;
  late: boolean;
}

/** What comes next in the rows of a query (ADR-0165). */
export interface SeriesForecastResult {
  date: string;
  value: string;
  period: string;
  history: [string, number][];
  forecast: { date: string; when: string; value: number; low: number; high: number }[];
  method: string;
  off_by_pct: number | null;
  maybe_incomplete: string | null;
}

export interface MetricChangeQuery {
  period?: MetricGrain;
  since?: string;
  until?: string;
  compare?: "before" | "year_before";
}

export interface MetricGroupChange {
  value: unknown;
  before: number | null;
  after: number | null;
  change: number | null;
  change_pct: number | null;
}

/** Which groups made a metric change from one period to another (ADR-0104). `until` is the day after the last. */
export interface MetricChangeResult {
  metric: string;
  unit: string;
  before: { since: string; until: string; value: number | null };
  after: { since: string; until: string; value: number | null };
  change: number | null;
  change_pct: number | null;
  adds_up: boolean;
  dimensions: { by: string; groups: number; rows: MetricGroupChange[]; others?: number }[];
  summary: string;
}

export interface MetricResult extends ResultSet {
  metric: string;
  unit: string;
  sql: string;
  truncated?: boolean;
}

export interface TableUsage {
  table: string;
  exists: boolean;
  used_by: TableUse[];
}

export interface LineageNode {
  id: string;
  label: string;
  kind: "table" | "source" | "step" | (string & {});
  layer?: Layer | null;
}

export interface LineageEdge {
  source: string;
  target: string;
  pipeline: string | null;
  run_id: string | null;
}

export interface LineageGraph {
  nodes: LineageNode[];
  edges: LineageEdge[];
}

export interface TableAccess {
  enforced_by: string;
  /** Polaris principal used for the caller's own requests (ADR-0035). */
  principal?: string;
  principal_role?: string;
  grants: { role: string; privileges: string[]; platform_roles?: string[]; scope?: string | null }[];
  note: string | null;
}

export interface SearchHit {
  kind: "table" | "column" | "namespace" | (string & {});
  namespace: string;
  table?: string | null;
  column?: string | null;
  type?: string | null;
}

/** A table found by meaning (ADR-0049). */
export interface SemanticHit {
  namespace: string;
  table: string;
  comment: string;
  score: number;
}

export interface Engine {
  name: string;
  available: boolean;
  description: string | null;
  /** Deployment has the engine (full profile); `available` also needs it to be reachable. */
  configured?: boolean;
  version?: string | null;
  error?: string | null;
  default?: boolean;
  dialect?: string;
  catalogs?: string[];
  /** Whether the current user's statements may write through this engine. */
  writes?: boolean;
}

export interface SavedQuery {
  id: number | string;
  name: string;
  sql: string;
  description: string | null;
  created_by: string | null;
  created_at: string;
  /** The question it answers, once an engineer confirmed that (ADR-0113). */
  question?: string | null;
  checked_by?: string | null;
  checked_at?: string | null;
}

export interface SqlSchema {
  catalog: string;
  tables: { namespace: string; table: string; columns: { name: string; type: string }[] }[];
}

export interface PipelineStep {
  name: string;
  description: string | null;
  inputs: string[];
  outputs: string[];
}

export interface PipelineParam {
  name: string;
  type: string;
  default: unknown;
  description: string | null;
}

export interface Pipeline {
  name: string;
  title: string;
  description: string | null;
  domain: string | null;
  steps: PipelineStep[];
  params: PipelineParam[];
  last_run: Run | null;
}

export interface RunLog {
  seq: number;
  at: string;
  level: string;
  step: string | null;
  message: string;
}

export interface AuditEntry {
  id: number | string;
  at: string;
  username: string | null;
  action: string;
  resource: string | null;
  outcome: "allowed" | "denied" | "error" | (string & {});
  detail: string | null;
}

export interface Schedule {
  id: string;
  name: string;
  pipeline: string;
  /** "cron" fires on the cron expression; "table" fires when a watched table gets a new snapshot (ADR-0027);
   * "file" runs once per new file matching watch_path in the landing zone (ADR-0031). */
  trigger_type?: "cron" | "table" | "file";
  cron: string;
  watch_tables?: string[];
  watch_path?: string | null;
  pending_files?: number;
  last_checked_at?: string | null;
  timezone: string;
  params: Record<string, unknown>;
  enabled: boolean;
  max_retries: number;
  retry_delay_s: number;
  next_run_at: string | null;
  last_run_id: string | null;
  last_run_status: RunStatus | null;
  last_fired_at: string | null;
  skipped_count: number;
  created_by: string;
  created_at: string;
  environment?: string;
}

export interface ScheduleIn {
  name: string;
  pipeline: string;
  cron?: string;
  watch_tables?: string[];
  watch_path?: string;
  timezone?: string;
  params?: Record<string, unknown>;
  enabled?: boolean;
  max_retries?: number;
  retry_delay_s?: number;
  environment?: string;
}

export type SchedulePatch = Partial<Pick<Schedule, "cron" | "timezone" | "params" | "enabled" | "max_retries" | "retry_delay_s">>;

export type BackfillStatus = "running" | "succeeded" | "failed" | "cancelled" | (string & {});
export type BackfillUnit = "day" | "week" | "month";

export interface Backfill {
  id: string;
  pipeline: string;
  status: BackfillStatus;
  start_param: string;
  end_param: string;
  /** [start, end] date pairs (YYYY-MM-DD), one per window/run. */
  windows: [string, string][];
  params: Record<string, unknown>;
  max_retries: number;
  completed: number;
  total: number;
  error: string | null;
  created_by: string;
  created_at: string;
  finished_at: string | null;
  /** Only populated by GET /backfills/{id}. */
  runs: Run[];
}

export interface BackfillIn {
  pipeline: string;
  start: string;
  end: string;
  unit?: BackfillUnit;
  size?: number;
  start_param?: string;
  end_param?: string;
  params?: Record<string, unknown>;
  max_retries?: number;
  retry_delay_s?: number;
}

export interface IntegrationStatus {
  configured: boolean;
  reachable: boolean | null;
  url: string | null;
  error: string | null;
  version?: string | null;
}

export interface OrchestrationStatus {
  /** "inprocess" (lite) or "dagster" (full profile). */
  executor: string;
  dagster?: IntegrationStatus;
  lineage_export?: { configured: boolean; endpoint: string | null; marquez: IntegrationStatus };
  last_reconcile_error?: string | null;
  scheduler_alive: boolean;
  last_tick: string | null;
  last_error: string | null;
  active_runs: unknown[];
  runs_by_status: Record<string, number>;
  schedules_enabled: number;
  backfills_running: number;
}

export type ConnectionKind = "postgres" | "mysql" | "http" | "s3";

/** A registered external source. The secret is write-only: responses only carry `has_secret`. */
export interface Connection {
  id: string;
  name: string;
  kind: ConnectionKind;
  description: string;
  config: Record<string, unknown>;
  has_secret: boolean;
  created_by: string;
  created_at: string;
  updated_at: string;
}

export interface ConnectionIn {
  name: string;
  kind: ConnectionKind;
  description?: string;
  config: Record<string, unknown>;
  secret?: string;
}

export interface ConnectionPatch {
  description?: string;
  config?: Record<string, unknown>;
  secret?: string;
  clear_secret?: boolean;
}

export interface ConnectionTestResult {
  ok: boolean;
  message: string;
  elapsed_ms: number;
}

export interface LandingFile {
  path: string;
  size: number;
  modified: string | null;
}

export interface LandingUpload {
  path: string;
  size: number;
}

// ---------------------------------------------------------------- notebooks (ADR-0019)

export interface NotebookFile {
  project: string;
  project_dir: string;
  name: string;
  file: string;
  size: number;
  modified: number;
}

export interface NotebookDetail extends NotebookFile {
  source: string;
}

export interface NotebookTemplate {
  name: string;
  title: string;
  description: string;
}

export interface NotebookSession {
  project: string;
  name: string;
  path: string;
  url: string | null;
  port: number;
  expires_in: number;
}

export interface NotebookOutput {
  type: string;
  kind?: string;
  mimetype?: string;
  data?: string;
  rows?: number;
  columns?: string[];
  mark?: string;
}

export interface NotebookRunResult {
  project: string;
  name: string;
  user: string;
  ok: boolean;
  error: string | null;
  traceback?: string | null;
  outputs: NotebookOutput[];
  values: Record<string, unknown>;
  elapsed_ms: number;
  log?: string;
}

export interface NotebookServerStatus {
  configured: boolean;
  reachable: boolean | null;
  error: string | null;
  public_url: string | null;
  public_port: number;
  can_edit: boolean;
}

// ------------------------------------------------------------------ dashboards (ADR-0020)

export type ChartType = "table" | "bar" | "line" | "area" | "scatter" | "map" | "kpi";
export type ChartAggregation = "none" | "sum" | "avg" | "min" | "max" | "count";

export interface ChartSpec {
  type: ChartType;
  x?: string | null;
  y: string[];
  series?: string | null;
  aggregation: ChartAggregation;
  stacked?: boolean;
  /** What a map shows (ADR-0142, ADR-0145, ADR-0192). Countries when it says nothing. */
  places?: "countries" | "us_states" | "us_counties" | "points" | null;
  /** Where the two colours of a map meet, such as 100 for "% of normal". Zero when it says nothing. */
  middle?: number | null;
}

export interface WidgetPosition {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface DashboardParam {
  name: string;
  type: "string" | "number" | "integer" | "date" | "boolean";
  label?: string;
  default?: string | number | boolean | null;
  options?: (string | number)[] | null;
}

export interface DashboardWidget {
  id: string;
  title: string;
  saved_query_id: string | null;
  saved_query_name?: string | null;
  sql: string | null;
  metric?: WidgetMetric | null;
  engine: "duckdb" | "trino";
  chart: ChartSpec;
  position: WidgetPosition;
  updated_at?: string;
}

export interface DashboardSummary {
  id: string;
  name: string;
  project: string | null;
  description: string;
  template: string | null;
  widget_count: number;
  created_by: string;
  created_at: string;
  updated_at: string;
  last_refreshed_at: string | null;
  refresh_cron: string | null;
  can_edit: boolean;
}

export interface Dashboard extends DashboardSummary {
  layout: Record<string, unknown>;
  parameters: DashboardParam[];
  cache_ttl_s: number | null;
  refresh_timezone: string;
  next_refresh_at: string | null;
  last_refresh_error: string | null;
  widgets: DashboardWidget[];
}

export interface WidgetIn {
  title: string;
  sql?: string | null;
  saved_query_id?: string | null;
  metric?: WidgetMetric | null;
  engine?: "duckdb" | "trino";
  chart: Partial<ChartSpec> & { type: ChartType };
  position?: WidgetPosition;
}

export interface WidgetResult {
  widget_id: string;
  status: "ok" | "error" | "rejected";
  columns: { name: string; type: string }[];
  rows: Cell[][];
  row_count: number;
  truncated: boolean;
  error: string | null;
  elapsed_ms: number | null;
  refreshed_at: string;
  refreshed_by: string;
  refreshed_role: string;
  cached: boolean;
  expires_at: string | null;
}

export interface DashboardResults {
  dashboard_id: string;
  params: Record<string, unknown>;
  last_refreshed_at: string | null;
  results: Record<string, WidgetResult>;
}

export interface DashboardTemplate {
  name: string;
  title: string;
  description: string;
  widgets: number;
}

// ------------------------------------------------------------------ table maintenance (ADR-0021)

export interface MaintenanceEntry {
  operation: string;
  dry_run: boolean;
  status: string;
  run_id: string | null;
  at: string;
  detail: Record<string, unknown>;
}

export interface TableMaintenance {
  table: string;
  snapshot_count: number;
  oldest_snapshot_ms: number | null;
  data_files: number;
  delete_files: number;
  total_size_bytes: number;
  avg_file_size_bytes: number;
  records: number;
  refs: { name: string; snapshot_id: string; type: string }[];
  metadata_log_entries: number;
  last_maintenance: MaintenanceEntry | null;
  history: MaintenanceEntry[];
  orphan_min_age_s: number;
  pipeline: string;
  can_run: boolean;
}

// --- machine learning (ADR-0022) -----------------------------------------------------------------------------
export interface MlStatus {
  configured: boolean;
  reachable: boolean | null;
  version: string | null;
  error: string | null;
  ui_path: string;
  public_url: string | null;
  public_port: number;
  can_promote: boolean;
  /** What training can use (ADR-0040); absent from older API versions. */
  compute?: { torch: string | null; cuda_available: boolean; cuda_version: string | null; devices: string[] };
}

export interface MlDataset {
  name: string | null;
  digest: string | null;
  source_type: string | null;
  source: string | null;
  context: string | null;
}

export interface MlRun {
  run_id: string;
  run_name: string | null;
  experiment_id: string;
  status: string | null;
  start_time: number | null;
  end_time: number | null;
  metrics: Record<string, number | null>;
  params: Record<string, string>;
  tags: Record<string, string>;
  datasets: MlDataset[];
}

export interface MlModelVersion {
  version: number;
  aliases: string[];
  status: string | null;
  run_id: string | null;
  created_at: number | null;
  description: string | null;
  tags: Record<string, string>;
  metrics: Record<string, number | null>;
  params: Record<string, string>;
  experiment_id: string | null;
}

export interface MlModel {
  name: string;
  description: string | null;
  created_at: number | null;
  updated_at: number | null;
  aliases: Record<string, string>;
  tags: Record<string, string>;
  versions: MlModelVersion[];
}

export interface MlPredictIn {
  version?: number;
  alias?: string;
  instances?: Record<string, number | string | null>[];
  lookup?: { entities: string[]; as_of?: string };
}

export interface MlPrediction {
  version: number;
  alias: string | null;
  run_id: string;
  /** "classification": the prediction is the probability of yes (ADR-0173). */
  task?: string;
  features: string[];
  feature_table: string | null;
  predictions: (Record<string, string | number | null> & { prediction: number })[];
  inference_ms: number;
}

/** What a model reads, for a form about one case (ADR-0180). */
export interface MlInput {
  name: string;
  kind: "number" | "text" | "yes_no";
  values?: string[];
  low?: number;
  typical?: number;
  high?: number;
}

export interface MlInputs {
  model: string;
  version: number;
  predicts: string;
  yes_no: boolean;
  how_good: string;
  inputs: MlInput[];
}

export interface MlAnswer {
  model: string;
  version: number;
  predicts: string;
  /** The answer is a chance: of yes, or of the most likely label. */
  yes_no: boolean;
  /** For a model that chooses one of several labels: the most likely one, and the chance of each (ADR-0183). */
  label?: string | null;
  chances?: { label: string; chance: number }[];
  answer: number;
  usual: number;
  /** Where the answer lies depending on what was not given; null when all is known. */
  low: number | null;
  high: number | null;
  effects: { input: string; value: string; change: number }[];
  not_given: string[];
  how_good: string;
  notes: string[];
  summary: string;
}

export interface MlCompare {
  runs: MlRun[];
  metrics: string[];
  params: string[];
  differing_params: string[];
}

export interface MlPromoteResult {
  name: string;
  alias: string;
  version: number;
  previous_version: string | null;
}

export interface MlUiSession {
  path: string;
  url: string | null;
  port: number;
  expires_in: number;
  can_write: boolean;
}

/** Service accounts and API tokens (ADR-0024). */
export interface ServiceAccount {
  id: string;
  name: string;
  description: string;
  owner: string;
  created_at: string;
  disabled: boolean;
}

export interface ApiToken {
  id: string;
  name: string;
  role: Role;
  service_account: string;
  service_account_id: string;
  created_by: string;
  created_at: string;
  expires_at: string | null;
  revoked_at: string | null;
  last_used_at: string | null;
  status: string;
}

/** Only the create response carries the secret; it is never returned again. */
export interface ApiTokenCreated extends ApiToken {
  token: string;
}

/** A data test on a SQL model (ADR-0026). */
export interface SqlModelTest {
  type: "not_null" | "unique" | "accepted_values" | "min_rows" | "expression";
  column?: string;
  values?: (string | number | boolean)[];
  min_rows?: number;
  expression?: string;
  warn_only?: boolean;
}

export interface SqlModel {
  id: string;
  project: string;
  name: string;
  namespace: string;
  table: string;
  sql: string;
  description: string;
  tests: SqlModelTest[];
  materialization: "table" | "incremental";
  unique_key: string[];
  depends_on: string[];
  created_by: string;
  created_at: string;
  updated_by: string | null;
  updated_at: string | null;
}

/** What a SQL model or dashboard was before a change (ADR-0084). */
export interface AssetVersion {
  id: string;
  action: "update" | "delete" | "restore" | "edit";
  changed_by: string;
  changed_at: string;
  /** What the change did, in a few words for each part. */
  changes: string[];
  written_by: string;
  written_at: string;
  content: { sql?: string; source?: string; [field: string]: unknown };
}

/** A deleted SQL model, dashboard or notebook that can be restored. Dashboards have an id. */
export interface DeletedAsset {
  id?: string;
  name: string;
  version_id: string;
  deleted_by: string;
  deleted_at: string;
}

export interface SqlModelGraph {
  project: string;
  order: string[];
  models: { name: string; table: string; depends_on: string[]; sources: string[]; compiled_sql: string; tests: string[] }[];
}

export interface SqlModelPreview extends ResultSet {
  compiled_sql: string;
  truncated: boolean;
  elapsed_ms: number;
}

/** Workspace assistant (ADR-0030): suggestions only; the server never executes them. */
export interface AssistantStatus {
  configured: boolean;
  model: string | null;
  endpoint_host: string | null;
  /** The provider chain (ADR-0044), tried in order: local first, then opted-in free cloud tiers. */
  providers?: { name: string; host: string | null; model: string; local: boolean }[];
  executes_sql: false;
  sends: string;
  /** What the agent sends: it reads rows, unlike the helpers in the SQL editor (ADR-0255). */
  agent_sends?: string;
}

export interface AssistantSql {
  sql: string;
  explanation: string;
  valid: boolean;
  error: string | null;
  tables: string[];
  engine: string;
  model: string;
  /** Which provider answered: "local" or a cloud fallback such as "openrouter". */
  provider?: string;
  attempts: number;
}

/** Workspace agent (ADR-0045): one turn; tools ran read-only as the user, changes come back as proposals. */
export interface AgentMessage {
  role: "user" | "assistant";
  content: string;
}

export type AgentProposal =
  | { kind: "query"; title: string; sql: string }
  | { kind: "pipeline_run"; pipeline: string; params: Record<string, unknown>; reason: string }
  | { kind: "memory"; note: string }
  | { kind: "model"; project: string; name: string; sql: string; description: string }
  | {
      kind: "model_edit";
      project: string;
      name: string;
      sql: string;
      base_sql: string;
      summary: string;
      removed_columns: string[];
      broken_tests: SqlModelTest[];
      /** Missing in conversations saved before ADR-0068. */
      used_by?: TableUse[];
    }
  | {
      kind: "widget";
      dashboard_id: string;
      dashboard: string;
      widget_id: string | null;
      title: string;
      sql: string;
      chart: ChartSpec;
      position: WidgetPosition | null;
      base: { title: string; sql: string; chart: ChartSpec; updated_at: string } | null;
    }
  | {
      kind: "schedule";
      name: string;
      pipeline: string;
      cron: string;
      timezone: string;
      params: Record<string, unknown>;
      next_run_at: string | null;
      /** Runs once per new file that matches, instead of at a time (ADR-0102). */
      watch_path?: string;
    }
  /** Without a time zone the user did not name one: use the browser's. */
  | { kind: "question_schedule"; question: string; cron: string; timezone: string | null }
  | {
      kind: "metric_alert";
      alert: Omit<MetricAlertIn, "timezone"> & { timezone: string | null; filters: MetricAlert["filters"] };
      /** What it says now, and whether that is past the limit. */
      value: number | null;
      compared: number | null;
      usual?: MetricUsual | null;
      reached: boolean;
    }
  | { kind: "model_tests"; project: string; model: string; tests: SqlModelTest[] }
  | { kind: "metric"; metric: MetricIn; before: MetricIn | null; dashboards: string[] }
  | {
      kind: "table_docs";
      namespace: string;
      table: string;
      comment: string | null;
      columns: Record<string, string>;
      /** Current text of what changes, by column; "" is the table itself. */
      base: Record<string, string>;
    }
  | {
      kind: "notebook";
      project: string;
      name: string;
      title: string;
      steps: { title: string; text: string; sql: string; chart: ChartSpec }[];
      source: string;
    }
  | { kind: "dashboard"; name: string; description: string; widgets: (WidgetIn & { sql: string })[] };

/** A note the user saved for the workspace agent (ADR-0057). */
export interface AgentMemory {
  id: string;
  note: string;
  created_at: string;
}

/** A question the assistant answers on a schedule (ADR-0069). Its answers go to one saved conversation. */
export interface AgentTask {
  id: string;
  question: string;
  cron: string;
  timezone: string;
  enabled: boolean;
  next_run_at: string | null;
  last_run_at: string | null;
  last_error: string | null;
  conversation_id: string | null;
  /** Its answers are told outside the platform, without their text. */
  tell?: boolean;
  /** The start of the newest answer; only in the list. */
  last_answer?: string | null;
}

export interface AgentTurn {
  answer: string;
  steps: { tool: string; arguments: Record<string, unknown>; ok: boolean }[];
  proposals: AgentProposal[];
  model: string | null;
  provider: string | null;
  /** Numbers in the answer that no tool returned (ADR-0067). */
  unverified?: string[];
  /** Checked queries that were run exactly as they are (ADR-0113). */
  checked?: { id: string; name: string; question: string; checked_by: string }[];
  executes: false;
  conversation_id?: string | null;
}

export type AgentStep = AgentTurn["steps"][number];

export interface ConversationSummary {
  id: string;
  title: string;
  updated_at: string;
  messages: number;
}

/** A saved conversation (ADR-0047): assistant messages carry the turn's steps, proposals and model. */
export interface Conversation {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  messages: (AgentMessage & Partial<Pick<AgentTurn, "steps" | "proposals" | "model" | "provider" | "unverified" | "checked">>)[];
}

export interface TableDocsDraft {
  table: string;
  environment: string;
  comment: { current: string; suggested: string };
  columns: { name: string; type: string; current: string; suggested: string }[];
  model: string;
  provider: string;
  writes: false;
}

export interface ModelTestSuggestions {
  tests: SqlModelTest[];
  rejected: { test: unknown; reason: string }[];
  output_columns: string[] | null;
  model: string;
  provider: string;
  writes: false;
}

/** The value of `to_column` is computed from `from_column` (ADR-0095); null when only the table is known. */
export interface ColumnEdge {
  from_table: string;
  from_column: string | null;
  to_table: string;
  to_column: string;
  model?: string;
  project?: string;
  expression?: string;
  pipeline?: string;
}

export interface ColumnLineage {
  table: string;
  column: string;
  upstream: ColumnEdge[];
  downstream: ColumnEdge[];
  unread_models: string[];
}

/** One change to the columns of a table (ADR-0094). */
export type ColumnChange =
  | { op: "add"; name: string; type: string; doc?: string }
  | { op: "rename"; name: string; to: string }
  | { op: "widen"; name: string; type: string }
  | { op: "drop"; name: string };

export interface ColumnHistory {
  schema_id: number;
  types: string[];
  built_by_model: boolean;
  earlier: { schema_id: number; going_back: string[]; blocked: string | null }[];
}

export interface ColumnEffect {
  used_by: TableUse[];
  written_by: string[];
}

export interface TableDocsIn {
  comment?: string | null;
  columns: Record<string, string>;
  /** Refuse the change when one of these descriptions is no longer the current text (ADR-0065). */
  expected?: Record<string, string>;
}

export interface AssistantExplanation {
  explanation: string;
  model: string;
  provider?: string;
}

/** A feature view (ADR-0033): named features of one table, keyed by entity and event time. */
export interface FeatureView {
  id: string;
  name: string;
  description: string;
  source_table: string;
  entity_column: string;
  time_column: string;
  features: string[];
  availability_lag_s: number;
  ttl_s: number | null;
  created_by: string;
  created_at: string;
  updated_by: string | null;
  updated_at: string | null;
  /** The newest values of each entity are in the online store (ADR-0258). */
  online?: { entities: number; published_at: string; snapshot_id: number } | null;
}

export interface FeatureViewIn {
  name: string;
  description?: string;
  source_table: string;
  entity_column: string;
  time_column: string;
  features: string[];
  availability_lag_s: number;
  ttl_s?: number | null;
}

export interface TrainingSet {
  name: string;
  table: string;
  definition: { spine_table: string; labels: string[]; views: { name: string }[] };
  snapshot_id: number | null;
  built_at: string | null;
  rows: number | null;
}

/** OAuth for MCP clients (ADR-0051): an authorization request as the consent page shows it. */
export interface OAuthClientView {
  client_id: string;
  client_name: string;
  /** "metadata": the client id is a verified HTTPS URL; "registered": self-registered, name unverified. */
  kind: "metadata" | "registered";
  client_host: string;
  redirect_uri: string;
  redirect_host: string;
  scope: string;
  resource: string;
}

export interface OAuthAuthorizeCheck {
  request: OAuthClientView | null;
  error_redirect: string | null;
}

/** A change a connected app asked for through an MCP write tool (ADR-0052). */
export interface ActionRequest {
  id: string;
  kind: "pipeline_run" | "table_docs" | "schedule" | "model_tests" | "sql_model" | "model_edit" | "dashboard" | "project_files" | "table_columns" | "metric";
  client: string;
  requester: string;
  payload: Record<string, unknown>;
  reason: string;
  status: "pending" | "approved" | "rejected" | "failed" | "expired";
  created_at: string;
  expires_at: string;
  decided_at: string | null;
  result: Record<string, unknown> | null;
}

/** "Always allow" rule (ADR-0056): this exact pipeline run from this app connection is approved at once. */
export interface ActionRule {
  id: string;
  grant_id: string;
  client: string;
  kind: "pipeline_run";
  match: { pipeline: string; params: Record<string, unknown> };
  created_at: string;
  uses: number;
  last_used_at: string | null;
}

/** The newest value of a number that people follow, and what stands out about it (ADR-0160). */
export interface NewsItem {
  pipeline: string;
  title: string;
  shown: string;
  unit: string;
  when: string;
  change: number;
  change_shown: string;
  year_before_shown: string | null;
  notes: string[];
  score: number;
  table: string;
  recent: number[];
}

/** An app the user connected to the MCP server (Settings > Connected apps). */
export interface OAuthGrant {
  id: string;
  client_id: string;
  client_name: string;
  scope: string;
  created_at: string;
  last_used_at: string | null;
}
