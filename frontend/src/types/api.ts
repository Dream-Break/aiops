export type UserRole = "admin" | "reviewer" | "operator" | "auditor";
export type EnvTag = "DEV" | "TEST" | "UAT" | "PRD";
export type OsFamily = "linux" | "windows";
export type HostStatus = "online" | "offline" | "unknown";
export type AuthType = "password" | "ssh_key";

export interface User {
  id: string;
  username: string;
  display_name: string;
  role: UserRole;
  is_active: boolean;
  created_at: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  user: User;
}

export interface CredentialSummary {
  id: string;
  name: string;
  auth_type: AuthType;
  username: string;
  provider_type: string;
}

export interface Credential {
  id: string;
  name: string;
  description?: string | null;
  auth_type: AuthType;
  username: string;
  provider_type: string;
  has_secret: boolean;
  host_count: number;
  created_by?: string | null;
  created_at: string;
  updated_at: string;
}

export interface Host {
  id: string;
  ci_id: string;
  hostname: string;
  ip: string;
  port: number;
  os_family: OsFamily;
  os_distro?: string | null;
  env_tag: EnvTag;
  credential_id?: string | null;
  credential?: CredentialSummary | null;
  tags: Record<string, string>;
  status: HostStatus;
  last_checked_at?: string | null;
  last_check_latency_ms?: number | null;
  last_check_message?: string | null;
  created_at: string;
  updated_at: string;
}

export interface HostListResponse {
  items: Host[];
  total: number;
  page: number;
  page_size: number;
}

export interface HostProbeResult {
  host_id: string;
  ci_id: string;
  hostname: string;
  env_tag: EnvTag;
  ok: boolean;
  status: HostStatus;
  latency_ms?: number | null;
  remote_hostname?: string | null;
  detected_os_distro?: string | null;
  message: string;
  checked_at: string;
}

export interface BatchProbeResponse {
  total: number;
  online_count: number;
  offline_count: number;
  results: HostProbeResult[];
}

export interface EnvDistributionItem {
  env_tag: EnvTag;
  total: number;
  online: number;
  offline: number;
  unknown: number;
}

export interface MilestoneStageItem {
  sprint: string;
  title: string;
  status: "ready" | "planned";
  description: string;
}

export interface ExecutionTrendPoint {
  date: string;
  total: number;
  success: number;
  failed: number;
  success_rate: number;
}

export interface DashboardSummary {
  total_hosts: number;
  prd_hosts: number;
  online_hosts: number;
  offline_hosts: number;
  unknown_hosts: number;
  online_rate: number;
  total_credentials: number;
  total_users: number;
  recent_audit_count: number;
  env_distribution: EnvDistributionItem[];
  recent_hosts: Host[];
  milestone_stages: MilestoneStageItem[];
  server_time: string;
  platform_metrics_preview: {
    total_scripts?: number;
    reviewing_scripts?: number;
    published_scripts: number;
    active_workflows: number;
    total_executions?: number;
    blocked_high_risk_commands: number;
    mcp_connectors?: number;
    firing_alerts?: number;
    asset_sync_pipelines?: number;
    ai_chat_sessions?: number;
    ai_failure_analyses?: number;
  };
  execution_trend_7d?: ExecutionTrendPoint[];
  security_guard_stats?: Record<string, number>;
  recent_activities?: Array<{
    id: string;
    actor_name: string;
    action: string;
    resource_type: string;
    env_tag?: EnvTag | null;
    risk_level: string;
    created_at: string;
  }>;
}

export type ScriptCategory = "inspection" | "diagnosis" | "change" | "remediation";
export type ScriptLanguage = "bash" | "powershell" | "bat" | "python";
export type AccessMode = "read_only" | "write_change";
export type ScriptSourceType = "ai_generated" | "manual" | "uploaded";
export type ScriptStatus =
  | "DRAFT"
  | "REVIEWING"
  | "REVIEW_APPROVED"
  | "NON_PROD_VERIFIED"
  | "PUBLISHED"
  | "DEPRECATED";

export interface ScriptParamItem {
  name: string;
  type: "string" | "number" | "boolean" | "secret";
  required: boolean;
  default?: string | null;
  secret: boolean;
  description?: string | null;
}

export interface StaticScanFinding {
  rule_id: string;
  level: "BLOCK" | "CONFIRM";
  target?: "main" | "rollback";
  line_no: number;
  snippet: string;
  title: string;
  reason: string;
}

