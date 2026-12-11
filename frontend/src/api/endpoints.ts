import { apiClient, getStoredToken } from "./client";
import type {
  AccessMode,
  AIAgent,
  AIAuditScriptResponse,
  AIChatMessage,
  AIChatSession,
  AIGenerateScriptResponse,
  AlertListResponse,
  AssetSyncPipeline,
  AssetSyncRun,
  AssetSyncTargetType,
  AuditLogListResponse,
  AuditStats,
  AuthType,
  BatchProbeResponse,
  ChangeGateVerifyResponse,
  ChatContextType,
  ChatTurnResponse,
  CicdOverviewResponse,
  ConflictPolicy,
  ConnectionMode,
  CopilotActionCard,
  Credential,
  DAGEdgeDef,
  DAGNodeDef,
  DashboardSummary,
  EnvTag,
  ExecutionFailureAnalysis,
  ExecutionListResponse,
  ExecutionStatus,
  ExecutionType,
  FileTransferJob,
  Host,
  HostListResponse,
  HostMetricsSeriesResponse,
  HostProbeResult,
  HostStatus,
  InspectionReport,
  ITSMConnector,
  ITSMConnectorType,
  ITSMTicketType,
  JobExecution,
  KBCitationItem,
  KnowledgeBase,
  KnowledgeDocument,
  KnowledgeSearchResponse,
  LLMProvider,
  LLMProviderTestResult,
  LogSearchResponse,
  MCPConnector,
  MCPConnectorCategory,
  MCPConnectorTestResult,
  MCPConnectorType,
  MCPToolInvokeResult,
  MCPToolSchema,
  MockITSMTicket,
  MonitoringOverview,
  NLWorkflowGenerateResponse,
  NotificationChannel,
  NotificationChannelType,
  NotificationLog,
  OsFamily,
  ReadOnlyToolCatalog,
  ScheduledJob,
  ScriptAssetDetail,
  ScriptAssetSummary,
  ScriptCategory,
  ScriptLanguage,
  ScriptParamItem,
  ScriptSourceType,
  ScriptStatus,
  ScriptTemplateItem,
  ScriptVersion,
  StaticScanResult,
  TerminalSession,
  TerminalTicketResponse,
  TokenResponse,
  TopologyResponse,
  UnifiedAlert,
  User,
  UserRole,
  WorkflowTemplate,
  WorkflowTemplatePreset,
} from "../types/api";

export const authApi = {
  login: async (username: string, password: string): Promise<TokenResponse> => {
    const { data } = await apiClient.post<TokenResponse>("/auth/login", { username, password });
    return data;
  },
  me: async (): Promise<User> => {
    const { data } = await apiClient.get<User>("/auth/me");
    return data;
  },
  logout: async (): Promise<void> => {
    await apiClient.post("/auth/logout");
  },
};

export const usersApi = {
  list: async (): Promise<User[]> => {
    const { data } = await apiClient.get<User[]>("/users");
    return data;
  },
  create: async (payload: {
    username: string;
    password: string;
    display_name: string;
    role: UserRole;
    is_active: boolean;
  }): Promise<User> => {
    const { data } = await apiClient.post<User>("/users", payload);
    return data;
  },
  update: async (
    id: string,
    payload: {
      display_name?: string;
      role?: UserRole;
      is_active?: boolean;
      password?: string;
    },
  ): Promise<User> => {
    const { data } = await apiClient.patch<User>(`/users/${id}`, payload);
    return data;
  },
};

export const credentialsApi = {
  list: async (): Promise<Credential[]> => {
    const { data } = await apiClient.get<Credential[]>("/credentials");
    return data;
  },
  create: async (payload: {
    name: string;
    description?: string;
    auth_type: AuthType;
    username: string;
    secret: string;
  }): Promise<Credential> => {
    const { data } = await apiClient.post<Credential>("/credentials", payload);
    return data;
  },
  update: async (
    id: string,
    payload: {
      name?: string;
      description?: string;
      auth_type?: AuthType;
      username?: string;
      secret?: string;
    },
  ): Promise<Credential> => {
    const { data } = await apiClient.patch<Credential>(`/credentials/${id}`, payload);
    return data;
  },
  remove: async (id: string): Promise<void> => {
    await apiClient.delete(`/credentials/${id}`);
  },
};

export const hostsApi = {
  list: async (params?: {
    env_tag?: EnvTag;
    status?: HostStatus;
    os_family?: OsFamily;
    q?: string;
    page?: number;
    page_size?: number;
  }): Promise<HostListResponse> => {
    const { data } = await apiClient.get<HostListResponse>("/hosts", { params });
    return data;
  },
  create: async (payload: {
    ci_id: string;
    hostname: string;
    ip: string;
    port: number;
    os_family: OsFamily;
    os_distro?: string;
    env_tag: EnvTag;
    credential_id?: string | null;
    tags?: Record<string, string>;
  }): Promise<Host> => {
    const { data } = await apiClient.post<Host>("/hosts", payload);
    return data;
  },
  update: async (
    id: string,
    payload: {
      hostname?: string;
      ip?: string;
      port?: number;
      os_family?: OsFamily;
      os_distro?: string;
      env_tag?: EnvTag;
      credential_id?: string | null;
      clear_credential?: boolean;
      tags?: Record<string, string>;
    },
  ): Promise<Host> => {
    const { data } = await apiClient.patch<Host>(`/hosts/${id}`, payload);
    return data;
  },
  remove: async (id: string): Promise<void> => {
    await apiClient.delete(`/hosts/${id}`);
  },
  testConnection: async (id: string): Promise<HostProbeResult> => {
    const { data } = await apiClient.post<HostProbeResult>(`/hosts/${id}/test-connection`);
    return data;
  },
  batchTestConnection: async (hostIds: string[] = []): Promise<BatchProbeResponse> => {
    const { data } = await apiClient.post<BatchProbeResponse>("/hosts/batch-test-connection", {
      host_ids: hostIds,
    });
    return data;
  },
};

