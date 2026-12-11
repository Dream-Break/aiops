import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ApartmentOutlined,
  AppstoreOutlined,
  BranchesOutlined,
  CheckCircleOutlined,
  CodeOutlined,
  DeleteOutlined,
  PlayCircleOutlined,
  PlusOutlined,
  RobotOutlined,
  SafetyCertificateOutlined,
  SaveOutlined,
  ToolOutlined,
  UserSwitchOutlined,
} from "@ant-design/icons";
import {
  addEdge,
  Background,
  Controls,
  Handle,
  MiniMap,
  Position,
  ReactFlow,
  useEdgesState,
  useNodesState,
  type Connection,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import {
  Alert,
  App,
  AutoComplete,
  Button,
  Card,
  Drawer,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import { useNavigate, useSearchParams } from "react-router-dom";
import { getErrorMessage } from "../../api/client";
import { aiApi, hostsApi, itsmApi, mcpApi, scriptsApi, workflowsApi } from "../../api/endpoints";
import { EnvBadge } from "../../components/EnvBadge";
import { useAuth } from "../../contexts/AuthContext";
import type {
  DAGEdgeDef,
  DAGNodeDef,
  Host,
  MCPConnector,
  MCPToolSchema,
  MockITSMTicket,
  NLWorkflowGenerateResponse,
  ScriptAssetDetail,
  ScriptAssetSummary,
  WorkflowStatus,
  WorkflowTemplate,
  WorkflowTemplatePreset,
} from "../../types/api";

const { Text } = Typography;

const WF_STATUS_TAG: Record<WorkflowStatus, { label: string; color: string }> = {
  DRAFT: { label: "草稿 DRAFT", color: "default" },
  NON_PROD_VERIFIED: { label: "非生产已实测", color: "geekblue" },
  PUBLISHED: { label: "已定稿 PUBLISHED", color: "success" },
};

const NODE_STYLE_META: Record<string, { border: string; bg: string; tagColor: string; typeLabel: string }> = {
  SCRIPT_NODE: { border: "#2563eb", bg: "#eff6ff", tagColor: "blue", typeLabel: "脚本节点" },
  MCP_ACTION_NODE: { border: "#0891b2", bg: "#ecfeff", tagColor: "cyan", typeLabel: "MCP 工具" },
  APPROVAL_NODE: { border: "#d97706", bg: "#fffbeb", tagColor: "gold", typeLabel: "人工确认" },
  BRANCH_NODE: { border: "#7c3aed", bg: "#f5f3ff", tagColor: "purple", typeLabel: "条件分支" },
};

const CustomDAGNode: React.FC<NodeProps> = ({ data, type, selected }) => {
  const meta = NODE_STYLE_META[type] ?? NODE_STYLE_META.SCRIPT_NODE;
  const d = (data || {}) as Record<string, unknown>;
  const label = String(d.label || "未命名节点");
  const batchCfg = d.batch_strategy as { enabled?: boolean; batches?: Array<string | number> } | undefined;
  const sub =
    type === "SCRIPT_NODE"
      ? d.script_version_id
        ? "已绑定脚本版本"
        : "点击右侧绑定脚本"
      : type === "MCP_ACTION_NODE"
        ? d.tool_name
          ? `工具：${String(d.tool_name)}`
          : "点击右侧绑定 MCP 工具"
        : type === "APPROVAL_NODE"
          ? "挂起等待审批放行"
          : `分支条件：${String(d.field || "exit_code")}`;

  return (
    <div
      style={{
        minWidth: 205,
        padding: "10px 12px",
        borderRadius: 10,
        background: meta.bg,
        border: `${selected ? 2.5 : 1.5}px solid ${meta.border}`,
        boxShadow: selected ? "0 0 0 3px rgba(37,99,235,0.18)" : "0 2px 6px rgba(15,23,42,0.08)",
      }}
    >
      <Handle type="target" position={Position.Left} style={{ background: meta.border }} />
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 4, flexWrap: "wrap" }}>
        <Tag color={meta.tagColor} style={{ fontSize: 10.5, marginInlineEnd: 0 }}>
          {meta.typeLabel}
        </Tag>
        {type === "SCRIPT_NODE" && batchCfg?.enabled && (
          <Tag color="geekblue" style={{ fontSize: 10, marginInlineEnd: 0 }}>
            灰度
          </Tag>
        )}
        {type === "SCRIPT_NODE" && d.on_failure === "AUTO_ROLLBACK" && (
          <Tag color="volcano" style={{ fontSize: 10, marginInlineEnd: 0 }}>
            自动回滚
          </Tag>
        )}
      </div>
      <div style={{ fontWeight: 700, fontSize: 13, color: "#0f172a", marginTop: 6 }}>{label}</div>
      <div style={{ fontSize: 11, color: "#64748b", marginTop: 2 }}>{sub}</div>
      {type === "BRANCH_NODE" ? (
        <>
          <span
            style={{
              position: "absolute",
              right: 10,
              top: "24%",
              fontSize: 9.5,
              fontWeight: 700,
              color: "#15803d",
              pointerEvents: "none",
            }}
          >
            T
          </span>
          <Handle
            id="true"
            type="source"
            position={Position.Right}
            style={{ top: "32%", background: "#16a34a" }}
          />
          <span
            style={{
              position: "absolute",
              right: 10,
              top: "64%",
              fontSize: 9.5,
              fontWeight: 700,
              color: "#b91c1c",
              pointerEvents: "none",
            }}
          >
            F
          </span>
          <Handle
            id="false"
            type="source"
            position={Position.Right}
            style={{ top: "72%", background: "#dc2626" }}
          />
        </>
      ) : (
        <Handle type="source" position={Position.Right} style={{ background: meta.border }} />
      )}
    </div>
  );
};

const nodeTypes = {
  SCRIPT_NODE: CustomDAGNode,
  MCP_ACTION_NODE: CustomDAGNode,
  APPROVAL_NODE: CustomDAGNode,
  BRANCH_NODE: CustomDAGNode,
};