export interface StaticScanResult {
  passed: boolean;
  has_block: boolean;
  has_confirm: boolean;
  highest_level: "BLOCK" | "CONFIRM" | "SAFE";
  block_count: number;
  confirm_count: number;
  findings: StaticScanFinding[];
  scanned_at: string;
}

export interface AIAuditReport {
  mode: string;
  model_name: string;
  fallback_reason?: string | null;
  content_sha256: string;
  risk_level: "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";
  summary: string;
  affected_paths: string[];
  affected_services: string[];
  risky_commands: Array<{
    rule_id: string;
    level: string;
    line_no: number;
    snippet: string;
    reason: string;
  }>;
  recommendations: string[];
  audited_at: string;
}

export interface ScriptVersion {
  id: string;
  asset_id: string;
  version: string;
  content: string;
  rollback_content?: string | null;
  params_schema: { parameters: ScriptParamItem[] };
  source_type: ScriptSourceType;
  status: ScriptStatus;
  content_sha256: string;
  static_scan_result?: StaticScanResult | null;
  ai_audit_report?: AIAuditReport | null;
  reviewer_id?: string | null;
  reviewer_name?: string | null;
  review_comment?: string | null;
  reviewed_at?: string | null;
  non_prod_evidence_run_id?: string | null;
  published_by?: string | null;
  published_at?: string | null;
  created_by?: string | null;
  created_by_name?: string | null;
  last_edited_by?: string | null;
  last_edited_by_name?: string | null;
  created_at: string;
  updated_at: string;
}

export interface ScriptVersionBrief {
  id: string;
  version: string;
  status: ScriptStatus;
  source_type: ScriptSourceType;
  content_sha256: string;
  risk_level?: string | null;
  has_block: boolean;
  created_at: string;
  updated_at: string;
}

export interface ScriptAssetSummary {
  id: string;
  name: string;
  description?: string | null;
  category: ScriptCategory;
  language: ScriptLanguage;
  os_family: OsFamily;
  access_mode: AccessMode;
  owner_id?: string | null;
  latest_published_version_id?: string | null;
  latest_version?: ScriptVersionBrief | null;
  version_count: number;
  created_at: string;
  updated_at: string;
}

export interface ScriptAssetDetail {
  id: string;
  name: string;
  description?: string | null;
  category: ScriptCategory;
  language: ScriptLanguage;
  os_family: OsFamily;
  access_mode: AccessMode;
  owner_id?: string | null;
  latest_published_version_id?: string | null;
  versions: ScriptVersion[];
  created_at: string;
  updated_at: string;
}

export interface LLMProvider {
  id: string;
  name: string;
  base_url: string;
  model_name: string;
  has_api_key: boolean;
  is_default: boolean;
  enabled: boolean;
  created_by?: string | null;
  created_at: string;
  updated_at: string;
}

export interface LLMProviderTestResult {
  provider_id: string;
  name: string;
  ok: boolean;
  latency_ms: number;
  message: string;
}

export interface AIGenerateScriptResponse {
  mode: string;
  model_name: string;
  fallback_reason?: string | null;
  name: string;
  description: string;
  category: ScriptCategory;
  language: ScriptLanguage;
  os_family: OsFamily;
  access_mode: AccessMode;
  content: string;
  rollback_content: string;
  params_schema: { parameters: ScriptParamItem[] };
  explanation: string;
  static_scan_result: StaticScanResult;
}

export interface AIAuditScriptResponse {
  version_id: string;
  version: string;
  content_sha256: string;
  static_scan_result: StaticScanResult;
  ai_audit_report: AIAuditReport;
}

export type ExecutionType = "script_single" | "workflow_dag";
export type TriggerSource = "manual" | "itsm_webhook" | "schedule" | "ai_confirmed" | "dev_sandbox";
export type ExecutionStatus =
  | "PENDING"
  | "WAITING_APPROVAL"
  | "RUNNING"
  | "SUCCESS"
  | "FAILED"
  | "BLOCKED"
  | "CANCELLED";

export interface ExecutionHostTask {
  id: string;
  execution_id: string;
  node_id: string;
  host_id: string;
  host_ci_id: string;
  host_hostname: string;
  host_env_tag: EnvTag;
  rendered_script_sha256: string;
  exit_code?: number | null;
  status: ExecutionStatus;
  stdout_log: string;
  stderr_log: string;
  error_message?: string | null;
  outputs_json: Record<string, unknown>;
  started_at?: string | null;
  finished_at?: string | null;
}