export const dashboardApi = {
  summary: async (): Promise<DashboardSummary> => {
    const { data } = await apiClient.get<DashboardSummary>("/dashboard/summary");
    return data;
  },
};

export const scriptsApi = {
  list: async (params?: {
    category?: ScriptCategory;
    language?: ScriptLanguage;
    access_mode?: AccessMode;
    status?: ScriptStatus;
    q?: string;
  }): Promise<ScriptAssetSummary[]> => {
    const { data } = await apiClient.get<ScriptAssetSummary[]>("/scripts", { params });
    return data;
  },
  get: async (assetId: string): Promise<ScriptAssetDetail> => {
    const { data } = await apiClient.get<ScriptAssetDetail>(`/scripts/${assetId}`);
    return data;
  },
  create: async (payload: {
    name: string;
    description?: string;
    category: ScriptCategory;
    language: ScriptLanguage;
    os_family: OsFamily;
    access_mode: AccessMode;
    content: string;
    rollback_content?: string;
    params_schema?: { parameters: ScriptParamItem[] };
    source_type?: ScriptSourceType;
  }): Promise<ScriptAssetDetail> => {
    const { data } = await apiClient.post<ScriptAssetDetail>("/scripts", payload);
    return data;
  },
  remove: async (assetId: string): Promise<void> => {
    await apiClient.delete(`/scripts/${assetId}`);
  },
  deriveVersion: async (
    assetId: string,
    payload: {
      base_version_id?: string;
      content?: string;
      rollback_content?: string;
      params_schema?: { parameters: ScriptParamItem[] };
      source_type?: ScriptSourceType;
    },
  ): Promise<ScriptVersion> => {
    const { data } = await apiClient.post<ScriptVersion>(`/scripts/${assetId}/versions`, payload);
    return data;
  },
  updateVersion: async (
    assetId: string,
    versionId: string,
    payload: {
      content: string;
      rollback_content?: string | null;
      params_schema?: { parameters: ScriptParamItem[] };
    },
  ): Promise<ScriptVersion> => {
    const { data } = await apiClient.put<ScriptVersion>(
      `/scripts/${assetId}/versions/${versionId}`,
      payload,
    );
    return data;
  },
  submitReview: async (assetId: string, versionId: string): Promise<ScriptVersion> => {
    const { data } = await apiClient.post<ScriptVersion>(
      `/scripts/${assetId}/versions/${versionId}/submit-review`,
    );
    return data;
  },
  review: async (
    assetId: string,
    versionId: string,
    payload: { decision: "approve" | "reject"; comment?: string },
  ): Promise<ScriptVersion> => {
    const { data } = await apiClient.post<ScriptVersion>(
      `/scripts/${assetId}/versions/${versionId}/review`,
      payload,
    );
    return data;
  },
  publish: async (assetId: string, versionId: string): Promise<ScriptVersion> => {
    const { data } = await apiClient.post<ScriptVersion>(
      `/scripts/${assetId}/versions/${versionId}/publish`,
    );
    return data;
  },
  verifyNonProd: async (
    assetId: string,
    versionId: string,
    executionId: string,
  ): Promise<ScriptVersion> => {
    const { data } = await apiClient.post<ScriptVersion>(
      `/scripts/${assetId}/versions/${versionId}/verify-non-prod`,
      { execution_id: executionId },
    );
    return data;
  },
  staticScan: async (
    content: string,
    language: ScriptLanguage,
    rollback_content?: string,
  ): Promise<StaticScanResult> => {
    const { data } = await apiClient.post<StaticScanResult>("/scripts/static-scan", {
      content,
      rollback_content: rollback_content ?? "",
      language,
    });
    return data;
  },
  listTemplates: async (params?: {
    group?: string;
    os_family?: string;
    q?: string;
  }): Promise<ScriptTemplateItem[]> => {
    const { data } = await apiClient.get<ScriptTemplateItem[]>("/scripts/templates", { params });
    return data;
  },
  cloneTemplate: async (templateKey: string, name?: string): Promise<ScriptAssetDetail> => {
    const { data } = await apiClient.post<ScriptAssetDetail>(
      `/scripts/templates/${encodeURIComponent(templateKey)}/clone`,
      name ? { name } : {},
    );
    return data;
  },
  devSandboxRun: async (
    assetId: string,
    versionId: string,
    payload: {
      host_ids: string[];
      input_params?: Record<string, unknown>;
      confirm_high_risk?: boolean;
      timeout_sec?: number;
    },
  ): Promise<JobExecution> => {
    const { data } = await apiClient.post<JobExecution>(
      `/scripts/${assetId}/versions/${versionId}/dev-sandbox-run`,
      payload,
    );
    return data;
  },
};

