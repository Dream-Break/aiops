import React, { useCallback, useEffect, useState } from "react";
import {
  ApiOutlined,
  BellOutlined,
  BookOutlined,
  CopyOutlined,
  DeleteOutlined,
  EditOutlined,
  FileTextOutlined,
  LinkOutlined,
  LockOutlined,
  PlusOutlined,
  ReloadOutlined,
  RobotOutlined,
  SafetyCertificateOutlined,
  SendOutlined,
  ToolOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  DatePicker,
  Drawer,
  Form,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Tag,
  Timeline,
  Tooltip,
  Typography,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs from "dayjs";
import { useNavigate } from "react-router-dom";
import { getErrorMessage } from "../../api/client";
import { hostsApi, itsmApi, llmProvidersApi, workflowsApi } from "../../api/endpoints";
import { useAuth } from "../../contexts/AuthContext";
import { ChatOpsTab } from "./ChatOpsTab";
import { MCPConnectorsTab } from "./MCPConnectorsTab";
import type {
  Host,
  ITSMConnector,
  ITSMConnectorType,
  LLMProvider,
  MockITSMTicket,
  WorkflowTemplate,
} from "../../types/api";

const { Text } = Typography;

const MOCK_TICKET_STATUS_META: Record<string, { label: string; color: string }> = {
  SCHEDULED_FOR_IMPLEMENTATION: { label: "已排期放行", color: "success" },
  IMPLEMENTATION_IN_PROGRESS: { label: "实施中", color: "processing" },
  PENDING_APPROVAL: { label: "待审批", color: "warning" },
  COMPLETED: { label: "已完成", color: "default" },
  REJECTED: { label: "已驳回", color: "error" },
  CANCELLED: { label: "已取消", color: "default" },
};

export const IntegrationsPage: React.FC = () => {
  const { user, isAdmin } = useAuth();
  const canManageMockTickets = user?.role === "admin" || user?.role === "reviewer";
  const { message, notification } = App.useApp();
  const navigate = useNavigate();

  // Tab 1: LLM Providers
  const [providers, setProviders] = useState<LLMProvider[]>([]);
  const [llmLoading, setLlmLoading] = useState(false);
  const [testingId, setTestingId] = useState<string | null>(null);
  const [llmModalOpen, setLlmModalOpen] = useState(false);
  const [editingLlm, setEditingLlm] = useState<LLMProvider | null>(null);
  const [llmSubmitting, setLlmSubmitting] = useState(false);
  const [llmForm] = Form.useForm();

  // Tab 2: ITSM Connectors
  const [connectors, setConnectors] = useState<ITSMConnector[]>([]);
  const [presets, setPresets] = useState<Record<string, Record<string, unknown>>>({});
  const [connLoading, setConnLoading] = useState(false);
  const [connModalOpen, setConnModalOpen] = useState(false);
  const [connSubmitting, setConnSubmitting] = useState(false);
  const [editingConn, setEditingConn] = useState<ITSMConnector | null>(null);
  const [connForm] = Form.useForm();

  // Tab 3: Mock ITSM Tickets & Webhook Simulator
  const [tickets, setTickets] = useState<MockITSMTicket[]>([]);
  const [hosts, setHosts] = useState<Host[]>([]);
  const [workflows, setWorkflows] = useState<WorkflowTemplate[]>([]);
  const [ticketModalOpen, setTicketModalOpen] = useState(false);
  const [ticketSubmitting, setTicketSubmitting] = useState(false);
  const [editingTicket, setEditingTicket] = useState<MockITSMTicket | null>(null);
  const [ticketForm] = Form.useForm();
  const [worklogTicket, setWorklogTicket] = useState<MockITSMTicket | null>(null);
  const [guideConn, setGuideConn] = useState<ITSMConnector | null>(null);
  const [webhookOpen, setWebhookOpen] = useState(false);
  const [webhookSubmitting, setWebhookSubmitting] = useState(false);
  const [webhookForm] = Form.useForm();

  const loadLlm = useCallback(async () => {
    setLlmLoading(true);
    try {
      setProviders(await llmProvidersApi.list());
    } catch (err) {
      message.error(getErrorMessage(err, "加载模型网关配置失败"));
    } finally {
      setLlmLoading(false);
    }
  }, [message]);

  const loadItsm = useCallback(async () => {
    setConnLoading(true);
    try {
      const [cList, pMap, tList, hRes, wList] = await Promise.all([
        itsmApi.listConnectors(),
        itsmApi.presets(),
        itsmApi.listMockTickets(),
        hostsApi.list({ page: 1, page_size: 100 }),
        workflowsApi.list(),
      ]);
      setConnectors(cList);
      setPresets(pMap);
      setTickets(tList);
      setHosts(hRes.items);
      setWorkflows(wList);
    } catch (err) {
      message.error(getErrorMessage(err, "加载 ITSM 适配配置失败"));
    } finally {
      setConnLoading(false);
    }
  }, [message]);

  useEffect(() => {
    void loadLlm();
    void loadItsm();
  }, [loadLlm, loadItsm]);

  // LLM handlers
  const handleSaveLlm = async () => {
    try {
      const vals = await llmForm.validateFields();
      setLlmSubmitting(true);
      if (editingLlm) {
        await llmProvidersApi.update(editingLlm.id, {
          name: vals.name,
          base_url: vals.base_url,
          model_name: vals.model_name,
          api_key: vals.api_key?.trim() ? vals.api_key.trim() : undefined,
          is_default: vals.is_default,
          enabled: vals.enabled,
        });
        message.success("模型网关配置已更新");
      } else {
        await llmProvidersApi.create({
          name: vals.name,
          base_url: vals.base_url,
          model_name: vals.model_name,
          api_key: vals.api_key?.trim() || undefined,
          is_default: vals.is_default,
          enabled: vals.enabled,
        });
        message.success("模型网关已加密保存");
      }
      setLlmModalOpen(false);
      await loadLlm();
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "保存失败"));
    } finally {
      setLlmSubmitting(false);
    }
  };

  // ITSM Connector handlers
  const handleSaveConn = async () => {
    try {
      const vals = await connForm.validateFields();
      let mappingObj: Record<string, unknown> = {};
      if (vals.field_mapping_json?.trim()) {
        try {
          mappingObj = JSON.parse(vals.field_mapping_json);
        } catch {
          message.error("字段映射配置必须为合法 JSON");
          return;
        }
      }
      let authConfig: Record<string, unknown> | undefined = undefined;
      const acObj: Record<string, string> = {};
      if (vals.auth_username?.trim()) acObj.username = vals.auth_username.trim();
      if (vals.auth_password?.trim()) acObj.password = vals.auth_password.trim();
      if (vals.auth_token?.trim()) acObj.token = vals.auth_token.trim();
      if (vals.auth_api_key?.trim()) acObj.api_key = vals.auth_api_key.trim();
      if (Object.keys(acObj).length > 0) authConfig = acObj;

      setConnSubmitting(true);
      if (editingConn) {
        await itsmApi.updateConnector(editingConn.id, {
          name: vals.name,
          connector_type: vals.connector_type,
          base_url: vals.base_url,
          auth_config: authConfig,
          webhook_secret: vals.webhook_secret?.trim() || undefined,
          field_mapping: mappingObj,
          is_default: vals.is_default,
          enabled: vals.enabled,
        });
        message.success("ITSM 适配器已更新");
      } else {
        await itsmApi.createConnector({
          name: vals.name,
          connector_type: vals.connector_type,
          base_url: vals.base_url,
          auth_config: authConfig,
          webhook_secret: vals.webhook_secret?.trim() || undefined,
          field_mapping: mappingObj,
          is_default: vals.is_default,
          enabled: vals.enabled,
        });
        message.success("ITSM 适配器已创建");
      }
      setConnModalOpen(false);
      await loadItsm();
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "保存 ITSM 适配器失败"));
    } finally {
      setConnSubmitting(false);
    }
  };

  // Mock Ticket handlers
  const handleSaveTicket = async () => {
    try {
      const vals = await ticketForm.validateFields();
      const ws = dayjs(vals.window_start);
      const we = dayjs(vals.window_end);
      if (!ws.isValid() || !we.isValid()) {
        message.error("请选择有效的变更窗口起止时间");
        return;
      }
      setTicketSubmitting(true);
      if (editingTicket) {
        await itsmApi.updateMockTicket(editingTicket.id, {
          title: vals.title,
          status: vals.status,
          window_start: ws.toISOString(),
          window_end: we.toISOString(),
          related_ci_ids: vals.related_ci_ids || [],
        });
        message.success("演练变更单已更新");
      } else {
        await itsmApi.createMockTicket({
          ticket_no: vals.ticket_no.trim(),
          ticket_type: "CHANGE",
          title: vals.title,
          status: vals.status,
          window_start: ws.toISOString(),
          window_end: we.toISOString(),
          related_ci_ids: vals.related_ci_ids || [],
        });
        message.success("演练变更单已创建");
      }
      setTicketModalOpen(false);
      await loadItsm();
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "保存演练变更单失败"));
    } finally {
      setTicketSubmitting(false);
    }
  };

  const handleQuickActivateTicket = async (r: MockITSMTicket) => {
    try {
      await itsmApi.updateMockTicket(r.id, {
        status: "SCHEDULED_FOR_IMPLEMENTATION",
        window_start: dayjs().subtract(1, "hour").toISOString(),
        window_end: dayjs().add(7, "day").toISOString(),
      });
      message.success(`变更单 ${r.ticket_no} 已切为可实施状态且窗口顺延 7 天`);
      await loadItsm();
    } catch (err) {
      message.error(getErrorMessage(err, "快捷顺延变更单失败"));
    }
  };

  const handleTriggerWebhook = async () => {
    try {
      const vals = await webhookForm.validateFields();
      setWebhookSubmitting(true);
      const res = await itsmApi.triggerWebhook(vals.connector_id, vals.webhook_token, {
        external_ticket_id: vals.ticket_no,
        ticket_type: "CHANGE",
        target_workflow_id: vals.workflow_id,
        targets: { ci_ids: vals.ci_ids || [] },
        requested_by: "itsm-demo-simulator",
      });
      message.success(`ITSM Webhook 触发成功！执行 ID: ${res.execution_id.slice(0, 8)}`);
      setWebhookOpen(false);
      navigate(`/executions?executionId=${res.execution_id}`);
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      notification.error({
        message: "ITSM Webhook 触发被安全边界拦截",
        description: getErrorMessage(err),
      });
    } finally {
      setWebhookSubmitting(false);
    }
  };

  const llmColumns: ColumnsType<LLMProvider> = [
    {
      title: "配置名称",
      key: "name",
      width: 190,
      render: (_, r) => (
        <Space size={6}>
          <RobotOutlined style={{ color: "#7c3aed" }} />
          <span style={{ fontWeight: 600 }}>{r.name}</span>
          {r.is_default && <Tag color="purple">默认</Tag>}
        </Space>
      ),
    },
    {
      title: "Base URL",
      dataIndex: "base_url",
      width: 260,
      render: (val) => <span className="mono-text" style={{ fontSize: 12 }}>{val}</span>,
    },
    { title: "模型标识", dataIndex: "model_name", width: 170, render: (v) => <Tag color="geekblue">{v}</Tag> },
    {
      title: "API Key 保护",
      dataIndex: "has_api_key",
      width: 150,
      render: (hasKey: boolean) =>
        hasKey ? (
          <Space size={4}>
            <LockOutlined style={{ color: "#16a34a" }} />
            <Tag color="success">AES-256-GCM</Tag>
          </Space>
        ) : (
          <Tag>本地免密</Tag>
        ),
    },
    { title: "状态", dataIndex: "enabled", width: 85, render: (en: boolean) => (en ? <Tag color="success">启用</Tag> : <Tag>停用</Tag>) },
    {
      title: "操作",
      key: "op",
      fixed: "right",
      width: 195,
      render: (_, r) => (
        <Space size={4}>
          <Button
            type="link"
            size="small"
            icon={<ApiOutlined />}
            disabled={!isAdmin}
            loading={testingId === r.id}
            onClick={async () => {
              setTestingId(r.id);
              try {
                const res = await llmProvidersApi.test(r.id);
                if (res.ok) notification.success({ message: `连通正常：${r.name}`, description: res.message });
                else notification.error({ message: `连通异常：${r.name}`, description: res.message });
              } catch (e) {
                message.error(getErrorMessage(e));
              } finally {
                setTestingId(null);
              }
            }}
          >
            测试
          </Button>
          <Button
            type="link"
            size="small"
            icon={<EditOutlined />}
            disabled={!isAdmin}
            onClick={() => {
              setEditingLlm(r);
              llmForm.setFieldsValue({
                name: r.name,
                base_url: r.base_url,
                model_name: r.model_name,
                api_key: "",
                is_default: r.is_default,
                enabled: r.enabled,
              });
              setLlmModalOpen(true);
            }}
          >
            编辑
          </Button>
          <Popconfirm
            title={`确认删除 ${r.name}？`}
            okText="删除"
            cancelText="取消"
            disabled={!isAdmin}
            onConfirm={async () => {
              try {
                await llmProvidersApi.remove(r.id);
                message.success("模型配置已删除");
                await loadLlm();
              } catch (err) {
                message.error(getErrorMessage(err, "删除模型配置失败"));
              }
            }}
          >
            <Button type="link" size="small" danger icon={<DeleteOutlined />} disabled={!isAdmin}>
              删除
            </Button>
          </Popconfirm>
        </Space>
      ),
    },
  ];

  const connColumns: ColumnsType<ITSMConnector> = [
    {
      title: "适配器名称",
      key: "name",
      width: 190,
      render: (_, r) => (
        <Space size={6}>
          <LinkOutlined style={{ color: "#2563eb" }} />
          <span style={{ fontWeight: 600 }}>{r.name}</span>
          {r.is_default && <Tag color="blue">默认</Tag>}
        </Space>
      ),
    },
    {
      title: "类型预设",
      dataIndex: "connector_type",
      width: 135,
      render: (t: ITSMConnectorType) => <Tag color="geekblue">{t}</Tag>,
    },
    { title: "地址", dataIndex: "base_url", width: 220, render: (v) => <span className="mono-text">{v}</span> },
    {
      title: "Webhook 令牌",
      dataIndex: "has_webhook_secret",
      width: 150,
      render: (ok: boolean) => (ok ? <Tag color="success">AES-256-GCM 已配置</Tag> : <Tag>未配置</Tag>),
    },
    { title: "状态", dataIndex: "enabled", width: 80, render: (en: boolean) => (en ? <Tag color="success">启用</Tag> : <Tag>停用</Tag>) },
    {
      title: "操作",
      key: "op",
      fixed: "right",
      width: 245,
      render: (_, r) => (
        <Space size={2}>
          <Button
            type="link"
            size="small"
            icon={<BookOutlined />}
            onClick={() => setGuideConn(r)}
          >
            接入指引
          </Button>
          <Button
            type="link"
            size="small"
            icon={<EditOutlined />}
            disabled={!isAdmin}
            onClick={() => {
              setEditingConn(r);
              connForm.setFieldsValue({
                name: r.name,
                connector_type: r.connector_type,
                base_url: r.base_url,
                auth_username: "",
                auth_password: "",
                auth_token: "",
                auth_api_key: "",
                webhook_secret: "",
                field_mapping_json: JSON.stringify(r.field_mapping || {}, null, 2),
                is_default: r.is_default,
                enabled: r.enabled,
              });
              setConnModalOpen(true);
            }}
          >
            配置映射
          </Button>
          <Popconfirm
            title={`确认删除适配器 ${r.name}？`}
            okText="删除"
            cancelText="取消"
            disabled={!isAdmin}
            onConfirm={async () => {
              try {
                await itsmApi.deleteConnector(r.id);
                message.success("ITSM 适配器已删除");
                await loadItsm();
              } catch (err) {
                message.error(getErrorMessage(err, "删除适配器失败"));
              }
            }}
          >
            <Button type="link" size="small" danger icon={<DeleteOutlined />} disabled={!isAdmin}>
              删除
            </Button>
          </Popconfirm>
        </Space>
      ),
    },
  ];

  const ticketColumns: ColumnsType<MockITSMTicket> = [
    {
      title: "变更单号",
      dataIndex: "ticket_no",
      width: 145,
      render: (v) => <Tag color="geekblue" className="mono-text" style={{ marginInlineEnd: 0 }}>{v}</Tag>,
    },
    { title: "标题", dataIndex: "title", width: 210, ellipsis: true },
    {
      title: "审批状态",
      dataIndex: "status",
      width: 110,
      render: (st: string) => {
        const meta = MOCK_TICKET_STATUS_META[st] ?? { label: st, color: "default" };
        return (
          <Tooltip title={st}>
            <Tag color={meta.color} style={{ marginInlineEnd: 0 }}>
              {meta.label}
            </Tag>
          </Tooltip>
        );
      },
    },
    {
      title: "批准变更窗口",
      key: "window",
      width: 185,
      render: (_, r) => (
        <span className="mono-text" style={{ fontSize: 11.5, whiteSpace: "nowrap" }}>
          {dayjs(r.window_start).format("MM-DD HH:mm")} ~ {dayjs(r.window_end).format("MM-DD HH:mm")}
        </span>
      ),
    },
    {
      title: "关联生产 CI",
      dataIndex: "related_ci_ids",
      width: 120,
      render: (cis: string[]) => (
        <Space wrap size={4}>
          {(cis || []).map((c) => (
            <Tag key={c} className="mono-text" style={{ fontSize: 11, marginInlineEnd: 0 }}>{c}</Tag>
          ))}
        </Space>
      ),
    },
    {
      title: "回写日志",
      key: "wl",
      width: 95,
      render: (_, r) => (
        <Button type="link" size="small" icon={<FileTextOutlined />} onClick={() => setWorklogTicket(r)}>
          {r.worklogs?.length ?? 0} 条
        </Button>
      ),
    },
    {
      title: "操作",
      key: "op",
      fixed: "right",
      width: 215,
      render: (_, r) => (
        <Space size={2}>
          <Tooltip title={canManageMockTickets ? "一键审批并把变更窗口顺延至未来 7 天" : "仅 admin / reviewer 可操作"}>
            <Button
              type="link"
              size="small"
              disabled={!canManageMockTickets}
              onClick={() => void handleQuickActivateTicket(r)}
            >
              立即生效(+7天)
            </Button>
          </Tooltip>
          <Tooltip title={canManageMockTickets ? "编辑演练变更单" : "仅 admin / reviewer 可审批或维护变更单"}>
            <Button
              type="link"
              size="small"
              icon={<EditOutlined />}
              disabled={!canManageMockTickets}
              onClick={() => {
                setEditingTicket(r);
                ticketForm.setFieldsValue({
                  ticket_no: r.ticket_no,
                  title: r.title,
                  status: r.status,
                  window_start: dayjs(r.window_start),
                  window_end: dayjs(r.window_end),
                  related_ci_ids: r.related_ci_ids,
                });
                setTicketModalOpen(true);
              }}
            >
              编辑
            </Button>
          </Tooltip>
          {isAdmin && (
            <Popconfirm
              title={`删除演练单 ${r.ticket_no}？`}
              okText="删除"
              cancelText="取消"
              onConfirm={async () => {
                try {
                  await itsmApi.deleteMockTicket(r.id);
                  message.success("演练变更单已删除");
                  await loadItsm();
                } catch (err) {
                  message.error(getErrorMessage(err, "删除演练变更单失败"));
                }
              }}
            >
              <Button type="link" size="small" danger icon={<DeleteOutlined />} />
            </Popconfirm>
          )}
        </Space>
      ),
    },
  ];

  return (
    <Card className="ops-card" styles={{ body: { padding: "10px 20px 20px" } }}>
      <Tabs
        items={[
          {
            key: "llm",
            label: (
              <Space size={6}>
                <RobotOutlined />
                <span>AI 模型网关</span>
              </Space>
            ),
            children: (
              <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
                <Alert
                  type="success"
                  showIcon
                  icon={<SafetyCertificateOutlined />}
                  message="支持私有化 DeepSeek / Qwen（vLLM / Ollama）及云端 OpenAI 兼容端点；API Key 全程 AES-256-GCM 加密存储"
                />
                <div style={{ display: "flex", justifyContent: "flex-end" }}>
                  <Space>
                    <Button icon={<ReloadOutlined />} onClick={() => void loadLlm()} loading={llmLoading}>
                      刷新
                    </Button>
                    <Button
                      type="primary"
                      icon={<PlusOutlined />}
                      disabled={!isAdmin}
                      onClick={() => {
                        setEditingLlm(null);
                        llmForm.resetFields();
                        llmForm.setFieldsValue({ is_default: providers.length === 0, enabled: true });
                        setLlmModalOpen(true);
                      }}
                    >
                      新增模型配置
                    </Button>
                  </Space>
                </div>
                <Table
                  rowKey="id"
                  columns={llmColumns}
                  dataSource={providers}
                  loading={llmLoading}
                  scroll={{ x: 1050 }}
                  pagination={false}
                />
              </div>
            ),
          },
          {
            key: "itsm_connectors",
            label: (
              <Space size={6}>
                <LinkOutlined />
                <span>ITSM 双向适配器</span>
              </Space>
            ),
            children: (
              <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
                <Alert
                  type="info"
                  showIcon
                  message="统一 ITSM 适配层（内置自研 ITSM / BMC Helix / Ivanti / Mock 预设字段映射模板，零硬编码适配客户二开表单）"
                />
                <div style={{ display: "flex", justifyContent: "flex-end" }}>
                  <Space>
                    <Button icon={<ReloadOutlined />} onClick={() => void loadItsm()} loading={connLoading}>
                      刷新
                    </Button>
                    <Button
                      type="primary"
                      icon={<PlusOutlined />}
                      disabled={!isAdmin}
                      onClick={() => {
                        setEditingConn(null);
                        connForm.resetFields();
                        connForm.setFieldsValue({
                          connector_type: "bmc_helix",
                          base_url: "https://helix.corp.local/api/arsys/v1",
                          field_mapping_json: JSON.stringify(presets.bmc_helix || {}, null, 2),
                          is_default: false,
                          enabled: true,
                        });
                        setConnModalOpen(true);
                      }}
                    >
                      新增 ITSM 适配器
                    </Button>
                  </Space>
                </div>
                <Table
                  rowKey="id"
                  columns={connColumns}
                  dataSource={connectors}
                  loading={connLoading}
                  scroll={{ x: 960 }}
                  pagination={false}
                />
              </div>
            ),
          },
          {
            key: "mock_tickets",
            label: (
              <Space size={6}>
                <FileTextOutlined />
                <span>Mock ITSM 演练工单台</span>
              </Space>
            ),
            children: (
              <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
                <Alert
                  type="success"
                  showIcon
                  message="内置演练 ITSM 变更单库：支持演示「变更窗口放行 / 未审批拦截 / 执行日志自动回写 Worklog / Webhook 触发定稿 DAG」完整双向闭环"
                />
                <div style={{ display: "flex", justifyContent: "flex-end" }}>
                  <Space>
                    <Button icon={<ReloadOutlined />} onClick={() => void loadItsm()} loading={connLoading}>
                      刷新
                    </Button>
                    <Button
                      icon={<SendOutlined />}
                      onClick={() => {
                        const defConn = connectors.find((c) => c.connector_type === "mock_itsm") ?? connectors[0];
                        webhookForm.resetFields();
                        webhookForm.setFieldsValue({
                          connector_id: defConn?.id,
                          webhook_token: "demo-itsm-webhook-token-2026",
                          ticket_no: tickets[0]?.ticket_no,
                          ci_ids: ["ci-prd-01"],
                        });
                        setWebhookOpen(true);
                      }}
                    >
                      模拟 ITSM Webhook 触发
                    </Button>
                    <Button
                      type="primary"
                      icon={<PlusOutlined />}
                      disabled={!canManageMockTickets}
                      onClick={() => {
                        setEditingTicket(null);
                        ticketForm.resetFields();
                        ticketForm.setFieldsValue({
                          ticket_no: `CHG${dayjs().format("YYYYMMDDHHmm")}`,
                          status: "SCHEDULED_FOR_IMPLEMENTATION",
                          window_start: dayjs().subtract(1, "hour"),
                          window_end: dayjs().add(7, "day"),
                          related_ci_ids: ["ci-prd-01"],
                        });
                        setTicketModalOpen(true);
                      }}
                    >
                      新建演练变更单
                    </Button>
                  </Space>
                </div>
                <Table
                  rowKey="id"
                  columns={ticketColumns}
                  dataSource={tickets}
                  loading={connLoading}
                  scroll={{ x: 1020 }}
                  pagination={false}
                />
              </div>
            ),
          },
          {
            key: "mcp",
            label: (
              <Space size={6}>
                <ToolOutlined />
                <span>MCP 连接器与工具台</span>
              </Space>
            ),
            children: <MCPConnectorsTab />,
          },
          {
            key: "chatops",
            label: (
              <Space size={6}>
                <BellOutlined />
                <span>通知与 ChatOps</span>
              </Space>
            ),
            children: <ChatOpsTab />,
          },
        ]}
      />

      {/* LLM Modal */}
      <Modal
        title={editingLlm ? `编辑模型网关：${editingLlm.name}` : "新增 OpenAI 兼容模型网关"}
        open={llmModalOpen}
        onCancel={() => setLlmModalOpen(false)}
        onOk={() => void handleSaveLlm()}
        confirmLoading={llmSubmitting}
        okText="加密保存"
        cancelText="取消"
      >
        <Form form={llmForm} layout="vertical">
          <Form.Item name="name" label="配置名称" rules={[{ required: true }]}>
            <Input placeholder="DeepSeek-V3 / 内网 vLLM" />
          </Form.Item>
          <Form.Item name="base_url" label="Base URL" rules={[{ required: true }]}>
            <Input placeholder="https://api.deepseek.com/v1" />
          </Form.Item>
          <Form.Item name="model_name" label="模型名称" rules={[{ required: true }]}>
            <Input placeholder="deepseek-chat" />
          </Form.Item>
          <Form.Item name="api_key" label={editingLlm ? "API Key（留空保持不变）" : "API Key"}>
            <Input.Password placeholder="sk-..." />
          </Form.Item>
          <Space size={24}>
            <Form.Item name="is_default" label="默认网关" valuePropName="checked">
              <Switch />
            </Form.Item>
            <Form.Item name="enabled" label="启用" valuePropName="checked">
              <Switch />
            </Form.Item>
          </Space>
        </Form>
      </Modal>

      {/* ITSM Connector Modal */}
      <Modal
        title={editingConn ? `编辑 ITSM 适配器：${editingConn.name}` : "新增 ITSM 适配器"}
        open={connModalOpen}
        onCancel={() => setConnModalOpen(false)}
        onOk={() => void handleSaveConn()}
        confirmLoading={connSubmitting}
        okText="保存配置"
        cancelText="取消"
        width={620}
      >
        <Form form={connForm} layout="vertical">
          <Form.Item name="name" label="适配器名称" rules={[{ required: true }]}>
            <Input placeholder="如 prod-bmc-helix" />
          </Form.Item>
          <Space style={{ width: "100%" }} size={12}>
            <Form.Item name="connector_type" label="系统类型（切换自动加载预设映射）" style={{ flex: 1 }}>
              <Select
                onChange={(t: string) => {
                  connForm.setFieldValue("field_mapping_json", JSON.stringify(presets[t] || {}, null, 2));
                }}
                options={[
                  { label: "Mock ITSM（内置演练）", value: "mock_itsm" },
                  { label: "自研 ITSM", value: "self_itsm" },
                  { label: "BMC Helix ITSM", value: "bmc_helix" },
                  { label: "Ivanti Neurons for ITSM", value: "ivanti" },
                ]}
              />
            </Form.Item>
            <Form.Item name="base_url" label="API Base URL" style={{ flex: 1 }} rules={[{ required: true }]}>
              <Input />
            </Form.Item>
          </Space>
          <Form.Item name="webhook_secret" label="入向 Webhook 鉴权令牌（AES-256-GCM 加密，留空不改）">
            <Input.Password placeholder="调用 simple-trigger 的 X-ITSM-Token 或 Bearer 密钥" />
          </Form.Item>
          <Space style={{ width: "100%" }} size={12}>
            <Form.Item name="auth_username" label="回查账号（BMC Helix AR-JWT）" style={{ flex: 1 }}>
              <Input placeholder="留空表示不改" />
            </Form.Item>
            <Form.Item name="auth_password" label="回查密码（BMC Helix AR-JWT）" style={{ flex: 1 }}>
              <Input.Password placeholder="留空表示不改" />
            </Form.Item>
          </Space>
          <Space style={{ width: "100%" }} size={12}>
            <Form.Item name="auth_api_key" label="Ivanti rest_api_key（可选）" style={{ flex: 1 }}>
              <Input.Password placeholder="留空表示不改" />
            </Form.Item>
            <Form.Item name="auth_token" label="静态 Bearer / AR-JWT Token（可选）" style={{ flex: 1 }}>
              <Input.Password placeholder="留空表示不改" />
            </Form.Item>
          </Space>
          <Form.Item name="field_mapping_json" label="可配置字段与状态枚举映射 JSON">
            <Input.TextArea rows={8} className="mono-text" />
          </Form.Item>
          <Space size={24}>
            <Form.Item name="is_default" label="设为默认门禁数据源" valuePropName="checked">
              <Switch />
            </Form.Item>
            <Form.Item name="enabled" label="启用" valuePropName="checked">
              <Switch />
            </Form.Item>
          </Space>
        </Form>
      </Modal>

      {/* Mock Ticket Modal */}
      <Modal
        title={editingTicket ? `编辑变更单：${editingTicket.ticket_no}` : "新建演练 ITSM 变更单"}
        open={ticketModalOpen}
        onCancel={() => setTicketModalOpen(false)}
        onOk={() => void handleSaveTicket()}
        confirmLoading={ticketSubmitting}
        okText="保存"
        cancelText="取消"
        width={560}
      >
        <Form form={ticketForm} layout="vertical">
          <Form.Item name="ticket_no" label="变更单号" rules={[{ required: true }]}>
            <Input disabled={Boolean(editingTicket)} />
          </Form.Item>
          <Form.Item name="title" label="变更标题" rules={[{ required: true }]}>
            <Input />
          </Form.Item>
          <Form.Item name="status" label="工单状态" rules={[{ required: true }]}>
            <Select
              options={[
                { label: "SCHEDULED_FOR_IMPLEMENTATION（已审批可实施）", value: "SCHEDULED_FOR_IMPLEMENTATION" },
                { label: "IMPLEMENTATION_IN_PROGRESS（实施中）", value: "IMPLEMENTATION_IN_PROGRESS" },
                { label: "PENDING_APPROVAL（待审批 - 将拦截生产）", value: "PENDING_APPROVAL" },
                { label: "COMPLETED（已完成）", value: "COMPLETED" },
                { label: "REJECTED（已驳回）", value: "REJECTED" },
              ]}
            />
          </Form.Item>
          <Space style={{ width: "100%" }} size={12}>
            <Form.Item name="window_start" label="窗口开始时间" style={{ flex: 1 }} rules={[{ required: true, message: "请选择开始时间" }]}>
              <DatePicker showTime format="YYYY-MM-DD HH:mm:ss" style={{ width: "100%" }} />
            </Form.Item>
            <Form.Item name="window_end" label="窗口结束时间" style={{ flex: 1 }} rules={[{ required: true, message: "请选择结束时间" }]}>
              <DatePicker showTime format="YYYY-MM-DD HH:mm:ss" style={{ width: "100%" }} />
            </Form.Item>
          </Space>
          <Form.Item name="related_ci_ids" label="关联主机 CI ID 列表">
            <Select
              mode="tags"
              options={hosts.map((h) => ({ label: `${h.ci_id} (${h.hostname} · ${h.env_tag})`, value: h.ci_id }))}
            />
          </Form.Item>
        </Form>
      </Modal>

      {/* Worklogs Drawer */}
      <Drawer
        title={worklogTicket ? `工单自动回写日志：${worklogTicket.ticket_no}` : "工单回写日志"}
        open={Boolean(worklogTicket)}
        width={540}
        onClose={() => setWorklogTicket(null)}
      >
        {worklogTicket && (
          worklogTicket.worklogs?.length ? (
            <Timeline
              items={worklogTicket.worklogs.map((wl, i) => ({
                key: i,
                color: wl.status === "SUCCESS" ? "green" : wl.status === "FAILED" ? "red" : "blue",
                children: (
                  <div>
                    <div style={{ fontWeight: 600 }}>{wl.summary}</div>
                    <Text type="secondary" style={{ fontSize: 11.5 }}>
                      {dayjs(wl.time).format("YYYY-MM-DD HH:mm:ss")} · {wl.author}
                    </Text>
                    <pre
                      className="mono-text"
                      style={{
                        marginTop: 6,
                        padding: 10,
                        borderRadius: 6,
                        background: "#f8fafc",
                        border: "1px solid #e2e8f0",
                        fontSize: 11.5,
                        whiteSpace: "pre-wrap",
                      }}
                    >
                      {wl.detail}
                    </pre>
                  </div>
                ),
              }))}
            />
          ) : (
            <Alert type="info" showIcon message="该变更单尚无自动化执行回写记录；发起关联该单号的生产作业后将自动回写。" />
          )
        )}
      </Drawer>

      {/* Webhook Trigger Simulator Modal */}
      <Modal
        title="模拟 ITSM 审批通过 Webhook 触发定稿 DAG 编排"
        open={webhookOpen}
        onCancel={() => setWebhookOpen(false)}
        onOk={() => void handleTriggerWebhook()}
        confirmLoading={webhookSubmitting}
        okText="发送 Webhook 请求"
        cancelText="取消"
      >
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 14 }}
          message="安全红线：Webhook 仅允许触发已定稿（PUBLISHED）的 DAG 编排模板，并强制校验 X-ITSM-Token 与变更窗口"
        />
        <Form form={webhookForm} layout="vertical">
          <Form.Item name="connector_id" label="ITSM 适配器" rules={[{ required: true }]}>
            <Select options={connectors.map((c) => ({ label: `${c.name} (${c.connector_type})`, value: c.id }))} />
          </Form.Item>
          <Form.Item name="webhook_token" label="X-ITSM-Token" rules={[{ required: true }]}>
            <Input.Password />
          </Form.Item>
          <Form.Item name="ticket_no" label="关联变更单号" rules={[{ required: true }]}>
            <Select options={tickets.map((t) => ({ label: `${t.ticket_no} [${t.status}]`, value: t.ticket_no }))} />
          </Form.Item>
          <Form.Item name="workflow_id" label="目标编排模板（须为 PUBLISHED）" rules={[{ required: true }]}>
            <Select
              options={workflows.map((w) => ({
                label: `${w.name} (${w.status})`,
                value: w.id,
              }))}
            />
          </Form.Item>
          <Form.Item name="ci_ids" label="目标主机 CI">
            <Select mode="tags" options={hosts.map((h) => ({ label: `${h.ci_id} (${h.env_tag})`, value: h.ci_id }))} />
          </Form.Item>
        </Form>
      </Modal>

      {/* 5-Minute Field Onboarding Guide Drawer (BMC Helix / Ivanti / Self ITSM) */}
      <Drawer
        open={Boolean(guideConn)}
        onClose={() => setGuideConn(null)}
        width={680}
        title={guideConn ? `5 分钟现场接入向导 · ${guideConn.name} (${guideConn.connector_type})` : "接入指引"}
      >
        {guideConn && (() => {
          const triggerUrl = `${window.location.origin}/api/v1/integrations/itsm/${guideConn.id}/simple-trigger`;
          const isBmc = guideConn.connector_type === "bmc_helix";
          const isIvanti = guideConn.connector_type === "ivanti";
          const sampleWorkflow = workflows.find((w) => w.status === "PUBLISHED")?.name || "已定稿编排名称";
          const flatBody = isBmc
            ? {
                ticket_no: "${Infrastructure Change ID}$",
                workflow: sampleWorkflow,
                hosts: "${CI Name}$",
                requester: "${Submitter}$",
                params: "NGINX_CONF=/etc/nginx/nginx.conf,DRY_RUN=false",
              }
            : isIvanti
              ? {
                  ticket_no: "$(ChangeNumber)",
                  workflow: sampleWorkflow,
                  hosts: "$(LinkedCIIds)",
                  requester: "$(Owner)",
                  params: "NGINX_CONF=/etc/nginx/nginx.conf,DRY_RUN=false",
                }
              : {
                  ticket_no: "CHG20261209001",
                  workflow: sampleWorkflow,
                  hosts: "ci-prd-01,target-dev-01",
                  requester: "itsm-operator",
                  params: "DISK_WARN_PCT=80",
                };
          const jsonStr = JSON.stringify(flatBody, null, 2);
          const curlCmd = `curl -X POST "${triggerUrl}" \\\n  -H "Content-Type: application/json" \\\n  -H "X-ITSM-Token: <你的Webhook令牌>" \\\n  -d '${JSON.stringify({
            ticket_no: "CHG20261209001",
            workflow: sampleWorkflow,
            hosts: "ci-prd-01",
            requester: "field-test",
            params: "DISK_WARN_PCT=80",
          })}'`;

          const copyText = (txt: string, label: string) => {
            const fallbackCopy = () => {
              const ta = document.createElement("textarea");
              ta.value = txt;
              ta.style.position = "fixed";
              ta.style.opacity = "0";
              document.body.appendChild(ta);
              ta.select();
              document.execCommand("copy");
              document.body.removeChild(ta);
            };
            if (navigator.clipboard?.writeText) {
              navigator.clipboard.writeText(txt).then(
                () => message.success(`已复制${label}`),
                () => {
                  fallbackCopy();
                  message.success(`已复制${label}`);
                },
              );
            } else {
              fallbackCopy();
              message.success(`已复制${label}`);
            }
          };

          return (
            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <Alert
                type="success"
                showIcon
                message="外轻内重极简接入：外部 ITSM 仅需 1 次扁平 POST 请求；变更单反查、AR-JWT/OData 换票、PRD 变更门禁校验与 WorkLog 自动回写全由本平台自动完成，无需配置反向回调！"
              />
              <Card
                size="small"
                title="1. 极简扁平触发 URL（POST）"
                extra={
                  <Button size="small" icon={<CopyOutlined />} onClick={() => copyText(triggerUrl, "触发 URL")}>
                    复制 URL
                  </Button>
                }
              >
                <div className="mono-text" style={{ fontSize: 12, wordBreak: "break-all" }}>
                  {triggerUrl}
                </div>
              </Card>
              <Card size="small" title="2. 静态鉴权 Header（任选其一，无需算 HMAC 签名）">
                <pre className="mono-text" style={{ margin: 0, fontSize: 12 }}>
                  {`Content-Type: application/json\nX-ITSM-Token: <管理员配置的 Webhook 令牌>\n# 或使用 Bearer：\nAuthorization: Bearer <管理员配置的 Webhook 令牌>`}
                </pre>
              </Card>
              <Card
                size="small"
                title={
                  isBmc
                    ? "3. BMC Helix AR System Filter REST Action 扁平 JSON 映射模板"
                    : isIvanti
                      ? "3. Ivanti Quick Action Web Request 扁平 JSON 映射模板"
                      : "3. 5 行极简扁平 JSON 入参模板"
                }
                extra={
                  <Button size="small" icon={<CopyOutlined />} onClick={() => copyText(jsonStr, "JSON 模板")}>
                    复制 JSON
                  </Button>
                }
              >
                <pre className="mono-text" style={{ margin: 0, fontSize: 12, whiteSpace: "pre-wrap" }}>
                  {jsonStr}
                </pre>
              </Card>
              <Card
                size="small"
                title="4. 一键实测 curl 命令"
                extra={
                  <Button size="small" icon={<CopyOutlined />} onClick={() => copyText(curlCmd, "curl 命令")}>
                    复制 curl
                  </Button>
                }
              >
                <pre className="mono-text" style={{ margin: 0, fontSize: 11.5, whiteSpace: "pre-wrap" }}>
                  {curlCmd}
                </pre>
              </Card>
            </div>
          );
        })()}
      </Drawer>
    </Card>
  );
};