export interface JobExecution {
  id: string;
  exec_type: ExecutionType;
  script_version_id?: string | null;
  script_name?: string | null;
  script_version_label?: string | null;
  workflow_template_id?: string | null;
  workflow_name?: string | null;
  trigger_source: TriggerSource;
  target_env: EnvTag;
  itsm_connector_id?: string | null;
  itsm_ticket_id?: string | null;
  change_gate_snapshot?: ChangeGateVerifyResponse | null;
  input_params: Record<string, unknown>;
  confirm_high_risk: boolean;
  timeout_sec: number;
  status: ExecutionStatus;
  node_states: Record<
    string,
    {
      id: string;
      type: string;
      label: string;
      status: string;
      exit_code?: number | null;
      outputs?: Record<string, unknown>;
      error?: string;
      approved_by?: string;
      comment?: string;
      waiting_reason?: string | null;
      tool_id?: string;
      permission_level?: string;
      canary?: {
        current_batch_index: number;
        total_batches: number;
        completed_count: number;
        total_hosts: number;
        pause_between_batches: boolean;
        batch_sizes: number[];
      };
      rollback?: {
        triggered: boolean;
        status: string;
        node_id: string;
        host_count: number;
        error?: string;
      };
    }
  >;
  ai_failure_analysis?: ExecutionFailureAnalysis | null;
  started_by?: string | null;
  started_by_name?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  created_at: string;
  host_tasks: ExecutionHostTask[];
}

export interface ExecutionListResponse {
  items: JobExecution[];
  total: number;
  page: number;
  page_size: number;
}

export type WorkflowStatus = "DRAFT" | "NON_PROD_VERIFIED" | "PUBLISHED";

export interface DAGNodeDef {
  id: string;
  type: "SCRIPT_NODE" | "APPROVAL_NODE" | "BRANCH_NODE" | "MCP_ACTION_NODE";
  position: { x: number; y: number };
  data: Record<string, unknown>;
}

export interface DAGEdgeDef {
  id: string;
  source: string;
  target: string;
  label?: string;
  sourceHandle?: string;
}

export interface WorkflowTemplate {
  id: string;
  name: string;
  description?: string | null;
  version: string;
  status: WorkflowStatus;
  dag_definition: { nodes: DAGNodeDef[]; edges: DAGEdgeDef[] };
  non_prod_evidence_run_id?: string | null;
  created_by?: string | null;
  published_by?: string | null;
  published_at?: string | null;
  created_at: string;
  updated_at: string;
}

export type ITSMConnectorType = "mock_itsm" | "self_itsm" | "bmc_helix" | "ivanti";
export type ITSMTicketType = "CHANGE" | "SERVICE_REQUEST" | "INCIDENT";