export const llmProvidersApi = {
  list: async (): Promise<LLMProvider[]> => {
    const { data } = await apiClient.get<LLMProvider[]>("/llm-providers");
    return data;
  },
  create: async (payload: {
    name: string;
    base_url: string;
    api_key?: string;
    model_name: string;
    is_default: boolean;
    enabled: boolean;
  }): Promise<LLMProvider> => {
    const { data } = await apiClient.post<LLMProvider>("/llm-providers", payload);
    return data;
  },
  update: async (
    id: string,
    payload: {
      name?: string;
      base_url?: string;
      api_key?: string;
      clear_api_key?: boolean;
      model_name?: string;
      is_default?: boolean;
      enabled?: boolean;
    },
  ): Promise<LLMProvider> => {
    const { data } = await apiClient.patch<LLMProvider>(`/llm-providers/${id}`, payload);
    return data;
  },
  remove: async (id: string): Promise<void> => {
    await apiClient.delete(`/llm-providers/${id}`);
  },
  test: async (id: string): Promise<LLMProviderTestResult> => {
    const { data } = await apiClient.post<LLMProviderTestResult>(`/llm-providers/${id}/test`);
    return data;
  },
};

export const aiApi = {
  generateScript: async (payload: {
    requirement: string;
    host_id?: string | null;
    language: ScriptLanguage;
    os_family: OsFamily;
    access_mode: AccessMode;
  }): Promise<AIGenerateScriptResponse> => {
    const { data } = await apiClient.post<AIGenerateScriptResponse>("/ai/generate-script", payload);
    return data;
  },
  auditScript: async (versionId: string): Promise<AIAuditScriptResponse> => {
    const { data } = await apiClient.post<AIAuditScriptResponse>(`/ai/audit-script/${versionId}`);
    return data;
  },
  generateWorkflow: async (payload: {
    requirement: string;
    preferred_host_ids?: string[];
    include_approval_gate?: boolean;
  }): Promise<NLWorkflowGenerateResponse> => {
    const { data } = await apiClient.post<NLWorkflowGenerateResponse>("/ai/generate-workflow", payload);
    return data;
  },
  analyzeExecutionFailure: async (
    executionId: string,
    forceRefresh = false,
  ): Promise<ExecutionFailureAnalysis> => {
    const { data } = await apiClient.post<ExecutionFailureAnalysis>(
      `/ai/analyze-execution-failure/${executionId}`,
      { force_refresh: forceRefresh },
    );
    return data;
  },
};

export const copilotApi = {
  readonlyTools: async (agentId?: string): Promise<ReadOnlyToolCatalog> => {
    const { data } = await apiClient.get<ReadOnlyToolCatalog>("/ai-copilot/readonly-tools", {
      params: agentId ? { agent_id: agentId } : undefined,
    });
    return data;
  },
  listSessions: async (): Promise<AIChatSession[]> => {
    const { data } = await apiClient.get<AIChatSession[]>("/ai-copilot/sessions");
    return data;
  },
  createSession: async (payload: {
    title?: string;
    context_type?: ChatContextType;
    context_id?: string | null;
    agent_id?: string | null;
  }): Promise<AIChatSession> => {
    const { data } = await apiClient.post<AIChatSession>("/ai-copilot/sessions", payload);
    return data;
  },
  deleteSession: async (sessionId: string): Promise<void> => {
    await apiClient.delete(`/ai-copilot/sessions/${sessionId}`);
  },
  listMessages: async (sessionId: string): Promise<AIChatMessage[]> => {
    const { data } = await apiClient.get<AIChatMessage[]>(`/ai-copilot/sessions/${sessionId}/messages`);
    return data;
  },
  sendMessage: async (sessionId: string, content: string): Promise<ChatTurnResponse> => {
    const { data } = await apiClient.post<ChatTurnResponse>(
      `/ai-copilot/sessions/${sessionId}/messages`,
      { content },
    );
    return data;
  },
  streamMessage: async (
    sessionId: string,
    content: string,
    handlers: {
      onToolStart?: (ev: { step: number; tool_id: string; label: string }) => void;
      onToolDone?: (ev: {
        step: number;
        tool_id: string;
        ok: boolean;
        duration_ms: number;
        summary: string;
      }) => void;
      onToken?: (ev: { delta: string }) => void;
      onCitations?: (ev: { kb_citations: KBCitationItem[] }) => void;
      onCards?: (ev: { action_cards: CopilotActionCard[] }) => void;
      onDone?: (ev: {
        user_message_id: string;
        assistant_message_id: string;
        mode: string;
        model_name: string;
        created_at: string;
      }) => void;
    },
  ): Promise<void> => {
    const token = getStoredToken();
    const resp = await fetch(`/api/v1/ai-copilot/sessions/${sessionId}/messages/stream`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify({ content }),
    });
    if (!resp.ok || !resp.body) {
      if (resp.status === 401) {
        localStorage.removeItem("aiops_access_token");
        if (window.location.pathname !== "/login") {
          window.location.href = "/login";
        }
      }
      let detail = `HTTP ${resp.status}`;
      try {
        const j = (await resp.json()) as { detail?: string };
        if (j?.detail) detail = j.detail;
      } catch {
        // ignore
      }
      throw new Error(detail);
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    const dispatchBlock = (block: string) => {
      const lines = block.split(/\r?\n/);
      let evName = "message";
      const dataLines: string[] = [];
      for (const ln of lines) {
        if (ln.startsWith("event:")) evName = ln.slice(6).trim();
        else if (ln.startsWith("data:")) dataLines.push(ln.slice(5).trim());
      }
      if (dataLines.length === 0) return;
      let parsed: Record<string, unknown>;
      try {
        parsed = JSON.parse(dataLines.join("\n")) as Record<string, unknown>;
      } catch {
        return;
      }
      if (evName === "tool_start") handlers.onToolStart?.(parsed as never);
      else if (evName === "tool_done") handlers.onToolDone?.(parsed as never);
      else if (evName === "token") handlers.onToken?.(parsed as never);
      else if (evName === "citations") handlers.onCitations?.(parsed as never);
      else if (evName === "cards") handlers.onCards?.(parsed as never);
      else if (evName === "done") handlers.onDone?.(parsed as never);
    };

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split(/\r?\n\r?\n/);
      buffer = parts.pop() ?? "";
      for (const part of parts) {
        if (part.trim()) dispatchBlock(part);
      }
    }
    if (buffer.trim()) {
      dispatchBlock(buffer);
    }
  },
};

