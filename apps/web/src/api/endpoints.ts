import { envQuery } from "../lib/environment";
import { download, downloadFile, request, streamRequest, type ServerEvent } from "./client";
import type {
  Cell,
  SeriesForecastResult,
  ApiToken,
  ActionRequest,
  ActionRule,
  AgentMemory,
  AgentTask,
  OAuthAuthorizeCheck,
  OAuthGrant,
  AgentMessage,
  AgentTurn,
  Conversation,
  ConversationSummary,
  AssistantExplanation,
  AssistantSql,
  AssistantStatus,
  ApiTokenCreated,
  AuditEntry,
  Backfill,
  BackfillIn,
  CatalogEnvironment,
  Capability,
  Compute,
  Connection,
  ConnectionIn,
  AssetVersion,
  Dashboard,
  DashboardParam,
  DashboardResults,
  DashboardSummary,
  DataSource,
  DashboardTemplate,
  DeletedAsset,
  WidgetIn,
  TableMaintenance,
  ConnectionPatch,
  ConnectionTestResult,
  Engine,
  ExecuteResult,
  FeatureView,
  FeatureViewIn,
  Health,
  LandingFile,
  LandingUpload,
  LineageGraph,
  TableUsage,
  LoginResponse,
  MlCompare,
  MlModel,
  MlAnswer,
  MlInputs,
  MlPredictIn,
  MlPrediction,
  MlPromoteResult,
  MlStatus,
  MlUiSession,
  Metric,
  MetricAlert,
  MetricAlertIn,
  NotifyTarget,
  NotifyTargetIn,
  MetricChangeQuery,
  MetricChangeResult,
  MetricIn,
  MetricQuery,
  MetricResult,
  MetricForecastResult,
  MetricGoalProgress,
  MetricReviewPeriod,
  MetricReviewResult,
  MetricSuggestions,
  AiColumnsPreview,
  RowSearch,
  NotebookDetail,
  NotebookFile,
  NotebookRunResult,
  NotebookServerStatus,
  NotebookSession,
  NotebookTemplate,
  SqlModel,
  SqlModelGraph,
  SqlModelPreview,
  SqlModelTest,
  Namespace,
  OrchestrationStatus,
  Overview,
  Pipeline,
  ServiceAccount,
  Project,
  ProjectImport,
  Group,
  RestrictedSchema,
  ProjectTemplate,
  QualityCheck,
  FailingPipeline,
  NewsItem,
  QualityIssue,
  QueryHistory,
  ResultSet,
  Role,
  Run,
  RunLog,
  SavedQuery,
  Schedule,
  ScheduleIn,
  SchedulePatch,
  SearchHit,
  SqlSchema,
  StartRunOptions,
  TableAccess,
  TableDetail,
  TableJoin,
  TableDocsDraft,
  SemanticHit,
  ModelTestSuggestions,
  TableDocsIn,
  ColumnChange,
  ColumnEffect,
  ColumnHistory,
  ColumnLineage,
  TableProfile,
  TableRef,
  TrainingSet,
  User,
  PromoteResult,
} from "./types";

const enc = encodeURIComponent;
const tablePath = (ns: string, table: string) => `/catalog/tables/${enc(ns)}/${enc(table)}`;