export interface ITSMConnector {
  id: string;
  name: string;
  connector_type: ITSMConnectorType;
  base_url: string;
  has_auth_config: boolean;
  has_webhook_secret: boolean;
  field_mapping: Record<string, unknown>;
  is_default: boolean;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface MockITSMTicket {
  id: string;
  ticket_no: string;
  ticket_type: ITSMTicketType;
  title: string;
  status: string;
  window_start: string;
  window_end: string;
  related_ci_ids: string[];
  worklogs: Array<{
    time: string;
    author: string;
    execution_id?: string;
    status?: string;
    summary: string;
    detail: string;
  }>;
  created_at: string;
  updated_at: string;
}

export interface ChangeGateVerifyResponse {
  passed: boolean;
  connector_id?: string | null;
  connector_name?: string | null;
  ticket_id?: string | null;
  mapped_status?: string | null;
  window_start?: string | null;
  window_end?: string | null;
  ci_match_result: string;
  reject_reason?: string | null;
}

export interface AuditLogItem {
  id: string;
  actor_id?: string | null;
  actor_name: string;
  action: string;
  resource_type: string;
  resource_id?: string | null;
  env_tag?: EnvTag | null;
  risk_level: string;
  detail: Record<string, unknown>;
  client_ip?: string | null;
  created_at: string;
}

export interface AuditLogListResponse {
  items: AuditLogItem[];
  total: number;
  page: number;
  page_size: number;
}

export interface AuditStats {
  total_logs: number;
  high_risk_count: number;
  command_blocked_count: number;
  prd_guard_count: number;
  itsm_gate_count: number;
}

// ==================== M2: MCP Connectors, Observability & Asset Bridge ====================

export type MCPConnectorCategory =
  | "monitoring"
  | "logging"
  | "cicd"
  | "discovery"
  | "cmdb"
  | "custom_mcp";

export type MCPConnectorType =
  | "zabbix"
  | "prometheus"
  | "elasticsearch"
  | "gitlab"
  | "jenkins"
  | "bmc_discovery"
  | "external_cmdb"
  | "custom_mcp_http";

export type ConnectionMode = "live" | "demo_mock";

export interface MCPConnector {
  id: string;
  name: string;
  category: MCPConnectorCategory;
  connector_type: MCPConnectorType;
  connection_mode: ConnectionMode;
  base_url: string;
  external_ui_url?: string | null;
  has_auth_config: boolean;
  has_webhook_secret: boolean;
  extra_config: Record<string, unknown>;
  enabled: boolean;
  last_health_status: "ok" | "error" | "unknown";
  last_health_message?: string | null;
  last_checked_at?: string | null;
  created_by?: string | null;
  created_at: string;
  updated_at: string;
}

export interface MCPConnectorTestResult {
  connector_id: string;
  name: string;
  connection_mode: ConnectionMode;
  ok: boolean;
  status: string;
  latency_ms: number;
  discovered_tools_count?: number | null;
  message: string;
  checked_at: string;
}

export interface MCPToolSchema {
  tool_id: string;
  connector_id: string;
  connector_name: string;
  connector_type: MCPConnectorType;
  category: MCPConnectorCategory;
  connection_mode: ConnectionMode;
  name: string;
  description: string;
  permission_level: "READ" | "WRITE";
  input_schema: Record<string, unknown>;
}

export interface MCPToolInvokeResult {
  tool_id: string;
  connector_id: string;
  connector_name: string;
  connector_type: string;
  connection_mode: ConnectionMode;
  permission_level: "READ" | "WRITE";
  ok: boolean;
  duration_ms: number;
  result: Record<string, unknown>;
}

export type AlertSeverity = "CRITICAL" | "HIGH" | "WARNING" | "INFO";
export type AlertStatus = "FIRING" | "ACKED" | "RESOLVED";

export interface UnifiedAlert {
  id: string;
  connector_id?: string | null;
  connector_name?: string | null;
  connection_mode?: ConnectionMode | null;
  source_type: string;
  external_alert_id?: string | null;
  fingerprint: string;
  title: string;
  severity: AlertSeverity;
  status: AlertStatus;
  host_ci_id?: string | null;
  matched_host_id?: string | null;
  hostname?: string | null;
  env_tag?: EnvTag | null;
  metric_summary: Record<string, unknown>;
  linked_execution_id?: string | null;
  linked_ticket_id?: string | null;
  fired_at: string;
  resolved_at?: string | null;
  acked_by?: string | null;
  acked_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface AlertListResponse {
  items: UnifiedAlert[];
  total: number;
  page: number;
  page_size: number;
}

export interface MonitoringOverview {
  summary: {
    total_alerts: number;
    firing_count: number;
    acked_count: number;
    resolved_count: number;
    critical_firing: number;
    high_firing: number;
    warning_firing: number;
    connector_count: number;
  };
  connectors: Array<{
    id: string;
    name: string;
    connector_type: string;
    connection_mode: ConnectionMode;
    external_ui_url?: string | null;
    last_health_status: string;
  }>;
  host_metrics: Array<{
    connector_name: string;
    connection_mode: ConnectionMode;
    hostname: string;
    metrics: Record<string, number>;
  }>;
  prometheus_alerts: Array<Record<string, unknown>>;
  recent_alerts: UnifiedAlert[];
}

export interface LogSearchResponse {
  connector_id?: string | null;
  connector_name?: string | null;
  connection_mode: ConnectionMode;
  external_ui_url?: string | null;
  total: number;
  hits: Array<Record<string, unknown>>;
  buckets: Array<{ label: string; total: number; errors: number; error?: number; warn?: number; info?: number }>;
  error_patterns: Array<{ pattern: string; service: string; count: number }>;
}

export interface CicdOverviewResponse {
  connectors: Array<{
    id: string;
    name: string;
    connector_type: string;
    connection_mode: ConnectionMode;
    external_ui_url?: string | null;
    last_health_status: string;
  }>;
  targets: Array<{
    connector_id: string;
    connector_name: string;
    connector_type: string;
    target: string;
    label: string;
    default_ref?: string | null;
  }>;
  pipelines: Array<{
    uid: string;
    provider: "gitlab" | "jenkins";
    connector_id: string;
    connector_name: string;
    connection_mode: ConnectionMode;
    name: string;
    target: string;
    ref: string;
    run_id: string;
    status: string;
    duration_sec?: number | null;
    created_at?: string | null;
    web_url?: string | null;
  }>;
}

export type ConflictPolicy = "protect_prd_downgrade" | "overwrite_non_prd" | "skip_existing";
export type AssetSyncTargetType = "local_hosts" | "external_cmdb";

export interface AssetSyncPipeline {
  id: string;
  name: string;
  description?: string | null;
  source_connector_id: string;
  source_connector_name?: string | null;
  source_connector_type?: string | null;
  source_connection_mode?: ConnectionMode | null;
  target_type: AssetSyncTargetType;
  target_connector_id?: string | null;
  field_mapping: Record<string, string>;
  env_tag_rules: Array<{ match_field: string; regex: string; env_tag: EnvTag }>;
  conflict_policy: ConflictPolicy;
  enabled: boolean;
  last_run_at?: string | null;
  created_by?: string | null;
  created_at: string;
  updated_at: string;
}

export interface AssetSyncDiffItem {
  ci_id: string;
  action: "CREATE" | "UPDATE" | "UNCHANGED" | "SKIPPED" | "CONFLICT_PRD_DOWNGRADE";
  before?: Record<string, unknown> | null;
  after: Record<string, unknown>;
  reason: string;
}

export interface AssetSyncRun {
  id: string;
  pipeline_id: string;
  pipeline_name?: string | null;
  mode: "dry_run" | "commit" | "push_ingest";
  status: "RUNNING" | "PREVIEW_READY" | "SUCCESS" | "PARTIAL_CONFLICT" | "FAILED";
  total_fetched: number;
  created_count: number;
  updated_count: number;
  skipped_count: number;
  conflict_count: number;
  diff_snapshot: AssetSyncDiffItem[];
  error_message?: string | null;
  triggered_by?: string | null;
  started_at: string;
  finished_at?: string | null;
}

// ==================== M3: AI Copilot, NL-to-DAG & Failure Clustering ====================

export type ChatContextType = "general" | "alert" | "host" | "execution";

export interface CopilotToolCallTrace {
  tool_id: string;
  connector_name?: string | null;
  arguments: Record<string, unknown>;
  ok: boolean;
  duration_ms: number;
  summary: string;
}

export interface CopilotActionCard {
  card_type: "RUN_PUBLISHED_WORKFLOW" | "RUN_PUBLISHED_SCRIPT" | "CREATE_SCRIPT_DRAFT";
  title: string;
  reason: string;
  workflow_id?: string;
  workflow_name?: string;
  asset_id?: string;
  version_id?: string;
  script_name?: string;
  version?: string;
  access_mode?: AccessMode;
  target_host_ids?: string[];
  target_env?: EnvTag;
  requires_change_gate?: boolean;
  draft_payload?: {
    requirement: string;
    host_id?: string | null;
    language: ScriptLanguage;
    access_mode: AccessMode;
  };
}

export interface AIChatSession {
  id: string;
  user_id: string;
  title: string;
  context_type: ChatContextType;
  agent_id?: string | null;
  agent_name?: string | null;
  agent_slug?: string | null;
  context_id?: string | null;
  context_snapshot: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface KBCitationItem {
  doc_id: string;
  doc_title: string;
  kb_name: string;
  score: number;
  excerpt: string;
}

export interface AIChatMessage {
  id: string;
  session_id: string;
  role: "user" | "assistant";
  content: string;
  tool_calls: CopilotToolCallTrace[];
  action_cards: CopilotActionCard[];
  kb_citations?: KBCitationItem[];
  mode: string;
  model_name: string;
  created_at: string;
}

export interface ChatTurnResponse {
  session: AIChatSession;
  user_message: AIChatMessage;
  assistant_message: AIChatMessage;
}

export interface ReadOnlyToolCatalog {
  tools: Array<{
    tool_id: string;
    connector_id: string;
    connector_name: string;
    connector_type: string;
    category: string;
    connection_mode: string;
    name: string;
    description: string;
    permission_level: "READ";
  }>;
  excluded_write_tools_count: number;
  max_agent_steps: number;
}

export interface NLWorkflowGenerateResponse {
  mode: string;
  model_name: string;
  fallback_reason?: string | null;
  suggested_name: string;
  description: string;
  dag_definition: { nodes: DAGNodeDef[]; edges: DAGEdgeDef[] };
  warnings: string[];
  referenced_published_scripts: Array<{
    asset_id: string;
    version_id: string;
    name: string;
    version: string;
    access_mode: string;
  }>;
  referenced_mcp_tools: Array<{
    connector_id: string;
    connector_name: string;
    tool_name: string;
    permission_level: string;
  }>;
}

export interface FailureClusterItem {
  cluster_title: string;
  count: number;
  affected_hosts: string[];
  exit_codes: Array<number | null>;
  root_cause: string;
  evidence_snippet: string;
  suggested_actions: string[];
}

export interface ExecutionFailureAnalysis {
  mode: string;
  model_name: string;
  fallback_reason?: string | null;
  execution_id: string;
  overall_summary: string;
  failure_clusters: FailureClusterItem[];
  recommended_next_step: string;
  analyzed_at: string;
}

// ==================== V2.0-A: Metrics, Topology, WebSSH, SFTP, Schedules & Templates ====================

export interface HostMetricPoint {
  id: string;
  host_id: string;
  cpu_pct: number;
  mem_pct: number;
  disk_pct: number;
  load_1m: number;
  net_rx_kb?: number | null;
  net_tx_kb?: number | null;
  sampled_at: string;
}

export interface HostMetricsSeriesResponse {
  host_id: string;
  hostname: string;
  env_tag: EnvTag;
  os_family: OsFamily;
  status: HostStatus;
  window: "15m" | "1h" | "6h" | "24h";
  latest?: HostMetricPoint | null;
  points: HostMetricPoint[];
}

export interface TopologyNodeItem {
  id: string;
  kind: "application" | "host" | "middleware";
  label: string;
  tier: number;
  health_status: "healthy" | "warning" | "critical" | "offline";
  env_tag?: EnvTag | null;
  host_id?: string | null;
  ci_id?: string | null;
  ip?: string | null;
  os_family?: OsFamily | null;
  os_distro?: string | null;
  has_credential: boolean;
  latest_metrics?: {
    cpu_pct: number;
    mem_pct: number;
    disk_pct: number;
    load_1m: number;
    sampled_at: string;
  } | null;
  active_alerts: Array<{
    id: string;
    title: string;
    severity: AlertSeverity;
    source_type: string;
    fired_at: string;
  }>;
  meta: Record<string, unknown>;
}

export interface TopologyResponse {
  nodes: TopologyNodeItem[];
  edges: Array<{ id: string; source: string; target: string; label?: string | null }>;
  summary: Record<string, number>;
  generated_at: string;
}

export interface TerminalTicketResponse {
  ticket: string;
  expires_in: number;
  host_id: string;
  hostname: string;
  env_tag: EnvTag;
}

export interface TerminalSession {
  id: string;
  host_id: string;
  host_hostname: string;
  host_env_tag: EnvTag;
  user_id?: string | null;
  username: string;
  client_ip?: string | null;
  status: "ACTIVE" | "CLOSED";
  command_count: number;
  command_history: Array<{ ts: string; command: string; blocked: boolean; rule_ids?: string[] }>;
  high_risk_hits: number;
  started_at: string;
  closed_at?: string | null;
}

export interface FileTransferHostTask {
  id: string;
  job_id: string;
  host_id: string;
  host_hostname: string;
  host_env_tag: EnvTag;
  status: string;
  backup_path?: string | null;
  remote_sha256?: string | null;
  duration_ms?: number | null;
  error_message?: string | null;
  finished_at?: string | null;
}

export interface FileTransferJob {
  id: string;
  transfer_type: "DISTRIBUTE" | "FETCH";
  filename: string;
  file_size_bytes: number;
  file_sha256: string;
  remote_path: string;
  file_mode?: string | null;
  backup_if_exists: boolean;
  target_env: EnvTag;
  itsm_connector_id?: string | null;
  itsm_ticket_id?: string | null;
  change_gate_snapshot?: ChangeGateVerifyResponse | null;
  status: string;
  created_by?: string | null;
  created_at: string;
  finished_at?: string | null;
  host_tasks: FileTransferHostTask[];
}

export interface ScheduledJob {
  id: string;
  name: string;
  description?: string | null;
  job_type: "script" | "workflow";
  script_version_id?: string | null;
  script_name?: string | null;
  script_version_label?: string | null;
  workflow_template_id?: string | null;
  workflow_name?: string | null;
  host_ids: string[];
  host_names: string[];
  target_env: EnvTag;
  input_params: Record<string, unknown>;
  cron_expr: string;
  is_inspection: boolean;
  enabled: boolean;
  last_run_at?: string | null;
  next_run_at?: string | null;
  last_execution_id?: string | null;
  created_by?: string | null;
  created_at: string;
  updated_at: string;
}

export interface InspectionReport {
  id: string;
  scheduled_job_id?: string | null;
  execution_id?: string | null;
  title: string;
  target_env: EnvTag;
  total_hosts: number;
  healthy_hosts: number;
  unhealthy_hosts: number;
  health_score: number;
  summary_markdown: string;
  host_items: Array<{
    host_id: string;
    hostname: string;
    env_tag: EnvTag;
    status: string;
    exit_code: number | null;
    excerpt: string;
  }>;
  created_by?: string | null;
  created_at: string;
}

export interface ScriptTemplateItem {
  key: string;
  name: string;
  title: string;
  group: string;
  description: string;
  category: ScriptCategory;
  language: ScriptLanguage;
  os_family: OsFamily;
  access_mode: AccessMode;
  tags: string[];
  params_schema: { parameters: ScriptParamItem[] };
  content: string;
  rollback_content: string;
}

export interface WorkflowTemplatePreset {
  key: string;
  name: string;
  description: string;
  category: string;
  dag_definition: { nodes: DAGNodeDef[]; edges: DAGEdgeDef[] };
}

export interface LiveToolStep {
  step: number;
  tool_id: string;
  label?: string;
  ok?: boolean;
  duration_ms?: number;
  summary?: string;
}

// ==================== V2.0-B: Knowledge Base RAG, AI Agents & ChatOps ====================

export type KnowledgeDocStatus = "PENDING_REVIEW" | "PUBLISHED" | "ARCHIVED";

export interface KnowledgeBase {
  id: string;
  name: string;
  description?: string | null;
  category: string;
  is_builtin: boolean;
  doc_count: number;
  published_doc_count: number;
  pending_doc_count: number;
  chunk_count: number;
  bound_agent_count: number;
  created_by?: string | null;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeDocument {
  id: string;
  kb_id: string;
  kb_name?: string | null;
  title: string;
  source_type: "upload" | "manual" | "postmortem_feedback";
  source_ref_id?: string | null;
  status: KnowledgeDocStatus;
  content: string;
  chunk_count: number;
  created_by?: string | null;
  reviewed_by?: string | null;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeSearchHit {
  chunk_id: string;
  doc_id: string;
  doc_title: string;
  kb_id: string;
  kb_name: string;
  score: number;
  excerpt: string;
  content: string;
}

export interface KnowledgeSearchResponse {
  mode: "hybrid_vector" | "offline_keyword";
  total_hits: number;
  items: KnowledgeSearchHit[];
}

export interface AIAgent {
  id: string;
  slug: string;
  name: string;
  description?: string | null;
  role_badge: string;
  system_prompt: string;
  bound_kb_ids: string[];
  allowed_tool_categories: string[];
  allow_readonly_script_exec: boolean;
  quick_prompts: string[];
  is_builtin: boolean;
  enabled: boolean;
  created_by?: string | null;
  created_at: string;
  updated_at: string;
}

export type NotificationChannelType = "feishu" | "wecom" | "dingtalk" | "generic_webhook";

export interface NotificationChannel {
  id: string;
  name: string;
  channel_type: NotificationChannelType;
  connection_mode: "live" | "demo_mock";
  webhook_url_masked: string;
  has_sign_secret: boolean;
  subscribed_events: string[];
  enabled: boolean;
  created_by?: string | null;
  created_at: string;
  updated_at: string;
}

export interface NotificationLog {
  id: string;
  channel_id?: string | null;
  channel_name: string;
  channel_type: string;
  event_type: string;
  title: string;
  status: "SUCCESS" | "FAILED" | "DEMO_SIMULATED";
  duration_ms: number;
  error_message?: string | null;
  payload_preview: Record<string, unknown>;
  created_at: string;
}