export const executionsApi = {
  list: async (params?: {
    status?: ExecutionStatus;
    target_env?: EnvTag;
    exec_type?: ExecutionType;
    page?: number;
    page_size?: number;
  }): Promise<ExecutionListResponse> => {
    const { data } = await apiClient.get<ExecutionListResponse>("/executions", { params });
    return data;
  },
  get: async (id: string): Promise<JobExecution> => {
    const { data } = await apiClient.get<JobExecution>(`/executions/${id}`);
    return data;
  },
  create: async (payload: {
    script_version_id: string;
    host_ids: string[];
    input_params?: Record<string, unknown>;
    confirm_high_risk?: boolean;
    timeout_sec?: number;
    itsm_connector_id?: string | null;
    itsm_ticket_id?: string | null;
  }): Promise<JobExecution> => {
    const { data } = await apiClient.post<JobExecution>("/executions", payload);
    return data;
  },
  cancel: async (id: string): Promise<void> => {
    await apiClient.post(`/executions/${id}/cancel`);
  },
  approveNode: async (
    executionId: string,
    nodeId: string,
    payload: { decision: "approve" | "reject"; comment?: string },
  ): Promise<JobExecution> => {
    const { data } = await apiClient.post<JobExecution>(
      `/executions/${executionId}/nodes/${nodeId}/approve`,
      payload,
    );
    return data;
  },
  createWsTicket: async (id: string): Promise<{ ticket: string; expires_in: number }> => {
    const { data } = await apiClient.post<{ ticket: string; expires_in: number }>(
      `/executions/${id}/ws-ticket`,
    );
    return data;
  },
};

export const workflowsApi = {
  list: async (): Promise<WorkflowTemplate[]> => {
    const { data } = await apiClient.get<WorkflowTemplate[]>("/workflows");
    return data;
  },
  get: async (id: string): Promise<WorkflowTemplate> => {
    const { data } = await apiClient.get<WorkflowTemplate>(`/workflows/${id}`);
    return data;
  },
  create: async (payload: {
    name: string;
    description?: string;
    dag_definition: { nodes: DAGNodeDef[]; edges: DAGEdgeDef[] };
  }): Promise<WorkflowTemplate> => {
    const { data } = await apiClient.post<WorkflowTemplate>("/workflows", payload);
    return data;
  },
  update: async (
    id: string,
    payload: {
      description?: string;
      dag_definition?: { nodes: DAGNodeDef[]; edges: DAGEdgeDef[] };
    },
  ): Promise<WorkflowTemplate> => {
    const { data } = await apiClient.put<WorkflowTemplate>(`/workflows/${id}`, payload);
    return data;
  },
  remove: async (id: string): Promise<void> => {
    await apiClient.delete(`/workflows/${id}`);
  },
  publish: async (id: string): Promise<WorkflowTemplate> => {
    const { data } = await apiClient.post<WorkflowTemplate>(`/workflows/${id}/publish`);
    return data;
  },
  execute: async (
    id: string,
    payload: {
      inputs?: Record<string, unknown>;
      override_host_ids?: string[] | null;
      confirm_high_risk?: boolean;
      timeout_sec?: number;
      itsm_connector_id?: string | null;
      itsm_ticket_id?: string | null;
    },
  ): Promise<JobExecution> => {
    const { data } = await apiClient.post<JobExecution>(`/workflows/${id}/execute`, payload);
    return data;
  },
  listTemplates: async (): Promise<WorkflowTemplatePreset[]> => {
    const { data } = await apiClient.get<WorkflowTemplatePreset[]>("/workflows/templates");
    return data;
  },
  cloneTemplate: async (templateKey: string): Promise<WorkflowTemplate> => {
    const { data } = await apiClient.post<WorkflowTemplate>(
      `/workflows/templates/${encodeURIComponent(templateKey)}/clone`,
    );
    return data;
  },
};