export const api = {
  login: (username: string, password: string) =>
    request<LoginResponse>("/auth/login", { method: "POST", body: { username, password }, anonymous: true }),
  me: () => request<User>("/auth/me"),
  /** Sign out everywhere (ADR-0039); for single sign-on users, also where to end the provider session. */
  logout: () => request<{ end_session_url: string | null }>("/auth/logout", { method: "POST" }),
  ssoConfig: () => request<{ enabled: boolean; name: string | null }>("/auth/oidc/config", { anonymous: true }),

  health: () => request<Health>("/health"),
  overview: () => request<Overview>("/overview"),
  compute: () => request<Compute>("/compute"),
  capabilities: () => request<Capability[]>("/capabilities"),

  projects: () => request<Project[]>("/projects"),
  projectTemplates: () => request<ProjectTemplate[]>("/projects/templates"),
  createProject: (body: { name: string; description?: string; template?: string }) =>
    request<Project>("/projects", { method: "POST", body }),
  deleteProject: (id: Project["id"]) => request<void>(`/projects/${enc(String(id))}`, { method: "DELETE" }),

  environments: () => request<CatalogEnvironment[]>("/catalog/environments"),
  promote: (body: { namespace: string; table: string; from_environment: string; to_environment: string }) =>
    request<PromoteResult>("/catalog/promote", { method: "POST", body }),
  namespaces: (env?: string) => request<Namespace[]>("/catalog/namespaces", { query: { environment: envQuery(env) } }),
  createNamespace: (body: { name: string; properties?: Record<string, string> }, env?: string) =>
    request<Namespace>("/catalog/namespaces", { method: "POST", body, query: { environment: envQuery(env) } }),
  restrictedSchemas: () => request<RestrictedSchema[]>("/catalog/restricted-schemas"),
  restrictSchema: (ns: string, reason: string) =>
    request<RestrictedSchema[]>(`/catalog/restricted-schemas/${enc(ns)}`, { method: "PUT", body: { reason } }),
  unrestrictSchema: (ns: string) => request<RestrictedSchema[]>(`/catalog/restricted-schemas/${enc(ns)}`, { method: "DELETE" }),
  shareSchema: (ns: string, username: string) =>
    request<RestrictedSchema[]>(`/catalog/restricted-schemas/${enc(ns)}/people/${enc(username)}`, { method: "PUT" }),
  unshareSchema: (ns: string, username: string) =>
    request<RestrictedSchema[]>(`/catalog/restricted-schemas/${enc(ns)}/people/${enc(username)}`, { method: "DELETE" }),
  groups: () => request<Group[]>("/catalog/groups"),
  shareSchemaWithGroup: (ns: string, id: string) =>
    request<RestrictedSchema[]>(`/catalog/restricted-schemas/${enc(ns)}/groups/${enc(id)}`, { method: "PUT" }),
  unshareSchemaWithGroup: (ns: string, id: string) =>
    request<RestrictedSchema[]>(`/catalog/restricted-schemas/${enc(ns)}/groups/${enc(id)}`, { method: "DELETE" }),
  tables: (ns: string, env?: string) =>
    request<TableRef[]>(`/catalog/namespaces/${enc(ns)}/tables`, { query: { environment: envQuery(env) } }),
  table: (ns: string, table: string, env?: string) =>
    request<TableDetail>(tablePath(ns, table), { query: { environment: envQuery(env) } }),
  preview: (ns: string, table: string, snapshotId?: string | null, limit = 100, env?: string) =>
    request<ResultSet>(`${tablePath(ns, table)}/preview`, {
      query: { limit, snapshot_id: snapshotId, environment: envQuery(env) },
    }),
  profile: (ns: string, table: string, env?: string) =>
    request<TableProfile>(`${tablePath(ns, table)}/profile`, { query: { environment: envQuery(env) } }),
  news: () => request<NewsItem[]>("/pipelines/news", { query: { limit: 50 } }),
  qualityIssues: () => request<QualityIssue[]>("/catalog/quality-issues"),
  quality: (ns: string, table: string, env?: string) =>
    request<QualityCheck[]>(`${tablePath(ns, table)}/quality`, { query: { environment: envQuery(env) } }),
  tableJoins: (ns: string, table: string, env?: string) =>
    request<TableJoin[]>(`${tablePath(ns, table)}/joins`, { query: { environment: envQuery(env) } }),
  tableUsage: (ns: string, table: string) => request<TableUsage>(`${tablePath(ns, table)}/usage`),
  tableLineage: (ns: string, table: string, env?: string) =>
    request<LineageGraph>(`${tablePath(ns, table)}/lineage`, { query: { environment: envQuery(env) } }),
  access: (ns: string, table: string, env?: string) =>
    request<TableAccess>(`${tablePath(ns, table)}/access`, { query: { environment: envQuery(env) } }),
  semanticSearch: (q: string, signal?: AbortSignal, env?: string) =>
    request<SemanticHit[]>("/catalog/semantic-search", { query: { q, environment: envQuery(env) }, signal }),
  search: (q: string, signal?: AbortSignal, env?: string) =>
    request<SearchHit[]>("/catalog/search", { query: { q, environment: envQuery(env) }, signal }),
  lineage: () => request<LineageGraph>("/lineage"),

  engines: () => request<Engine[]>("/sql/engines"),
  execute: (
    body: { sql: string; engine?: string; limit?: number; query_id?: string; environment?: string },
    signal?: AbortSignal,
  ) =>
    request<ExecuteResult>("/sql/execute", { method: "POST", body, signal }),
  cancel: (queryId: string) => request<{ cancelled: boolean }>(`/sql/${enc(queryId)}/cancel`, { method: "POST" }),
  history: (limit = 50) => request<QueryHistory[]>("/sql/history", { query: { limit } }),
  saved: () => request<SavedQuery[]>("/sql/saved"),
  saveQuery: (body: { name: string; sql: string; description?: string }) =>
    request<SavedQuery>("/sql/saved", { method: "POST", body }),
  brokenSaved: () => request<{ id: string; question: string; error: string }[]>("/sql/saved/broken"),
  checkSaved: (id: SavedQuery["id"], question: string) =>
    request<SavedQuery>(`/sql/saved/${enc(String(id))}/question`, { method: "PUT", body: { question } }),
  uncheckSaved: (id: SavedQuery["id"]) => request<SavedQuery>(`/sql/saved/${enc(String(id))}/question`, { method: "DELETE" }),
  deleteSaved: (id: SavedQuery["id"]) => request<void>(`/sql/saved/${enc(String(id))}`, { method: "DELETE" }),
  exportQuery: (sql: string, format: "csv" | "parquet", env?: string) =>
    download("/sql/export", { sql, format, environment: env ?? "prod" }, `query-result.${format}`),
  sqlSchema: (env?: string) => request<SqlSchema>("/sql/schema", { query: { environment: envQuery(env) } }),
  assistantStatus: () => request<AssistantStatus>("/assistant/status"),
  assistantSql: (body: { question: string; engine?: string; tables?: string[] }, signal?: AbortSignal) =>
    request<AssistantSql>("/assistant/sql", { method: "POST", body, signal }),
  assistantExplain: (body: { sql: string; engine?: string }, signal?: AbortSignal) =>
    request<AssistantExplanation>("/assistant/explain", { method: "POST", body, signal }),
  describeTable: (table: string, environment?: string) =>
    request<TableDocsDraft>("/assistant/describe", { method: "POST", body: { table, environment: environment || "prod" } }),
  suggestModelTests: (body: { sql: string; description: string; tests: SqlModelTest[] }) =>
    request<ModelTestSuggestions>("/assistant/model-tests", { method: "POST", body }),
  columnLineage: (ns: string, table: string, column: string) =>
    request<ColumnLineage>(`${tablePath(ns, table)}/column-lineage`, { query: { column } }),
  columnHistory: (ns: string, table: string, env?: string) =>
    request<ColumnHistory>(`${tablePath(ns, table)}/columns`, { query: { environment: envQuery(env) } }),
  checkColumns: (ns: string, table: string, body: { changes: ColumnChange[]; schema_id: number }, env?: string) =>
    request<ColumnEffect>(`${tablePath(ns, table)}/columns/check`, { method: "POST", body, query: { environment: envQuery(env) } }),
  changeColumns: (
    ns: string,
    table: string,
    body: { changes: ColumnChange[]; schema_id: number; accept_uses: boolean },
    env?: string,
  ) => request<TableDetail>(`${tablePath(ns, table)}/columns`, { method: "POST", body, query: { environment: envQuery(env) } }),
  restoreColumns: (ns: string, table: string, body: { schema_id: number; to_schema_id: number }, env?: string) =>
    request<TableDetail>(`${tablePath(ns, table)}/columns/restore`, { method: "POST", body, query: { environment: envQuery(env) } }),
  setTableDocs: (ns: string, table: string, body: TableDocsIn, env?: string) =>
    request<TableDetail>(`${tablePath(ns, table)}/docs`, { method: "PUT", body, query: { environment: envQuery(env) } }),
  agentTurn: (messages: AgentMessage[], signal?: AbortSignal) =>
    request<AgentTurn>("/assistant/agent", { method: "POST", body: { messages }, signal }),
  agentStream: (
    body: { messages: AgentMessage[]; conversation_id?: string | null },
    onEvent: (e: ServerEvent) => void,
    signal?: AbortSignal,
  ) => streamRequest("/assistant/agent/stream", body, onEvent, signal),
  conversations: () => request<ConversationSummary[]>("/assistant/conversations"),
  conversation: (id: string) => request<Conversation>(`/assistant/conversations/${enc(id)}`),
  deleteConversation: (id: string) => request<void>(`/assistant/conversations/${enc(id)}`, { method: "DELETE" }),

  dashboards: (project?: string) => request<DashboardSummary[]>("/dashboards", { query: { project } }),
  dashboard: (id: string) => request<Dashboard>(`/dashboards/${enc(id)}`),
  createDashboard: (body: {
    name: string;
    project?: string | null;
    description?: string;
    parameters?: DashboardParam[];
    widgets?: WidgetIn[];
  }) =>
    request<Dashboard>("/dashboards", { method: "POST", body }),
  updateDashboard: (
    id: string,
    body: Partial<{ name: string; description: string; parameters: DashboardParam[]; refresh_cron: string | null }>,
  ) => request<Dashboard>(`/dashboards/${enc(id)}`, { method: "PATCH", body }),
  dashboardVersions: (id: string) => request<AssetVersion[]>(`/dashboards/${enc(id)}/versions`),
  restoreDashboard: (id: string, version: string) =>
    request<Dashboard>(`/dashboards/${enc(id)}/versions/${enc(version)}/restore`, { method: "POST" }),
  deletedDashboards: () => request<DeletedAsset[]>("/deleted-dashboards"),
  deleteDashboard: (id: string) => request<void>(`/dashboards/${enc(id)}`, { method: "DELETE" }),
  addWidget: (id: string, body: WidgetIn) => request<Dashboard>(`/dashboards/${enc(id)}/widgets`, { method: "POST", body }),
  updateWidget: (id: string, widgetId: string, body: Partial<WidgetIn> & { expected_updated_at?: string }) =>
    request<Dashboard>(`/dashboards/${enc(id)}/widgets/${enc(widgetId)}`, { method: "PATCH", body }),
  deleteWidget: (id: string, widgetId: string) =>
    request<void>(`/dashboards/${enc(id)}/widgets/${enc(widgetId)}`, { method: "DELETE" }),
  dashboardResults: (id: string, params: Record<string, unknown>) =>
    request<DashboardResults>(`/dashboards/${enc(id)}/results`, { query: { params: JSON.stringify(params) } }),
  refreshDashboard: (id: string, params: Record<string, unknown>, force = true) =>
    request<DashboardResults>(`/dashboards/${enc(id)}/refresh`, { method: "POST", body: { params, force } }),
  dashboardTemplates: () => request<DashboardTemplate[]>("/dashboard-templates"),
  createDashboardFromTemplate: (name: string, body: { name?: string; project?: string | null } = {}) =>
    request<Dashboard>(`/dashboard-templates/${enc(name)}`, { method: "POST", body }),
  tableMaintenance: (ns: string, table: string, env?: string) =>
    request<TableMaintenance>(`${tablePath(ns, table)}/maintenance`, { query: { environment: envQuery(env) } }),

  sqlModels: (project: string) => request<SqlModel[]>(`/projects/${enc(project)}/models`),
  projectZip: (project: string) => downloadFile(`/projects/${enc(project)}/files.zip`, `${project}.zip`),
  importProject: (project: string, body: { files: Record<string, string>; dry_run: boolean; expected_state?: string }) =>
    request<ProjectImport>(`/projects/${enc(project)}/files`, { method: "POST", body }),
  sqlModelGraph: (project: string) => request<SqlModelGraph>(`/projects/${enc(project)}/models-graph`),
  createSqlModel: (
    project: string,
    body: {
      name: string;
      namespace?: string;
      sql: string;
      description?: string;
      tests?: SqlModelTest[];
      materialization?: "table" | "incremental";
      unique_key?: string[];
    },
  ) => request<SqlModel>(`/projects/${enc(project)}/models`, { method: "POST", body }),
  updateSqlModel: (
    project: string,
    name: string,
    body: {
      namespace?: string;
      sql?: string;
      description?: string;
      tests?: SqlModelTest[];
      materialization?: "table" | "incremental";
      unique_key?: string[];
      expected_sql?: string;
      add_tests?: SqlModelTest[];
    },
  ) => request<SqlModel>(`/projects/${enc(project)}/models/${enc(name)}`, { method: "PUT", body }),
  sqlModelVersions: (project: string, name: string) =>
    request<AssetVersion[]>(`/projects/${enc(project)}/models/${enc(name)}/versions`),
  restoreSqlModel: (project: string, name: string, version: string) =>
    request<SqlModel>(`/projects/${enc(project)}/models/${enc(name)}/versions/${enc(version)}/restore`, { method: "POST" }),
  deletedSqlModels: (project: string) => request<DeletedAsset[]>(`/projects/${enc(project)}/deleted-models`),
  deleteSqlModel: (project: string, name: string) =>
    request<void>(`/projects/${enc(project)}/models/${enc(name)}`, { method: "DELETE" }),
  previewSqlModel: (project: string, name: string, limit = 100) =>
    request<SqlModelPreview>(`/projects/${enc(project)}/models/${enc(name)}/preview`, { method: "POST", body: { limit } }),
  buildSqlModels: (project: string, body: { select?: string; dry_run?: boolean; full_refresh?: boolean } = {}) =>
    request<Run>(`/projects/${enc(project)}/models/build`, { method: "POST", body }),

  featureViews: () => request<FeatureView[]>("/features/views"),
  metrics: () => request<Metric[]>("/metric-definitions"),
  createMetric: (body: MetricIn) => request<Metric>("/metric-definitions", { method: "POST", body }),
  updateMetric: (body: MetricIn) => request<Metric>(`/metric-definitions/${enc(body.name)}`, { method: "PUT", body }),
  deleteMetric: (name: string) => request<void>(`/metric-definitions/${enc(name)}`, { method: "DELETE" }),
  queryMetric: (name: string, body: MetricQuery) =>
    request<MetricResult>(`/metric-definitions/${enc(name)}/query`, { method: "POST", body }),
  metricGoal: (name: string) => request<MetricGoalProgress>(`/metric-definitions/${encodeURIComponent(name)}/goal`),
  forecastRows: (columns: string[], rows: Cell[][], periods?: number) =>
    request<SeriesForecastResult>("/sql/forecast", { method: "POST", body: { columns, rows, periods } }),
  forecastMetric: (name: string, period: MetricReviewPeriod) =>
    request<MetricForecastResult>(`/metric-definitions/${encodeURIComponent(name)}/forecast`, { method: "POST", body: { period } }),
  reviewMetrics: (period: MetricReviewPeriod) => request<MetricReviewResult>(`/metric-definitions/review?period=${period}`),
  explainMetric: (name: string, body: MetricChangeQuery) =>
    request<MetricChangeResult>(`/metric-definitions/${enc(name)}/explain`, { method: "POST", body }),
  metricVersions: (name: string) => request<AssetVersion[]>(`/metric-definitions/${enc(name)}/versions`),
  restoreMetric: (name: string, version: string) =>
    request<Metric>(`/metric-definitions/${enc(name)}/versions/${enc(version)}/restore`, { method: "POST" }),
  searchRows: (ns: string, table: string, q: string, env?: string) =>
    request<RowSearch>(`${tablePath(ns, table)}/search`, { query: { q, environment: envQuery(env) } }),
  previewAiColumns: (params: Record<string, unknown>, environment: string) =>
    request<AiColumnsPreview>("/assistant/ai-columns/preview", { method: "POST", body: { params, environment } }),
  suggestMetrics: (table: string) => request<MetricSuggestions>("/assistant/metrics", { method: "POST", body: { table } }),
  metricAlerts: () => request<MetricAlert[]>("/metric-alerts"),
  activeMetricAlerts: () => request<{ count: number }>("/metric-alerts/active"),
  createMetricAlert: (body: MetricAlertIn) => request<MetricAlert>("/metric-alerts", { method: "POST", body }),
  checkMetricAlert: (id: string) => request<MetricAlert>(`/metric-alerts/${enc(id)}/check`, { method: "POST" }),
  setMetricAlert: (id: string, enabled: boolean) =>
    request<MetricAlert>(`/metric-alerts/${enc(id)}`, { method: "PATCH", body: { enabled } }),
  tellMetricAlert: (id: string, tell: boolean) =>
    request<MetricAlert>(`/metric-alerts/${enc(id)}`, { method: "PATCH", body: { tell } }),
  notifyTargets: () => request<NotifyTarget[]>("/notify-targets"),
  notifyAlertTargets: () => request<string[]>("/notify-targets/for-alerts"),
  notifyAnswerTargets: () => request<string[]>("/notify-targets/for-answers"),
  createNotifyTarget: (body: NotifyTargetIn) => request<NotifyTarget>("/notify-targets", { method: "POST", body }),
  testNotifyTarget: (id: string) => request<{ ok: boolean; error: string | null }>(`/notify-targets/${enc(id)}/test`, { method: "POST" }),
  setNotifyTarget: (id: string, enabled: boolean) =>
    request<NotifyTarget>(`/notify-targets/${enc(id)}`, { method: "PATCH", body: { enabled } }),
  deleteNotifyTarget: (id: string) => request<void>(`/notify-targets/${enc(id)}`, { method: "DELETE" }),
  deleteMetricAlert: (id: string) => request<void>(`/metric-alerts/${enc(id)}`, { method: "DELETE" }),
  deletedMetrics: () => request<DeletedAsset[]>("/metric-definitions/deleted"),
  createFeatureView: (body: FeatureViewIn) => request<FeatureView>("/features/views", { method: "POST", body }),
  deleteFeatureView: (name: string) => request<void>(`/features/views/${enc(name)}`, { method: "DELETE" }),
  takeFeatureViewOffline: (name: string) =>
    request<void>(`/features/views/${enc(name)}/online`, { method: "DELETE" }),
  trainingSets: () => request<TrainingSet[]>("/features/training-sets"),

  pipelines: () => request<Pipeline[]>("/pipelines"),
  startRun: (name: string, params: Record<string, unknown>, opts: StartRunOptions = {}) =>
    request<Run>(`/pipelines/${enc(name)}/runs`, { method: "POST", body: { params, ...opts } }),
  dataSources: () => request<DataSource[]>("/pipelines/sources"),
  failingPipelines: () => request<FailingPipeline[]>("/pipelines/failing"),
  runs: (pipeline?: string, limit = 50) => request<Run[]>("/pipelines/runs", { query: { pipeline, limit } }),
  run: (id: string) => request<Run>(`/pipelines/runs/${enc(id)}`),
  runLogs: (id: string, after: number) => request<RunLog[]>(`/pipelines/runs/${enc(id)}/logs`, { query: { after } }),
  retryRun: (id: string) => request<Run>(`/pipelines/runs/${enc(id)}/retry`, { method: "POST" }),
  cancelRun: (id: string) => request<Run>(`/pipelines/runs/${enc(id)}/cancel`, { method: "POST" }),

  orchestrationStatus: () => request<OrchestrationStatus>("/orchestration/status"),
  schedules: () => request<Schedule[]>("/schedules"),
  schedule: (id: string) => request<Schedule>(`/schedules/${enc(id)}`),
  createSchedule: (body: ScheduleIn) => request<Schedule>("/schedules", { method: "POST", body }),
  updateSchedule: (id: string, body: SchedulePatch) => request<Schedule>(`/schedules/${enc(id)}`, { method: "PATCH", body }),
  deleteSchedule: (id: string) => request<void>(`/schedules/${enc(id)}`, { method: "DELETE" }),
  triggerSchedule: (id: string) => request<Run>(`/schedules/${enc(id)}/trigger`, { method: "POST" }),
  scheduleRuns: (id: string, limit = 20) => request<Run[]>(`/schedules/${enc(id)}/runs`, { query: { limit } }),
  backfills: (limit = 50) => request<Backfill[]>("/backfills", { query: { limit } }),
  backfill: (id: string) => request<Backfill>(`/backfills/${enc(id)}`),
  createBackfill: (body: BackfillIn) => request<Backfill>("/backfills", { method: "POST", body }),
  cancelBackfill: (id: string) => request<Backfill>(`/backfills/${enc(id)}/cancel`, { method: "POST" }),

  notebookStatus: () => request<NotebookServerStatus>("/notebook-server/status"),
  notebookTemplates: () => request<NotebookTemplate[]>("/notebook-templates"),
  notebooks: (project: string) => request<NotebookFile[]>(`/notebooks/${enc(project)}`),
  notebook: (project: string, name: string) => request<NotebookDetail>(`/notebooks/${enc(project)}/${enc(name)}`),
  createNotebook: (project: string, body: { name: string; template?: string; source?: string }) =>
    request<NotebookFile>(`/notebooks/${enc(project)}`, { method: "POST", body }),
  renameNotebook: (project: string, name: string, to: string) =>
    request<NotebookFile>(`/notebooks/${enc(project)}/${enc(name)}/rename`, { method: "POST", body: { to } }),
  deleteNotebook: (project: string, name: string) =>
    request<void>(`/notebooks/${enc(project)}/${enc(name)}`, { method: "DELETE" }),
  notebookVersions: (project: string, name: string) =>
    request<AssetVersion[]>(`/notebooks/${enc(project)}/${enc(name)}/versions`),
  restoreNotebook: (project: string, name: string, version: string) =>
    request<NotebookFile>(`/notebooks/${enc(project)}/${enc(name)}/versions/${enc(version)}/restore`, { method: "POST" }),
  deletedNotebooks: (project: string) => request<DeletedAsset[]>(`/projects/${enc(project)}/deleted-notebooks`),
  runNotebook: (project: string, name: string) =>
    request<NotebookRunResult>(`/notebooks/${enc(project)}/${enc(name)}/run`, { method: "POST", body: {} }),
  openNotebook: (project: string, name: string) =>
    request<NotebookSession>(`/notebooks/${enc(project)}/${enc(name)}/session`, { method: "POST" }),
  endNotebookSession: () => request<void>("/notebook-server/session", { method: "DELETE", anonymous: true }),

  mlStatus: () => request<MlStatus>("/ml/status"),
  mlModels: () => request<MlModel[]>("/ml/models"),
  mlCompare: (runIds: string[]) => request<MlCompare>("/ml/runs/compare", { query: { ids: runIds.join(",") } }),
  mlPromote: (name: string, body: { version: number; alias?: string; reason?: string }) =>
    request<MlPromoteResult>(`/ml/models/${enc(name)}/promote`, { method: "POST", body }),
  mlPredict: (name: string, body: MlPredictIn) =>
    request<MlPrediction>(`/ml/models/${enc(name)}/predict`, { method: "POST", body }),
  mlInputs: (name: string) => request<MlInputs>(`/ml/models/${enc(name)}/inputs`),
  mlAsk: (name: string, given: Record<string, string>) =>
    request<MlAnswer>(`/ml/models/${enc(name)}/ask`, { method: "POST", body: { case: given } }),
  mlUiSession: () => request<MlUiSession>("/ml/ui-session", { method: "POST" }),
  endMlUiSession: () => request<void>("/ml/ui-session", { method: "DELETE", anonymous: true }),

  connections: () => request<Connection[]>("/connections"),
  createConnection: (body: ConnectionIn) => request<Connection>("/connections", { method: "POST", body }),
  updateConnection: (id: string, body: ConnectionPatch) =>
    request<Connection>(`/connections/${enc(id)}`, { method: "PATCH", body }),
  deleteConnection: (id: string) => request<void>(`/connections/${enc(id)}`, { method: "DELETE" }),
  testConnection: (id: string) => request<ConnectionTestResult>(`/connections/${enc(id)}/test`, { method: "POST" }),
  landingFiles: (folder?: string) => request<LandingFile[]>("/files/landing", { query: { folder } }),
  uploadLanding: (file: File, folder?: string) => {
    const form = new FormData();
    form.append("file", file);
    if (folder) form.append("folder", folder);
    return request<LandingUpload>("/files/landing", { method: "POST", body: form });
  },

  users: () => request<User[]>("/users"),
  createUser: (body: { username: string; password: string; role: Role; display_name?: string }) =>
    request<User>("/users", { method: "POST", body }),
  updateUser: (id: User["id"], body: { role?: Role; disabled?: boolean; password?: string }) =>
    request<User>(`/users/${enc(String(id))}`, { method: "PATCH", body }),
  audit: (limit = 100) => request<AuditEntry[]>("/audit", { query: { limit } }),

  serviceAccounts: () => request<ServiceAccount[]>("/service-accounts"),
  createServiceAccount: (body: { name: string; description?: string }) =>
    request<ServiceAccount>("/service-accounts", { method: "POST", body }),
  disableServiceAccount: (id: string) => request<void>(`/service-accounts/${enc(id)}`, { method: "DELETE" }),
  apiTokens: () => request<ApiToken[]>("/tokens"),
  createApiToken: (accountId: string, body: { name: string; role: Role; expires_in_days?: number }) =>
    request<ApiTokenCreated>(`/service-accounts/${enc(accountId)}/tokens`, { method: "POST", body }),
  revokeApiToken: (id: string) => request<void>(`/tokens/${enc(id)}`, { method: "DELETE" }),

  oauthCheck: (params: Record<string, string>) => request<OAuthAuthorizeCheck>("/oauth/authorize", { query: params }),
  oauthDecide: (params: Record<string, string>, approve: boolean) =>
    request<{ redirect: string }>("/oauth/authorize", { method: "POST", body: { params, approve } }),
  waitingActions: () => request<{ count: number }>("/actions/waiting"),
  actions: (status?: ActionRequest["status"]) => request<ActionRequest[]>("/actions", { query: { status } }),
  approveAction: (id: string, alwaysAllow = false) =>
    request<ActionRequest>(`/actions/${enc(id)}/approve`, { method: "POST", body: alwaysAllow ? { always_allow: true } : undefined }),
  warmAgent: () => request<{ started: boolean }>("/assistant/agent/warm", { method: "POST" }),
  agentMemories: () => request<AgentMemory[]>("/assistant/memories"),
  saveAgentMemory: (note: string) => request<AgentMemory>("/assistant/memories", { method: "POST", body: { note } }),
  forgetAgentMemory: (id: string) => request<void>(`/assistant/memories/${enc(id)}`, { method: "DELETE" }),
  agentTasks: () => request<AgentTask[]>("/assistant/tasks"),
  createAgentTask: (body: { question: string; cron: string; timezone: string }) =>
    request<AgentTask>("/assistant/tasks", { method: "POST", body }),
  setAgentTask: (id: string, enabled: boolean) =>
    request<AgentTask>(`/assistant/tasks/${enc(id)}`, { method: "PATCH", body: { enabled } }),
  tellAgentTask: (id: string, tell: boolean) =>
    request<AgentTask>(`/assistant/tasks/${enc(id)}`, { method: "PATCH", body: { tell } }),
  deleteAgentTask: (id: string) => request<void>(`/assistant/tasks/${enc(id)}`, { method: "DELETE" }),
  actionRules: () => request<ActionRule[]>("/actions/rules"),
  deleteActionRule: (id: string) => request<void>(`/actions/rules/${enc(id)}`, { method: "DELETE" }),
  rejectAction: (id: string) => request<ActionRequest>(`/actions/${enc(id)}/reject`, { method: "POST" }),
  oauthGrants: () => request<OAuthGrant[]>("/oauth/grants"),
  revokeOAuthGrant: (id: string) => request<void>(`/oauth/grants/${enc(id)}`, { method: "DELETE" }),
};