export const WorkflowsPage: React.FC = () => {
  const { user, canOperate, isAdmin } = useAuth();
  const canPublish = user?.role === "admin" || user?.role === "reviewer";
  const { message } = App.useApp();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();

  const [workflows, setWorkflows] = useState<WorkflowTemplate[]>([]);
  const [selectedWfId, setSelectedWfId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);

  const [rfNodes, setRfNodes, onNodesChange] = useNodesState<Node>([]);
  const [rfEdges, setRfEdges, onEdgesChange] = useEdgesState<Edge>([]);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);

  const [scripts, setScripts] = useState<ScriptAssetSummary[]>([]);
  const [scriptDetailMap, setScriptDetailMap] = useState<Record<string, ScriptAssetDetail>>({});
  const [hosts, setHosts] = useState<Host[]>([]);
  const [mockTickets, setMockTickets] = useState<MockITSMTicket[]>([]);
  const [mcpConnectors, setMcpConnectors] = useState<MCPConnector[]>([]);
  const [mcpTools, setMcpTools] = useState<MCPToolSchema[]>([]);

  const [createOpen, setCreateOpen] = useState(false);
  const [createForm] = Form.useForm();
  const [nlModalOpen, setNlModalOpen] = useState(false);
  const [nlGenerating, setNlGenerating] = useState(false);
  const [nlImporting, setNlImporting] = useState(false);
  const [nlPreview, setNlPreview] = useState<NLWorkflowGenerateResponse | null>(null);
  const [nlForm] = Form.useForm();
  const [execOpen, setExecOpen] = useState(false);
  const [execSubmitting, setExecSubmitting] = useState(false);
  const [execForm] = Form.useForm();
  const [nodeForm] = Form.useForm();
  const [wfTplOpen, setWfTplOpen] = useState(false);
  const [wfPresets, setWfPresets] = useState<WorkflowTemplatePreset[]>([]);
  const [wfCloningKey, setWfCloningKey] = useState<string | null>(null);

  const openWorkflowTemplates = async () => {
    setWfTplOpen(true);
    try {
      setWfPresets(await workflowsApi.listTemplates());
    } catch (err) {
      message.error(getErrorMessage(err, "加载官方编排模板失败"));
    }
  };

  const handleCloneWorkflowPreset = async (preset: WorkflowTemplatePreset) => {
    setWfCloningKey(preset.key);
    try {
      const created = await workflowsApi.cloneTemplate(preset.key);
      message.success(`已导入编排模板 [${preset.name}] 为 DRAFT 草稿`);
      setWfTplOpen(false);
      await loadAll(created.id);
    } catch (err) {
      message.error(getErrorMessage(err, "导入编排模板失败"));
    } finally {
      setWfCloningKey(null);
    }
  };

  const selectedWf = useMemo(
    () => workflows.find((w) => w.id === selectedWfId) ?? null,
    [workflows, selectedWfId],
  );
  const isPublished = selectedWf?.status === "PUBLISHED";
  const isEditable = Boolean(canOperate && selectedWf && !isPublished);

  const loadAll = useCallback(
    async (keepId?: string | null) => {
      setLoading(true);
      try {
        const [wfList, scList, hRes, tkList, mcList, mtList] = await Promise.all([
          workflowsApi.list(),
          scriptsApi.list(),
          hostsApi.list({ page: 1, page_size: 100 }),
          itsmApi.listMockTickets(),
          mcpApi.listConnectors(),
          mcpApi.listTools(),
        ]);
        setWorkflows(wfList);
        setScripts(scList);
        setHosts(hRes.items);
        setMockTickets(tkList);
        setMcpConnectors(mcList);
        setMcpTools(mtList);
        const target = keepId ?? selectedWfId;
        if (target && wfList.some((w) => w.id === target)) {
          setSelectedWfId(target);
        } else if (wfList.length > 0) {
          setSelectedWfId(wfList[0].id);
        } else {
          setSelectedWfId(null);
        }
      } catch (err) {
        message.error(getErrorMessage(err, "加载 DAG 编排列表失败"));
      } finally {
        setLoading(false);
      }
    },
    [selectedWfId, message],
  );

  useEffect(() => {
    const wfId = searchParams.get("workflowId");
    const hostIdsRaw = searchParams.get("hostIds");
    const autoOpen = searchParams.get("autoOpen");
    void (async () => {
      await loadAll(wfId);
      if (wfId && autoOpen === "1") {
        const preHostIds = (hostIdsRaw || "")
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean);
        execForm.resetFields();
        execForm.setFieldsValue({
          override_host_ids: preHostIds.length ? preHostIds : undefined,
          confirm_high_risk: false,
          timeout_sec: 180,
        });
        setExecOpen(true);
      }
      if (wfId || hostIdsRaw || autoOpen) {
        setSearchParams({}, { replace: true });
      }
    })();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!selectedWf) {
      setRfNodes([]);
      setRfEdges([]);
      setSelectedNodeId(null);
      return;
    }
    const def = selectedWf.dag_definition || { nodes: [], edges: [] };
    setRfNodes(
      (def.nodes || []).map((n) => ({
        id: n.id,
        type: n.type,
        position: n.position || { x: 100, y: 120 },
        data: n.data || {},
      })),
    );
    setRfEdges(
      (def.edges || []).map((e) => {
        const lbl = typeof e.label === "string" ? e.label : undefined;
        const low = (lbl || e.sourceHandle || "").toLowerCase();
        const stroke = low === "true" ? "#16a34a" : low === "false" ? "#dc2626" : undefined;
        return {
          id: e.id || `${e.source}-${e.target}`,
          source: e.source,
          target: e.target,
          sourceHandle: e.sourceHandle ?? (low === "true" || low === "false" ? low : undefined),
          label: lbl,
          style: stroke ? { stroke, strokeWidth: 2 } : undefined,
          animated: true,
        };
      }),
    );
    setSelectedNodeId(null);

    // Preload script details for all SCRIPT_NODEs so version selector always shows "v1.0.0 (PUBLISHED)" instead of raw UUID
    const assetIds = Array.from(
      new Set(
        (def.nodes || [])
          .filter((n) => n.type === "SCRIPT_NODE" && n.data?.script_asset_id)
          .map((n) => String(n.data.script_asset_id)),
      ),
    );
    for (const aid of assetIds) {
      void scriptsApi
        .get(aid)
        .then((detail) => setScriptDetailMap((prev) => ({ ...prev, [aid]: detail })))
        .catch(() => {});
    }
  }, [selectedWf, setRfNodes, setRfEdges]);

  const ensureScriptDetail = async (assetId: string) => {
    if (!assetId || scriptDetailMap[assetId]) return;
    try {
      const detail = await scriptsApi.get(assetId);
      setScriptDetailMap((prev) => ({ ...prev, [assetId]: detail }));
    } catch {
      // ignore
    }
  };

  const onConnect = useCallback(
    (connection: Connection) => {
      if (!isEditable) return;
      const srcNode = rfNodes.find((n) => n.id === connection.source);
      let label: string | undefined;
      let style: React.CSSProperties | undefined;
      if (srcNode?.type === "BRANCH_NODE") {
        if (connection.sourceHandle === "false") {
          label = "FALSE";
          style = { stroke: "#dc2626", strokeWidth: 2 };
        } else {
          label = "TRUE";
          style = { stroke: "#16a34a", strokeWidth: 2 };
        }
      }
      setRfEdges((eds) => addEdge({ ...connection, label, style, animated: true }, eds));
    },
    [isEditable, rfNodes, setRfEdges],
  );

  const handleEdgeClick = useCallback(
    (_: React.MouseEvent, edge: Edge) => {
      if (!isEditable) return;
      const srcNode = rfNodes.find((n) => n.id === edge.source);
      if (srcNode?.type !== "BRANCH_NODE") return;
      const cur = String(edge.label || "").toUpperCase();
      const nextLabel = cur === "TRUE" ? "FALSE" : cur === "FALSE" ? "" : "TRUE";
      const nextHandle = nextLabel === "TRUE" ? "true" : nextLabel === "FALSE" ? "false" : undefined;
      const nextStyle =
        nextLabel === "TRUE"
          ? { stroke: "#16a34a", strokeWidth: 2 }
          : nextLabel === "FALSE"
            ? { stroke: "#dc2626", strokeWidth: 2 }
            : undefined;
      setRfEdges((eds) =>
        eds.map((e) =>
          e.id === edge.id
            ? { ...e, label: nextLabel || undefined, sourceHandle: nextHandle, style: nextStyle }
            : e,
        ),
      );
      message.info(`分支连线已切换为：${nextLabel || "无条件放行"}（记得点击「保存 DAG」）`);
    },
    [isEditable, rfNodes, setRfEdges, message],
  );

  const handleAddNode = (nodeType: DAGNodeDef["type"]) => {
    if (!isEditable) return;
    const count = rfNodes.length + 1;
    const prefix = nodeType.toLowerCase().replace("_node", "");
    const existingIds = new Set(rfNodes.map((n) => n.id));
    let id = `${prefix}_${count}_${Date.now().toString(36).slice(-4)}`;
    let seq = count;
    while (existingIds.has(id)) {
      seq += 1;
      id = `${prefix}_${seq}_${Date.now().toString(36).slice(-4)}`;
    }
    const defaultData: Record<string, unknown> =
      nodeType === "SCRIPT_NODE"
        ? { label: `脚本步骤 ${count}`, host_ids: [], params_binding: {}, on_failure: "ABORT" }
        : nodeType === "MCP_ACTION_NODE"
          ? { label: `MCP 调用 ${count}`, connector_id: undefined, tool_name: undefined, args_binding: {}, on_failure: "ABORT" }
          : nodeType === "APPROVAL_NODE"
            ? { label: `人工审批 ${count}`, message: "请确认上游执行结果无误后放行" }
            : { label: `条件分支 ${count}`, field: "exit_code", operator: "eq", expected: "0" };

    setRfNodes((nds) => [
      ...nds,
      {
        id,
        type: nodeType,
        position: { x: 80 + (count - 1) * 240, y: 120 + ((count % 2) * 80) },
        data: defaultData,
      },
    ]);
  };

  const handleNodeClick = async (_: React.MouseEvent, node: Node) => {
    setSelectedNodeId(node.id);
    const data = (node.data || {}) as Record<string, unknown>;
    if (node.type === "SCRIPT_NODE" && data.script_asset_id) {
      await ensureScriptDetail(String(data.script_asset_id));
    }
    const batchCfg = (data.batch_strategy || {}) as {
      enabled?: boolean;
      batches?: Array<string | number>;
      pause_between_batches?: boolean;
    };
    nodeForm.setFieldsValue({
      label: data.label || node.id,
      script_asset_id: data.script_asset_id || undefined,
      script_version_id: data.script_version_id || undefined,
      host_ids: data.host_ids || [],
      params_binding_json: JSON.stringify(data.params_binding || {}, null, 2),
      on_failure: data.on_failure || "ABORT",
      canary_enabled: Boolean(batchCfg.enabled),
      canary_batches_str: Array.isArray(batchCfg.batches) ? batchCfg.batches.join(", ") : "1, 50%, 100%",
      canary_pause: batchCfg.pause_between_batches !== false,
      connector_id: data.connector_id || undefined,
      tool_name: data.tool_name || undefined,
      args_binding_json: JSON.stringify(data.args_binding || {}, null, 2),
      target_env: data.target_env || undefined,
      message: data.message || "",
      source_node_id: data.source_node_id || undefined,
      field: data.field || "exit_code",
      operator: data.operator || "eq",
      expected: data.expected ?? "0",
    });
  };

  const handleApplyNodeProps = () => {
    if (!selectedNodeId) return;
    const vals = nodeForm.getFieldsValue();
    let parsedBinding: Record<string, unknown> = {};
    if (vals.params_binding_json) {
      try {
        parsedBinding = JSON.parse(vals.params_binding_json);
      } catch {
        message.error("变量绑定必须为合法 JSON 对象");
        return;
      }
    }
    let parsedArgsBinding: Record<string, unknown> = {};
    if (vals.args_binding_json) {
      try {
        parsedArgsBinding = JSON.parse(vals.args_binding_json);
      } catch {
        message.error("MCP 参数绑定必须为合法 JSON 对象");
        return;
      }
    }
    const parseCanaryBatches = (raw: string): Array<number | string> =>
      String(raw || "1, 50%, 100%")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean)
        .map((s) => (/^\d+$/.test(s) ? Number(s) : s));

    setRfNodes((nds) =>
      nds.map((n) => {
        if (n.id !== selectedNodeId) return n;
        if (n.type === "SCRIPT_NODE") {
          const batchStrategy = vals.canary_enabled
            ? {
                enabled: true,
                batches: parseCanaryBatches(vals.canary_batches_str),
                pause_between_batches: Boolean(vals.canary_pause),
              }
            : undefined;
          return {
            ...n,
            data: {
              ...n.data,
              label: vals.label,
              script_asset_id: vals.script_asset_id,
              script_version_id: vals.script_version_id,
              host_ids: vals.host_ids || [],
              params_binding: parsedBinding,
              batch_strategy: batchStrategy,
              on_failure: vals.on_failure || "ABORT",
            },
          };
        }
        if (n.type === "MCP_ACTION_NODE") {
          return {
            ...n,
            data: {
              ...n.data,
              label: vals.label,
              connector_id: vals.connector_id,
              tool_name: vals.tool_name,
              args_binding: parsedArgsBinding,
              target_env: vals.target_env || undefined,
              on_failure: vals.on_failure || "ABORT",
            },
          };
        }
        if (n.type === "APPROVAL_NODE") {
          return { ...n, data: { ...n.data, label: vals.label, message: vals.message } };
        }
        return {
          ...n,
          data: {
            ...n.data,
            label: vals.label,
            source_node_id: vals.source_node_id,
            field: vals.field,
            operator: vals.operator,
            expected: vals.expected,
          },
        };
      }),
    );
    message.success("节点属性已更新（请点击「保存 DAG」持久化）");
    setSelectedNodeId(null);
  };

  const handleDeleteSelectedNode = () => {
    if (!selectedNodeId || !isEditable) return;
    setRfNodes((nds) => nds.filter((n) => n.id !== selectedNodeId));
    setRfEdges((eds) => eds.filter((e) => e.source !== selectedNodeId && e.target !== selectedNodeId));
    setSelectedNodeId(null);
  };

  const handleSaveDAG = async () => {
    if (!selectedWf || !isEditable) return;
    setSaving(true);
    try {
      const dagPayload = {
        nodes: rfNodes.map((n) => ({
          id: n.id,
          type: (n.type as DAGNodeDef["type"]) || "SCRIPT_NODE",
          position: n.position,
          data: (n.data || {}) as Record<string, unknown>,
        })),
        edges: rfEdges.map((e) => ({
          id: e.id,
          source: e.source,
          target: e.target,
          label: typeof e.label === "string" ? e.label : undefined,
          sourceHandle: e.sourceHandle ?? undefined,
        })) as DAGEdgeDef[],
      };
      await workflowsApi.update(selectedWf.id, { dag_definition: dagPayload });
      message.success("DAG 编排拓扑已保存并完成环路校验");
      await loadAll(selectedWf.id);
    } catch (err) {
      message.error(getErrorMessage(err, "保存 DAG 失败"));
    } finally {
      setSaving(false);
    }
  };

  const handleGenerateNlWorkflow = async () => {
    try {
      const vals = await nlForm.validateFields();
      setNlGenerating(true);
      const res = await aiApi.generateWorkflow({
        requirement: vals.requirement,
        preferred_host_ids: vals.preferred_host_ids || [],
        include_approval_gate: vals.include_approval_gate !== false,
      });
      setNlPreview(res);
      message.success("AI 已组装出可验证的 DAG 编排预览（未入库，请确认后导入草稿）");
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "AI 组装编排失败"));
    } finally {
      setNlGenerating(false);
    }
  };

  const handleImportNlWorkflow = async () => {
    if (!nlPreview) return;
    setNlImporting(true);
    try {
      const created = await workflowsApi.create({
        name: nlPreview.suggested_name,
        description: nlPreview.description,
        dag_definition: nlPreview.dag_definition,
      });
      message.success(`已将 AI 编排导入画布为 DRAFT 草稿：${created.name}`);
      setNlModalOpen(false);
      setNlPreview(null);
      await loadAll(created.id);
    } catch (err) {
      message.error(getErrorMessage(err, "导入 DRAFT 草稿失败"));
    } finally {
      setNlImporting(false);
    }
  };

  const handleCreateWorkflow = async () => {
    try {
      const vals = await createForm.validateFields();
      const created = await workflowsApi.create({
        name: vals.name.trim(),
        description: vals.description,
        dag_definition: { nodes: [], edges: [] },
      });
      message.success(`编排模板 ${created.name} 已创建`);
      setCreateOpen(false);
      await loadAll(created.id);
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "创建编排失败"));
    }
  };

  const handlePublishWorkflow = async () => {
    if (!selectedWf) return;
    try {
      await workflowsApi.publish(selectedWf.id);
      message.success(`编排 ${selectedWf.name} 已定稿发布（PUBLISHED）`);
      await loadAll(selectedWf.id);
    } catch (err) {
      message.error(getErrorMessage(err, "定稿发布被门禁拦截"));
    }
  };

  const requiredInputKeys = useMemo(() => {
    if (!selectedWf) return [] as string[];
    const keys = new Set<string>();
    const rawJson = JSON.stringify(selectedWf.dag_definition?.nodes ?? []);
    const re = /\{\{\s*inputs\.([a-zA-Z0-9_]+)\s*\}\}/g;
    let m: RegExpExecArray | null;
    while ((m = re.exec(rawJson)) !== null) {
      keys.add(m[1]);
    }
    return Array.from(keys);
  }, [selectedWf]);

  const handleExecuteWorkflow = async () => {
    if (!selectedWf) return;
    try {
      const vals = await execForm.validateFields();
      let mergedInputs: Record<string, unknown> = { ...(vals.inputs || {}) };
      if (vals.extra_inputs_json && String(vals.extra_inputs_json).trim()) {
        try {
          const parsed = JSON.parse(String(vals.extra_inputs_json));
          if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
            mergedInputs = { ...mergedInputs, ...(parsed as Record<string, unknown>) };
          } else {
            message.error("额外参数 JSON 必须为对象格式");
            return;
          }
        } catch {
          message.error("额外参数 JSON 格式不合法");
          return;
        }
      }
      setExecSubmitting(true);
      const ex = await workflowsApi.execute(selectedWf.id, {
        override_host_ids: vals.override_host_ids?.length ? vals.override_host_ids : null,
        itsm_ticket_id: vals.itsm_ticket_id?.trim() || null,
        inputs: mergedInputs,
        confirm_high_risk: Boolean(vals.confirm_high_risk),
        timeout_sec: Number(vals.timeout_sec) || 180,
      });
      message.success(`DAG 编排已发起执行（ID: ${ex.id.slice(0, 8)}），正在跳转实时终端`);
      setExecOpen(false);
      navigate(`/executions?executionId=${ex.id}`);
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "触发 DAG 执行失败"));
    } finally {
      setExecSubmitting(false);
    }
  };

  const selectedNode = useMemo(
    () => rfNodes.find((n) => n.id === selectedNodeId) ?? null,
    [rfNodes, selectedNodeId],
  );
  const watchedNodeAssetId = Form.useWatch("script_asset_id", nodeForm);
  const watchedConnectorId = Form.useWatch("connector_id", nodeForm);
  const watchedCanaryEnabled = Form.useWatch("canary_enabled", nodeForm);
  const filteredNodeMcpTools = useMemo(
    () => mcpTools.filter((t) => !watchedConnectorId || t.connector_id === watchedConnectorId),
    [mcpTools, watchedConnectorId],
  );

  return (
    <div style={{ display: "flex", gap: 14, alignItems: "flex-start" }}>
      {/* Left Workflow List (256px) */}
      <Card
        className="ops-card"
        style={{ width: 256, flexShrink: 0 }}
        styles={{ body: { padding: 10 } }}
      >
        <div style={{ display: "flex", flexDirection: "column", gap: 8, marginBottom: 10 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span style={{ fontWeight: 700, whiteSpace: "nowrap" }}>编排模板</span>
            <Button
              size="small"
              type="primary"
              icon={<PlusOutlined />}
              disabled={!canOperate}
              onClick={() => {
                createForm.resetFields();
                setCreateOpen(true);
              }}
            >
              新建
            </Button>
          </div>
          <div style={{ display: "flex", gap: 6 }}>
            <Button
              size="small"
              style={{ flex: 1 }}
              icon={<AppstoreOutlined />}
              disabled={!canOperate}
              onClick={() => void openWorkflowTemplates()}
            >
              模板
            </Button>
            <Tooltip title="AI 自然语言组装已定稿脚本为 DRAFT DAG">
              <Button
                size="small"
                type="primary"
                ghost
                style={{ flex: 1 }}
                icon={<RobotOutlined />}
                disabled={!canOperate}
                onClick={() => {
                  nlForm.resetFields();
                  nlForm.setFieldsValue({ include_approval_gate: true });
                  setNlPreview(null);
                  setNlModalOpen(true);
                }}
              >
                AI组装
              </Button>
            </Tooltip>
          </div>
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {workflows.length === 0 && !loading ? (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无 DAG 编排" />
          ) : (
            workflows.map((wf) => {
              const active = wf.id === selectedWfId;
              const st = WF_STATUS_TAG[wf.status] ?? WF_STATUS_TAG.DRAFT;
              return (
                <div
                  key={wf.id}
                  onClick={() => setSelectedWfId(wf.id)}
                  style={{
                    padding: 10,
                    borderRadius: 8,
                    cursor: "pointer",
                    border: active ? "1px solid #2563eb" : "1px solid #e5e7eb",
                    background: active ? "#eff6ff" : "#ffffff",
                  }}
                >
                  <div className="mono-text" style={{ fontWeight: 600, fontSize: 12.5, color: "#0f172a" }}>
                    {wf.name}
                  </div>
                  <div style={{ marginTop: 6, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <Tag color={st.color} style={{ fontSize: 10.5, marginInlineEnd: 0 }}>
                      {st.label}
                    </Tag>
                    <Text type="secondary" style={{ fontSize: 11 }}>
                      {wf.dag_definition?.nodes?.length ?? 0} 节点
                    </Text>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </Card>

      {/* Right React Flow Canvas */}
      <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", gap: 12 }}>
        {!selectedWf ? (
          <Card className="ops-card">
            <Empty description="请选择或新建一个 DAG 作业编排模板" />
          </Card>
        ) : (
          <>
            <Card className="ops-card" styles={{ body: { padding: "12px 16px" } }}>
              <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
                <Space wrap size={8}>
                  <ApartmentOutlined style={{ color: "#2563eb", fontSize: 16 }} />
                  <span className="mono-text" style={{ fontWeight: 700, fontSize: 15 }}>
                    {selectedWf.name}
                  </span>
                  <Tag color={WF_STATUS_TAG[selectedWf.status]?.color}>
                    {WF_STATUS_TAG[selectedWf.status]?.label}
                  </Tag>
                </Space>

                <Space wrap size={6}>
                  {isEditable && (
                    <>
                      <Button size="small" icon={<CodeOutlined />} onClick={() => handleAddNode("SCRIPT_NODE")}>
                        + 脚本节点
                      </Button>
                      <Button size="small" icon={<ToolOutlined />} onClick={() => handleAddNode("MCP_ACTION_NODE")}>
                        + MCP 工具
                      </Button>
                      <Button size="small" icon={<UserSwitchOutlined />} onClick={() => handleAddNode("APPROVAL_NODE")}>
                        + 人工确认
                      </Button>
                      <Button size="small" icon={<BranchesOutlined />} onClick={() => handleAddNode("BRANCH_NODE")}>
                        + 条件分支
                      </Button>
                      <Button size="small" type="primary" ghost icon={<SaveOutlined />} loading={saving} onClick={() => void handleSaveDAG()}>
                        保存 DAG
                      </Button>
                    </>
                  )}
                  <Button
                    size="small"
                    type="primary"
                    icon={<PlayCircleOutlined />}
                    disabled={!canOperate}
                    onClick={() => {
                      execForm.resetFields();
                      execForm.setFieldsValue({ confirm_high_risk: false, timeout_sec: 180 });
                      setExecOpen(true);
                    }}
                  >
                    运行编排
                  </Button>
                  {canPublish && !isPublished && (
                    <Tooltip title="需先在非生产主机试跑成功且所有脚本节点均为 PUBLISHED">
                      <Button
                        size="small"
                        icon={<CheckCircleOutlined />}
                        onClick={() => void handlePublishWorkflow()}
                      >
                        定稿发布
                      </Button>
                    </Tooltip>
                  )}
                  {isAdmin && !isPublished && (
                    <Popconfirm
                      title={`确认删除编排 ${selectedWf.name}？`}
                      okText="删除"
                      cancelText="取消"
                      okButtonProps={{ danger: true }}
                      onConfirm={async () => {
                        try {
                          await workflowsApi.remove(selectedWf.id);
                          message.success("编排已删除");
                          await loadAll(null);
                        } catch (err) {
                          message.error(getErrorMessage(err, "删除编排失败"));
                        }
                      }}
                    >
                      <Button size="small" danger icon={<DeleteOutlined />} />
                    </Popconfirm>
                  )}
                </Space>
              </div>
              {selectedWf.description && (
                <Text type="secondary" style={{ fontSize: 12, display: "block", marginTop: 6 }}>
                  {selectedWf.description}（拖拽节点连线，点击任意节点打开右侧属性与变量绑定抽屉）
                </Text>
              )}
            </Card>

            <Card className="ops-card" styles={{ body: { padding: 0, height: 540 } }}>
              <ReactFlow
                nodes={rfNodes}
                edges={rfEdges}
                nodeTypes={nodeTypes}
                onNodesChange={isEditable ? onNodesChange : undefined}
                onEdgesChange={isEditable ? onEdgesChange : undefined}
                onConnect={onConnect}
                onNodeClick={handleNodeClick}
                onEdgeClick={handleEdgeClick}
                fitView
              >
                <Background gap={18} color="#e2e8f0" />
                <Controls />
                <MiniMap zoomable pannable />
              </ReactFlow>
            </Card>
          </>
        )}
      </div>

      {/* Node Property & Variable Binding Drawer */}
      <Drawer
        title={selectedNode ? `节点配置：${selectedNode.id} (${selectedNode.type})` : "节点配置"}
        open={Boolean(selectedNode)}
        width={460}
        onClose={() => setSelectedNodeId(null)}
        extra={
          isEditable && (
            <Space>
              <Button danger size="small" onClick={handleDeleteSelectedNode}>
                删除节点
              </Button>
              <Button type="primary" size="small" onClick={handleApplyNodeProps}>
                应用更改
              </Button>
            </Space>
          )
        }
      >
        {selectedNode && (
          <Form form={nodeForm} layout="vertical" disabled={!isEditable}>
            <Form.Item name="label" label="节点名称">
              <Input />
            </Form.Item>

            {selectedNode.type === "SCRIPT_NODE" && (
              <>
                <Form.Item name="script_asset_id" label="绑定脚本资产">
                  <Select
                    showSearch
                    placeholder="选择脚本资产"
                    onChange={(aid) => {
                      void ensureScriptDetail(aid);
                      nodeForm.setFieldValue("script_version_id", undefined);
                    }}
                    options={scripts.map((s) => ({ label: s.name, value: s.id }))}
                  />
                </Form.Item>

                <Form.Item name="script_version_id" label="绑定脚本版本（生产编排须选 PUBLISHED）">
                  <Select
                    placeholder="选择版本"
                    options={(scriptDetailMap[watchedNodeAssetId]?.versions ?? []).map((v) => ({
                      label: `${v.version} (${v.status})`,
                      value: v.id,
                    }))}
                  />
                </Form.Item>

                <Form.Item name="host_ids" label="节点默认目标主机">
                  <Select
                    mode="multiple"
                    placeholder="选择主机（留空则继承执行时指定的主机）"
                    options={hosts.map((h) => ({
                      label: (
                        <Space size={6}>
                          <EnvBadge env={h.env_tag} compact />
                          <span>{h.hostname}</span>
                        </Space>
                      ),
                      value: h.id,
                    }))}
                  />
                </Form.Item>

                <Form.Item
                  name="params_binding_json"
                  label="入参变量绑定 JSON（支持 {{steps.节点ID.outputs.变量}}）"
                >
                  <Input.TextArea rows={5} className="mono-text" />
                </Form.Item>

                <Form.Item name="on_failure" label="失败策略">
                  <Select
                    options={[
                      { label: "ABORT（立即中止下游节点）", value: "ABORT" },
                      { label: "AUTO_ROLLBACK（失败自动回滚已执行主机）", value: "AUTO_ROLLBACK" },
                      { label: "CONTINUE（记录失败并继续）", value: "CONTINUE" },
                    ]}
                  />
                </Form.Item>

                <Card size="small" title="灰度分批执行策略 (Canary Batch)" style={{ marginBottom: 12 }}>
                  <Space size={24}>
                    <Form.Item name="canary_enabled" label="启用灰度分批" valuePropName="checked" style={{ marginBottom: 8 }}>
                      <Switch />
                    </Form.Item>
                    {watchedCanaryEnabled && (
                      <Form.Item name="canary_pause" label="批次间人工确认" valuePropName="checked" style={{ marginBottom: 8 }}>
                        <Switch />
                      </Form.Item>
                    )}
                  </Space>
                  {watchedCanaryEnabled && (
                    <Form.Item
                      name="canary_batches_str"
                      label="批次切分序列（逗号分隔，如 1, 50%, 100%）"
                      style={{ marginBottom: 0 }}
                    >
                      <Input placeholder="1, 50%, 100%" className="mono-text" />
                    </Form.Item>
                  )}
                </Card>
              </>
            )}

            {selectedNode.type === "MCP_ACTION_NODE" && (
              <>
                <Form.Item name="connector_id" label="绑定 MCP 连接器" rules={[{ required: true }]}>
                  <Select
                    placeholder="选择已启用的 MCP 连接器"
                    onChange={() => nodeForm.setFieldValue("tool_name", undefined)}
                    options={mcpConnectors
                      .filter((c) => c.enabled)
                      .map((c) => ({ label: `${c.name} (${c.connector_type})`, value: c.id }))}
                  />
                </Form.Item>
                <Form.Item name="tool_name" label="选择标准 MCP Tool（WRITE 工具受生产变更门禁约束）" rules={[{ required: true }]}>
                  <Select
                    placeholder="选择工具"
                    options={filteredNodeMcpTools.map((t) => ({
                      label: `${t.name} [${t.permission_level}]`,
                      value: t.name,
                    }))}
                  />
                </Form.Item>
                <Form.Item
                  name="args_binding_json"
                  label="参数绑定 JSON（支持 {{steps.节点ID.outputs.字段}} 与 {{inputs.参数}}）"
                >
                  <Input.TextArea rows={5} className="mono-text" />
                </Form.Item>
                <Form.Item name="target_env" label="作用域标签（可选，用于纯 MCP 编排环境判定）">
                  <Select
                    allowClear
                    options={[
                      { label: "DEV", value: "DEV" },
                      { label: "UAT", value: "UAT" },
                      { label: "PRD (触发生产门禁)", value: "PRD" },
                    ]}
                  />
                </Form.Item>
                <Form.Item name="on_failure" label="失败策略">
                  <Select
                    options={[
                      { label: "ABORT（立即中止下游节点）", value: "ABORT" },
                      { label: "CONTINUE（记录失败并继续）", value: "CONTINUE" },
                    ]}
                  />
                </Form.Item>
              </>
            )}

            {selectedNode.type === "APPROVAL_NODE" && (
              <Form.Item name="message" label="人工审批提示说明">
                <Input.TextArea rows={3} placeholder="提示审批人需要核验的关键信息" />
              </Form.Item>
            )}

            {selectedNode.type === "BRANCH_NODE" && (
              <>
                <Form.Item name="source_node_id" label="判断依据的上游节点 ID">
                  <Select
                    options={rfNodes
                      .filter((n) => n.id !== selectedNode.id)
                      .map((n) => ({ label: `${n.id} (${String(n.data?.label || "")})`, value: n.id }))}
                  />
                </Form.Item>
                <Form.Item name="field" label="检查字段（如 exit_code 或 outputs.status）">
                  <Input placeholder="exit_code" />
                </Form.Item>
                <Form.Item name="operator" label="比较运算符">
                  <Select
                    options={[
                      { label: "等于 (eq)", value: "eq" },
                      { label: "不等于 (neq)", value: "neq" },
                      { label: "包含 (contains)", value: "contains" },
                      { label: "大于 (gt)", value: "gt" },
                      { label: "小于 (lt)", value: "lt" },
                    ]}
                  />
                </Form.Item>
                <Form.Item name="expected" label="期望值">
                  <Input placeholder="0" />
                </Form.Item>
              </>
            )}
          </Form>
        )}
      </Drawer>

      {/* Create Workflow Modal */}
      <Modal
        title="新建 DAG 编排模板"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={() => void handleCreateWorkflow()}
        okText="创建"
        cancelText="取消"
      >
        <Form form={createForm} layout="vertical">
          <Form.Item
            name="name"
            label="编排唯一标识"
            rules={[
              { required: true, message: "请输入编排名称" },
              { pattern: /^[a-zA-Z0-9._-]+$/, message: "仅支持字母、数字及 . _ -" },
            ]}
          >
            <Input placeholder="如 prod-nginx-canary-dag" />
          </Form.Item>
          <Form.Item name="description" label="编排说明">
            <Input.TextArea rows={2} placeholder="描述编排适用场景与安全步骤" />
          </Form.Item>
        </Form>
      </Modal>

      {/* Execute Workflow Modal */}
      <Modal
        title={`运行 DAG 编排：${selectedWf?.name}`}
        open={execOpen}
        onCancel={() => setExecOpen(false)}
        onOk={() => void handleExecuteWorkflow()}
        confirmLoading={execSubmitting}
        okText="立即触发 DAG"
        cancelText="取消"
        width={540}
      >
        <Alert
          type="info"
          showIcon
          icon={<SafetyCertificateOutlined />}
          style={{ marginBottom: 14 }}
          message="环境硬隔离：未定稿编排仅可在 DEV/TEST/UAT 试跑；生产写变更须提供有效 ITSM 变更单号"
        />
        <Form form={execForm} layout="vertical">
          <Form.Item name="override_host_ids" label="覆盖/补充目标主机（可选，留空按节点配置）">
            <Select
              mode="multiple"
              allowClear
              placeholder="选择目标主机"
              options={hosts.map((h) => ({
                label: (
                  <Space size={6}>
                    <EnvBadge env={h.env_tag} compact />
                    <span>{h.hostname}</span>
                  </Space>
                ),
                value: h.id,
              }))}
            />
          </Form.Item>
          <Form.Item name="itsm_ticket_id" label="关联 ITSM 变更单号（涉及 PRD 写变更时必填）">
            <AutoComplete
              allowClear
              placeholder="选择演练变更单或直接输入真实 ITSM 单号（如 CHG20261209001）"
              options={mockTickets.map((t) => ({
                label: `${t.ticket_no} · [${t.status}] ${t.title}`,
                value: t.ticket_no,
              }))}
              filterOption={(inputValue, option) =>
                String(option?.label ?? option?.value ?? "")
                  .toLowerCase()
                  .includes(inputValue.toLowerCase())
              }
            />
          </Form.Item>
          {requiredInputKeys.length > 0 && (
            <Card size="small" title="编排动态入参 ({{inputs.*}})" style={{ marginBottom: 12 }}>
              {requiredInputKeys.map((k) => (
                <Form.Item key={k} name={["inputs", k]} label={<span className="mono-text">{k}</span>} style={{ marginBottom: 8 }}>
                  <Input placeholder={`输入 ${k} 的参数值`} />
                </Form.Item>
              ))}
            </Card>
          )}
          <Form.Item name="extra_inputs_json" label="额外输入参数 JSON（可选）">
            <Input.TextArea rows={2} className="mono-text" placeholder='{"SERVICE_NAME": "nginx"}' />
          </Form.Item>
          <Space size={24}>
            <Form.Item name="timeout_sec" label="单节点超时 (秒)" initialValue={180}>
              <InputNumber min={10} max={3600} />
            </Form.Item>
            <Form.Item name="confirm_high_risk" label="CONFIRM 级高风险二次确认" valuePropName="checked">
              <Switch />
            </Form.Item>
          </Space>
        </Form>
      </Modal>

      {/* AI NL-to-DAG Modal */}
      <Modal
        title={
          <Space>
            <RobotOutlined style={{ color: "#7c3aed" }} />
            <span>AI 自然语言组装 DAG 编排（零幻觉 · 仅引用已定稿脚本 & 只落 DRAFT）</span>
          </Space>
        }
        open={nlModalOpen}
        onCancel={() => setNlModalOpen(false)}
        width={680}
        footer={
          <Space>
            <Button onClick={() => setNlModalOpen(false)}>关闭</Button>
            <Button type="primary" ghost icon={<RobotOutlined />} loading={nlGenerating} onClick={() => void handleGenerateNlWorkflow()}>
              生成 DAG 预览
            </Button>
            {nlPreview && (
              <Button type="primary" icon={<CheckCircleOutlined />} loading={nlImporting} onClick={() => void handleImportNlWorkflow()}>
                导入画布为 DRAFT 草稿
              </Button>
            )}
          </Space>
        }
      >
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 12 }}
          message="安全约束：所有 SCRIPT_NODE 严格引用库中真实存在的 PUBLISHED 脚本版本并强制过拓扑无环校验；导入后默认为 DRAFT 状态，需在非生产验证后方可定稿。"
        />
        <Form form={nlForm} layout="vertical">
          <Form.Item
            name="requirement"
            label="自然语言编排需求"
            rules={[{ required: true, min: 4, message: "请输入至少 4 个字的编排需求描述" }]}
          >
            <Input.TextArea
              rows={3}
              placeholder="例如：先做 Linux 健康巡检并查询 Zabbix 活跃告警，人工确认后按灰度分批执行配置变更并在失败时自动回滚"
            />
          </Form.Item>
          <Space style={{ width: "100%" }} size={12}>
            <Form.Item name="preferred_host_ids" label="默认绑定目标主机（可选）" style={{ flex: 1 }}>
              <Select
                mode="multiple"
                allowClear
                placeholder="选择主机"
                options={hosts.map((h) => ({
                  label: `${h.hostname} (${h.env_tag})`,
                  value: h.id,
                }))}
              />
            </Form.Item>
            <Form.Item name="include_approval_gate" label="插入人工确认卡点" valuePropName="checked">
              <Switch />
            </Form.Item>
          </Space>
        </Form>

        {nlPreview && (
          <Card size="small" title={`预览编排：${nlPreview.suggested_name}（${nlPreview.dag_definition.nodes.length} 节点）`}>
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              <Text type="secondary" style={{ fontSize: 12 }}>
                {nlPreview.description}（模式：{nlPreview.mode}）
              </Text>
              {nlPreview.warnings.map((w, idx) => (
                <Alert key={idx} type="warning" showIcon message={w} />
              ))}
              <Space wrap size={6}>
                {nlPreview.dag_definition.nodes.map((n) => (
                  <Tag key={n.id} color="blue" style={{ marginInlineEnd: 0 }}>
                    {n.type}: {String(n.data?.label || n.id)}
                  </Tag>
                ))}
              </Space>
            </div>
          </Card>
        )}
      </Modal>

      <Drawer
        open={wfTplOpen}
        onClose={() => setWfTplOpen(false)}
        width={620}
        title="官方开箱即用 DAG 编排模板库"
      >
        <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          {wfPresets.map((p) => (
            <Card
              key={p.key}
              size="small"
              title={
                <Space>
                  <span>{p.name}</span>
                  <Tag color="blue">{p.category}</Tag>
                </Space>
              }
              extra={
                <Button
                  type="primary"
                  size="small"
                  disabled={!canOperate}
                  loading={wfCloningKey === p.key}
                  onClick={() => void handleCloneWorkflowPreset(p)}
                >
                  一键导入为草稿
                </Button>
              }
            >
              <div style={{ fontSize: 12.5, color: "#475569", marginBottom: 8 }}>{p.description}</div>
              <Space wrap size={4}>
                {p.dag_definition.nodes.map((n) => (
                  <Tag key={n.id} style={{ fontSize: 11, marginInlineEnd: 0 }}>
                    {String(n.data?.label || n.id)}
                  </Tag>
                ))}
              </Space>
            </Card>
          ))}
        </div>
      </Drawer>
    </div>
  );
};