export const itsmApi = {
  presets: async (): Promise<Record<string, Record<string, unknown>>> => {
    const { data } = await apiClient.get<Record<string, Record<string, unknown>>>("/itsm/presets");
    return data;
  },
  listConnectors: async (): Promise<ITSMConnector[]> => {
    const { data } = await apiClient.get<ITSMConnector[]>("/itsm/connectors");
    return data;
  },
  createConnector: async (payload: {
    name: string;
    connector_type: ITSMConnectorType;
    base_url: string;
    auth_config?: Record<string, unknown>;
    webhook_secret?: string;
    field_mapping?: Record<string, unknown>;
    is_default: boolean;
    enabled: boolean;
  }): Promise<ITSMConnector> => {
    const { data } = await apiClient.post<ITSMConnector>("/itsm/connectors", payload);
    return data;
  },
  updateConnector: async (
    id: string,
    payload: {
      name?: string;
      connector_type?: ITSMConnectorType;
      base_url?: string;
      auth_config?: Record<string, unknown>;
      webhook_secret?: string;
      field_mapping?: Record<string, unknown>;
      is_default?: boolean;
      enabled?: boolean;
    },
  ): Promise<ITSMConnector> => {
    const { data } = await apiClient.patch<ITSMConnector>(`/itsm/connectors/${id}`, payload);
    return data;
  },
  deleteConnector: async (id: string): Promise<void> => {
    await apiClient.delete(`/itsm/connectors/${id}`);
  },
  listMockTickets: async (): Promise<MockITSMTicket[]> => {
    const { data } = await apiClient.get<MockITSMTicket[]>("/itsm/mock-tickets");
    return data;
  },
  createMockTicket: async (payload: {
    ticket_no: string;
    ticket_type: ITSMTicketType;
    title: string;
    status: string;
    window_start: string;
    window_end: string;
    related_ci_ids: string[];
  }): Promise<MockITSMTicket> => {
    const { data } = await apiClient.post<MockITSMTicket>("/itsm/mock-tickets", payload);
    return data;
  },
  updateMockTicket: async (
    id: string,
    payload: {
      title?: string;
      status?: string;
      window_start?: string;
      window_end?: string;
      related_ci_ids?: string[];
    },
  ): Promise<MockITSMTicket> => {
    const { data } = await apiClient.patch<MockITSMTicket>(`/itsm/mock-tickets/${id}`, payload);
    return data;
  },
  deleteMockTicket: async (id: string): Promise<void> => {
    await apiClient.delete(`/itsm/mock-tickets/${id}`);
  },
  verifyChangeGate: async (payload: {
    connector_id?: string | null;
    ticket_no: string;
    target_ci_ids: string[];
  }): Promise<ChangeGateVerifyResponse> => {
    const { data } = await apiClient.post<ChangeGateVerifyResponse>(
      "/itsm/verify-change-gate",
      payload,
    );
    return data;
  },
  triggerWebhook: async (
    connectorId: string,
    token: string,
    payload: {
      external_ticket_id: string;
      ticket_type: ITSMTicketType;
      target_workflow_id: string;
      targets: { ci_ids: string[]; env?: string };
      inputs?: Record<string, unknown>;
      requested_by?: string;
    },
  ): Promise<{ execution_id: string; workflow_name: string; status: string }> => {
    const { data } = await apiClient.post(
      `/integrations/itsm/${connectorId}/trigger`,
      payload,
      { headers: { "X-ITSM-Token": token } },
    );
    return data;
  },
};

export const auditApi = {
  stats: async (): Promise<AuditStats> => {
    const { data } = await apiClient.get<AuditStats>("/audit/stats");
    return data;
  },
  list: async (params?: {
    action?: string;
    env_tag?: EnvTag;
    risk_level?: string;
    q?: string;
    page?: number;
    page_size?: number;
  }): Promise<AuditLogListResponse> => {
    const { data } = await apiClient.get<AuditLogListResponse>("/audit/logs", { params });
    return data;
  },
};

export const mcpApi = {
  listConnectors: async (params?: {
    category?: MCPConnectorCategory;
    connector_type?: MCPConnectorType;
  }): Promise<MCPConnector[]> => {
    const { data } = await apiClient.get<MCPConnector[]>("/mcp/connectors", { params });
    return data;
  },
  createConnector: async (payload: {
    name: string;
    category: MCPConnectorCategory;
    connector_type: MCPConnectorType;
    connection_mode: ConnectionMode;
    base_url: string;
    external_ui_url?: string;
    auth_config?: Record<string, unknown>;
    webhook_secret?: string;
    extra_config?: Record<string, unknown>;
    enabled?: boolean;
  }): Promise<MCPConnector> => {
    const { data } = await apiClient.post<MCPConnector>("/mcp/connectors", payload);
    return data;
  },
  updateConnector: async (
    id: string,
    payload: {
      name?: string;
      category?: MCPConnectorCategory;
      connector_type?: MCPConnectorType;
      connection_mode?: ConnectionMode;
      base_url?: string;
      external_ui_url?: string;
      auth_config?: Record<string, unknown>;
      clear_auth_config?: boolean;
      webhook_secret?: string;
      clear_webhook_secret?: boolean;
      extra_config?: Record<string, unknown>;
      enabled?: boolean;
    },
  ): Promise<MCPConnector> => {
    const { data } = await apiClient.patch<MCPConnector>(`/mcp/connectors/${id}`, payload);
    return data;
  },
  deleteConnector: async (id: string): Promise<void> => {
    await apiClient.delete(`/mcp/connectors/${id}`);
  },
  testConnector: async (id: string): Promise<MCPConnectorTestResult> => {
    const { data } = await apiClient.post<MCPConnectorTestResult>(`/mcp/connectors/${id}/test`);
    return data;
  },
  listTools: async (params?: {
    category?: string;
    permission_level?: string;
    connector_id?: string;
  }): Promise<MCPToolSchema[]> => {
    const { data } = await apiClient.get<MCPToolSchema[]>("/mcp/tools", { params });
    return data;
  },
  invokeTool: async (payload: {
    connector_id: string;
    tool_name: string;
    arguments?: Record<string, unknown>;
  }): Promise<MCPToolInvokeResult> => {
    const { data } = await apiClient.post<MCPToolInvokeResult>("/mcp/tools/invoke", payload);
    return data;
  },
};

export const observabilityApi = {
  monitoringOverview: async (): Promise<MonitoringOverview> => {
    const { data } = await apiClient.get<MonitoringOverview>("/observability/monitoring/overview");
    return data;
  },
  listAlerts: async (params?: {
    severity?: string;
    status?: string;
    env_tag?: string;
    source_type?: string;
    q?: string;
    page?: number;
    page_size?: number;
  }): Promise<AlertListResponse> => {
    const { data } = await apiClient.get<AlertListResponse>("/observability/alerts", { params });
    return data;
  },
  ackAlert: async (id: string, comment?: string): Promise<UnifiedAlert> => {
    const { data } = await apiClient.post<UnifiedAlert>(`/observability/alerts/${id}/ack`, { comment });
    return data;
  },
  searchLogs: async (payload: {
    connector_id?: string | null;
    index?: string;
    keyword?: string;
    level?: string;
    hostname?: string;
    minutes?: number;
    size?: number;
  }): Promise<LogSearchResponse> => {
    const { data } = await apiClient.post<LogSearchResponse>("/observability/logs/search", payload);
    return data;
  },
  listCicdPipelines: async (): Promise<CicdOverviewResponse> => {
    const { data } = await apiClient.get<CicdOverviewResponse>("/observability/cicd/pipelines");
    return data;
  },
  triggerCicd: async (payload: {
    connector_id: string;
    target: string;
    ref?: string;
    parameters?: Record<string, unknown>;
  }): Promise<MCPToolInvokeResult> => {
    const { data } = await apiClient.post<MCPToolInvokeResult>("/observability/cicd/trigger", payload);
    return data;
  },
  hostMetrics: async (
    hostId: string,
    window: "15m" | "1h" | "6h" | "24h" = "1h",
  ): Promise<HostMetricsSeriesResponse> => {
    const { data } = await apiClient.get<HostMetricsSeriesResponse>(
      `/observability/hosts/${hostId}/metrics`,
      { params: { window } },
    );
    return data;
  },
  sampleHostNow: async (hostId: string): Promise<{ sampled: boolean; message?: string }> => {
    const { data } = await apiClient.post<{ sampled: boolean; message?: string }>(
      `/observability/hosts/${hostId}/sample-now`,
    );
    return data;
  },
  topology: async (): Promise<TopologyResponse> => {
    const { data } = await apiClient.get<TopologyResponse>("/observability/topology");
    return data;
  },
};

export const assetBridgeApi = {
  listPipelines: async (): Promise<AssetSyncPipeline[]> => {
    const { data } = await apiClient.get<AssetSyncPipeline[]>("/asset-bridge/pipelines");
    return data;
  },
  createPipeline: async (payload: {
    name: string;
    description?: string;
    source_connector_id: string;
    target_type: AssetSyncTargetType;
    target_connector_id?: string | null;
    field_mapping: Record<string, string>;
    env_tag_rules: Array<{ match_field: string; regex: string; env_tag: EnvTag }>;
    conflict_policy: ConflictPolicy;
    enabled?: boolean;
  }): Promise<AssetSyncPipeline> => {
    const { data } = await apiClient.post<AssetSyncPipeline>("/asset-bridge/pipelines", payload);
    return data;
  },
  updatePipeline: async (
    id: string,
    payload: {
      name?: string;
      description?: string;
      source_connector_id?: string;
      target_type?: AssetSyncTargetType;
      target_connector_id?: string | null;
      field_mapping?: Record<string, string>;
      env_tag_rules?: Array<{ match_field: string; regex: string; env_tag: EnvTag }>;
      conflict_policy?: ConflictPolicy;
      enabled?: boolean;
    },
  ): Promise<AssetSyncPipeline> => {
    const { data } = await apiClient.patch<AssetSyncPipeline>(`/asset-bridge/pipelines/${id}`, payload);
    return data;
  },
  deletePipeline: async (id: string): Promise<void> => {
    await apiClient.delete(`/asset-bridge/pipelines/${id}`);
  },
  dryRun: async (pipelineId: string): Promise<AssetSyncRun> => {
    const { data } = await apiClient.post<AssetSyncRun>(`/asset-bridge/pipelines/${pipelineId}/dry-run`);
    return data;
  },
  commitRun: async (runId: string): Promise<AssetSyncRun> => {
    const { data } = await apiClient.post<AssetSyncRun>(`/asset-bridge/runs/${runId}/commit`);
    return data;
  },
  listRuns: async (pipelineId?: string): Promise<AssetSyncRun[]> => {
    const { data } = await apiClient.get<AssetSyncRun[]>("/asset-bridge/runs", {
      params: pipelineId ? { pipeline_id: pipelineId } : undefined,
    });
    return data;
  },
  getRun: async (runId: string): Promise<AssetSyncRun> => {
    const { data } = await apiClient.get<AssetSyncRun>(`/asset-bridge/runs/${runId}`);
    return data;
  },
};

export const terminalApi = {
  createTicket: async (
    hostId: string,
    confirmPrdAccess = false,
  ): Promise<TerminalTicketResponse> => {
    const { data } = await apiClient.post<TerminalTicketResponse>(
      `/hosts/${hostId}/terminal-ticket`,
      { confirm_prd_access: confirmPrdAccess },
    );
    return data;
  },
  listSessions: async (hostId?: string): Promise<TerminalSession[]> => {
    const { data } = await apiClient.get<TerminalSession[]>("/terminal/sessions", {
      params: hostId ? { host_id: hostId } : undefined,
    });
    return data;
  },
};

export const fileTransferApi = {
  list: async (): Promise<FileTransferJob[]> => {
    const { data } = await apiClient.get<FileTransferJob[]>("/file-transfers");
    return data;
  },
  get: async (jobId: string): Promise<FileTransferJob> => {
    const { data } = await apiClient.get<FileTransferJob>(`/file-transfers/${jobId}`);
    return data;
  },
  distribute: async (formData: FormData): Promise<FileTransferJob> => {
    const { data } = await apiClient.post<FileTransferJob>("/file-transfers/distribute", formData, {
      headers: { "Content-Type": "multipart/form-data" },
    });
    return data;
  },
  fetchFile: async (hostId: string, remotePath: string): Promise<{ blob: Blob; filename: string; sha256: string }> => {
    const resp = await apiClient.post(
      "/file-transfers/fetch",
      { host_id: hostId, remote_path: remotePath },
      { responseType: "blob" },
    );
    const disp = String(resp.headers["content-disposition"] || "");
    const m = /filename\*=UTF-8''([^;]+)/i.exec(disp);
    const filename = m ? decodeURIComponent(m[1]) : remotePath.split("/").pop() || "download.bin";
    const sha256 = String(resp.headers["x-file-sha256"] || "");
    return { blob: resp.data as Blob, filename, sha256 };
  },
};

export const schedulesApi = {
  list: async (): Promise<ScheduledJob[]> => {
    const { data } = await apiClient.get<ScheduledJob[]>("/schedules");
    return data;
  },
  create: async (payload: {
    name: string;
    description?: string;
    job_type: "script" | "workflow";
    script_version_id?: string | null;
    workflow_template_id?: string | null;
    host_ids: string[];
    input_params?: Record<string, unknown>;
    cron_expr: string;
    is_inspection?: boolean;
    enabled?: boolean;
  }): Promise<ScheduledJob> => {
    const { data } = await apiClient.post<ScheduledJob>("/schedules", payload);
    return data;
  },
  toggle: async (id: string): Promise<ScheduledJob> => {
    const { data } = await apiClient.post<ScheduledJob>(`/schedules/${id}/toggle`);
    return data;
  },
  remove: async (id: string): Promise<void> => {
    await apiClient.delete(`/schedules/${id}`);
  },
  trigger: async (
    id: string,
    wait = true,
  ): Promise<{ execution_id: string; status: string; report: InspectionReport | null }> => {
    const { data } = await apiClient.post<{
      execution_id: string;
      status: string;
      report: InspectionReport | null;
    }>(`/schedules/${id}/trigger`, null, { params: { wait } });
    return data;
  },
};

export const inspectionReportsApi = {
  list: async (): Promise<InspectionReport[]> => {
    const { data } = await apiClient.get<InspectionReport[]>("/inspection-reports");
    return data;
  },
  exportReport: async (reportId: string, format: "md" | "html"): Promise<Blob> => {
    const { data } = await apiClient.get(`/inspection-reports/${reportId}/export`, {
      params: { format },
      responseType: "blob",
    });
    return data as Blob;
  },
};

export const knowledgeApi = {
  listBases: async (): Promise<KnowledgeBase[]> => {
    const { data } = await apiClient.get<KnowledgeBase[]>("/knowledge/bases");
    return data;
  },
  createBase: async (payload: {
    name: string;
    description?: string;
    category?: string;
  }): Promise<KnowledgeBase> => {
    const { data } = await apiClient.post<KnowledgeBase>("/knowledge/bases", payload);
    return data;
  },
  deleteBase: async (kbId: string): Promise<void> => {
    await apiClient.delete(`/knowledge/bases/${kbId}`);
  },
  listDocuments: async (params?: { kb_id?: string; status?: string }): Promise<KnowledgeDocument[]> => {
    const { data } = await apiClient.get<KnowledgeDocument[]>("/knowledge/documents", { params });
    return data;
  },
  createDocument: async (
    kbId: string,
    payload: { title: string; content: string; status?: "PENDING_REVIEW" | "PUBLISHED" },
  ): Promise<KnowledgeDocument> => {
    const { data } = await apiClient.post<KnowledgeDocument>(`/knowledge/bases/${kbId}/documents`, payload);
    return data;
  },
  uploadDocument: async (
    kbId: string,
    file: File,
    title?: string,
    docStatus: "PENDING_REVIEW" | "PUBLISHED" = "PUBLISHED",
  ): Promise<KnowledgeDocument> => {
    const fd = new FormData();
    fd.append("file", file);
    const { data } = await apiClient.post<KnowledgeDocument>(
      `/knowledge/bases/${kbId}/documents/upload`,
      fd,
      {
        params: { ...(title ? { title } : {}), doc_status: docStatus },
        headers: { "Content-Type": "multipart/form-data" },
      },
    );
    return data;
  },
  reviewDocument: async (docId: string, decision: "publish" | "archive"): Promise<KnowledgeDocument> => {
    const { data } = await apiClient.post<KnowledgeDocument>(`/knowledge/documents/${docId}/review`, {
      decision,
    });
    return data;
  },
  deleteDocument: async (docId: string): Promise<void> => {
    await apiClient.delete(`/knowledge/documents/${docId}`);
  },
  search: async (payload: {
    query: string;
    kb_ids?: string[];
    top_k?: number;
  }): Promise<KnowledgeSearchResponse> => {
    const { data } = await apiClient.post<KnowledgeSearchResponse>("/knowledge/search", payload);
    return data;
  },
  submitPostmortem: async (payload: {
    kb_id?: string;
    title: string;
    content: string;
    source_ref_id?: string;
  }): Promise<KnowledgeDocument> => {
    const { data } = await apiClient.post<KnowledgeDocument>("/knowledge/feedback/postmortem", payload);
    return data;
  },
};

export const agentsApi = {
  list: async (): Promise<AIAgent[]> => {
    const { data } = await apiClient.get<AIAgent[]>("/ai-agents");
    return data;
  },
  create: async (payload: {
    slug: string;
    name: string;
    description?: string;
    role_badge?: string;
    system_prompt: string;
    bound_kb_ids?: string[];
    allowed_tool_categories?: string[];
    allow_readonly_script_exec?: boolean;
    quick_prompts?: string[];
    enabled?: boolean;
  }): Promise<AIAgent> => {
    const { data } = await apiClient.post<AIAgent>("/ai-agents", payload);
    return data;
  },
  update: async (
    id: string,
    payload: {
      name?: string;
      description?: string;
      role_badge?: string;
      system_prompt?: string;
      bound_kb_ids?: string[];
      allowed_tool_categories?: string[];
      allow_readonly_script_exec?: boolean;
      quick_prompts?: string[];
      enabled?: boolean;
    },
  ): Promise<AIAgent> => {
    const { data } = await apiClient.patch<AIAgent>(`/ai-agents/${id}`, payload);
    return data;
  },
  remove: async (id: string): Promise<void> => {
    await apiClient.delete(`/ai-agents/${id}`);
  },
};

export const notificationsApi = {
  listChannels: async (): Promise<NotificationChannel[]> => {
    const { data } = await apiClient.get<NotificationChannel[]>("/notifications/channels");
    return data;
  },
  createChannel: async (payload: {
    name: string;
    channel_type: NotificationChannelType;
    connection_mode: "live" | "demo_mock";
    webhook_url: string;
    sign_secret?: string;
    subscribed_events: string[];
    enabled?: boolean;
  }): Promise<NotificationChannel> => {
    const { data } = await apiClient.post<NotificationChannel>("/notifications/channels", payload);
    return data;
  },
  updateChannel: async (
    id: string,
    payload: {
      name?: string;
      channel_type?: NotificationChannelType;
      connection_mode?: "live" | "demo_mock";
      webhook_url?: string;
      sign_secret?: string;
      subscribed_events?: string[];
      enabled?: boolean;
    },
  ): Promise<NotificationChannel> => {
    const { data } = await apiClient.patch<NotificationChannel>(`/notifications/channels/${id}`, payload);
    return data;
  },
  deleteChannel: async (id: string): Promise<void> => {
    await apiClient.delete(`/notifications/channels/${id}`);
  },
  testChannel: async (id: string): Promise<NotificationLog> => {
    const { data } = await apiClient.post<NotificationLog>(`/notifications/channels/${id}/test`);
    return data;
  },
  listLogs: async (): Promise<NotificationLog[]> => {
    const { data } = await apiClient.get<NotificationLog[]>("/notifications/logs");
    return data;
  },
};
