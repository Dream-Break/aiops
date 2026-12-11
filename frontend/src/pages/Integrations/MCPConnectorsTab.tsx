import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ApiOutlined,
  CheckCircleOutlined,
  CloseCircleOutlined,
  CodeOutlined,
  DeleteOutlined,
  EditOutlined,
  ExportOutlined,
  LockOutlined,
  PlayCircleOutlined,
  PlusOutlined,
  ReloadOutlined,
  ToolOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Divider,
  Drawer,
  Form,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import { getErrorMessage } from "../../api/client";
import { mcpApi } from "../../api/endpoints";
import { useAuth } from "../../contexts/AuthContext";
import type {
  ConnectionMode,
  MCPConnector,
  MCPConnectorCategory,
  MCPConnectorType,
  MCPToolInvokeResult,
  MCPToolSchema,
} from "../../types/api";

const { Text } = Typography;

const CATEGORY_OPTIONS: Array<{ label: string; value: MCPConnectorCategory }> = [
  { label: "监控告警 (monitoring)", value: "monitoring" },
  { label: "日志检索 (logging)", value: "logging" },
  { label: "CI/CD 交付 (cicd)", value: "cicd" },
  { label: "资产发现 (discovery)", value: "discovery" },
  { label: "外部 CMDB (cmdb)", value: "cmdb" },
  { label: "自定义 MCP (custom_mcp)", value: "custom_mcp" },
];

const CONNECTOR_TYPE_OPTIONS: Array<{ label: string; value: MCPConnectorType; defaultCategory: MCPConnectorCategory }> = [
  { label: "Zabbix", value: "zabbix", defaultCategory: "monitoring" },
  { label: "Prometheus", value: "prometheus", defaultCategory: "monitoring" },
  { label: "Elasticsearch / ELK", value: "elasticsearch", defaultCategory: "logging" },
  { label: "GitLab", value: "gitlab", defaultCategory: "cicd" },
  { label: "Jenkins", value: "jenkins", defaultCategory: "cicd" },
  { label: "BMC Discovery", value: "bmc_discovery", defaultCategory: "discovery" },
  { label: "外部 CMDB", value: "external_cmdb", defaultCategory: "cmdb" },
  { label: "Custom MCP (HTTP/SSE)", value: "custom_mcp_http", defaultCategory: "custom_mcp" },
];

export const ModeBadge: React.FC<{ mode?: string | null }> = ({ mode }) =>
  mode === "demo_mock" ? (
    <Tag color="gold" style={{ marginInlineEnd: 0 }}>
      演练模拟数据源（Demo Mock）
    </Tag>
  ) : (
    <Tag color="green" style={{ marginInlineEnd: 0 }}>
      真实连接（Live）
    </Tag>
  );

export const MCPConnectorsTab: React.FC = () => {
  const { isAdmin, canOperate } = useAuth();
  const { message, notification } = App.useApp();

  const [connectors, setConnectors] = useState<MCPConnector[]>([]);
  const [tools, setTools] = useState<MCPToolSchema[]>([]);
  const [loading, setLoading] = useState(false);
  const [testingId, setTestingId] = useState<string | null>(null);

  const [categoryFilter, setCategoryFilter] = useState<string | undefined>(undefined);
  const [permFilter, setPermFilter] = useState<string | undefined>(undefined);

  // Connector modal
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<MCPConnector | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [form] = Form.useForm();

  // Tool invoke drawer
  const [activeTool, setActiveTool] = useState<MCPToolSchema | null>(null);
  const [invokeArgsJson, setInvokeArgsJson] = useState("{}");
  const [invoking, setInvoking] = useState(false);
  const [invokeResult, setInvokeResult] = useState<MCPToolInvokeResult | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [cList, tList] = await Promise.all([mcpApi.listConnectors(), mcpApi.listTools()]);
      setConnectors(cList);
      setTools(tList);
    } catch (err) {
      message.error(getErrorMessage(err, "加载 MCP 连接器与工具台失败"));
    } finally {
      setLoading(false);
    }
  }, [message]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const filteredTools = useMemo(() => {
    return tools.filter((t) => {
      if (categoryFilter && t.category !== categoryFilter) return false;
      if (permFilter && t.permission_level !== permFilter) return false;
      return true;
    });
  }, [tools, categoryFilter, permFilter]);

  const handleSave = async () => {
    try {
      const vals = await form.validateFields();
      let authConfig: Record<string, unknown> | undefined;
      if (vals.auth_config_json?.trim()) {
        try {
          authConfig = JSON.parse(vals.auth_config_json);
        } catch {
          message.error("认证凭据配置必须为合法 JSON 对象");
          return;
        }
      }
      let extraConfig: Record<string, unknown> = {};
      if (vals.extra_config_json?.trim()) {
        try {
          extraConfig = JSON.parse(vals.extra_config_json);
        } catch {
          message.error("扩展参数 extra_config 必须为合法 JSON 对象");
          return;
        }
      }

      setSubmitting(true);
      if (editing) {
        await mcpApi.updateConnector(editing.id, {
          name: vals.name,
          category: vals.category,
          connector_type: vals.connector_type,
          connection_mode: vals.connection_mode,
          base_url: vals.base_url,
          external_ui_url: vals.external_ui_url?.trim() || undefined,
          auth_config: authConfig,
          webhook_secret: vals.webhook_secret?.trim() || undefined,
          extra_config: extraConfig,
          enabled: vals.enabled,
        });
        message.success("MCP 连接器已更新");
      } else {
        await mcpApi.createConnector({
          name: vals.name,
          category: vals.category,
          connector_type: vals.connector_type,
          connection_mode: vals.connection_mode as ConnectionMode,
          base_url: vals.base_url,
          external_ui_url: vals.external_ui_url?.trim() || undefined,
          auth_config: authConfig,
          webhook_secret: vals.webhook_secret?.trim() || undefined,
          extra_config: extraConfig,
          enabled: vals.enabled,
        });
        message.success("MCP 连接器已加密注册");
      }
      setModalOpen(false);
      await loadData();
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "保存 MCP 连接器失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const openInvokeDrawer = (tool: MCPToolSchema) => {
    setActiveTool(tool);
    setInvokeResult(null);
    const props = (tool.input_schema?.properties ?? {}) as Record<string, { default?: unknown }>;
    const sample: Record<string, unknown> = {};
    for (const [k, meta] of Object.entries(props)) {
      if (meta && meta.default !== undefined) {
        sample[k] = meta.default;
      }
    }
    setInvokeArgsJson(JSON.stringify(sample, null, 2));
  };

  const handleInvokeTool = async () => {
    if (!activeTool) return;
    let parsedArgs: Record<string, unknown> = {};
    if (invokeArgsJson.trim()) {
      try {
        parsedArgs = JSON.parse(invokeArgsJson);
      } catch {
        message.error("调用入参必须为合法 JSON");
        return;
      }
    }
    setInvoking(true);
    try {
      const res = await mcpApi.invokeTool({
        connector_id: activeTool.connector_id,
        tool_name: activeTool.name,
        arguments: parsedArgs,
      });
      setInvokeResult(res);
      message.success(`MCP 工具 ${res.tool_id} 调用成功（${res.duration_ms}ms）`);
    } catch (err) {
      notification.error({
        message: "MCP 工具调用被拦截或失败",
        description: getErrorMessage(err),
      });
    } finally {
      setInvoking(false);
    }
  };

  const connectorColumns: ColumnsType<MCPConnector> = [
    {
      title: "连接器名称",
      key: "name",
      width: 175,
      render: (_, r) => (
        <Space size={5}>
          <ToolOutlined style={{ color: "#0284c7" }} />
          <Text strong ellipsis={{ tooltip: r.name }} style={{ maxWidth: 140 }}>
            {r.name}
          </Text>
        </Space>
      ),
    },
    {
      title: "分类 / 类型",
      key: "type",
      width: 145,
      render: (_, r) => (
        <Space size={4} wrap>
          <Tag color="geekblue" style={{ marginInlineEnd: 0, fontSize: 11 }}>
            {r.connector_type}
          </Tag>
          <Tag style={{ marginInlineEnd: 0, fontSize: 11 }}>{r.category}</Tag>
        </Space>
      ),
    },
    {
      title: "运行模式",
      dataIndex: "connection_mode",
      width: 180,
      render: (m: ConnectionMode) => <ModeBadge mode={m} />,
    },
    {
      title: "端点与凭据保护",
      key: "endpoint",
      width: 230,
      render: (_, r) => (
        <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <Text ellipsis={{ tooltip: r.base_url }} className="mono-text" style={{ fontSize: 11.5, maxWidth: 215 }}>
            {r.base_url}
          </Text>
          <Space size={4} wrap>
            {r.has_auth_config ? (
              <Tag color="success" icon={<LockOutlined />} style={{ fontSize: 11, marginInlineEnd: 0 }}>
                AES-256-GCM
              </Tag>
            ) : (
              <Tag style={{ fontSize: 11, marginInlineEnd: 0 }}>无凭据</Tag>
            )}
            {r.has_webhook_secret && (
              <Tag color="purple" style={{ fontSize: 11, marginInlineEnd: 0 }}>
                Webhook 验签
              </Tag>
            )}
          </Space>
        </div>
      ),
    },
    {
      title: "健康状态",
      key: "health",
      width: 85,
      render: (_, r) => (
        <Tooltip title={r.last_health_message || "尚未探测"}>
          {r.last_health_status === "ok" ? (
            <Tag color="success" icon={<CheckCircleOutlined />} style={{ marginInlineEnd: 0 }}>
              正常
            </Tag>
          ) : r.last_health_status === "error" ? (
            <Tag color="error" icon={<CloseCircleOutlined />} style={{ marginInlineEnd: 0 }}>
              异常
            </Tag>
          ) : (
            <Tag style={{ marginInlineEnd: 0 }}>未知</Tag>
          )}
        </Tooltip>
      ),
    },
    {
      title: "操作",
      key: "op",
      width: 175,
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
                const res = await mcpApi.testConnector(r.id);
                if (res.ok) notification.success({ message: `连通正常：${r.name}`, description: res.message });
                else notification.error({ message: `连通异常：${r.name}`, description: res.message });
                await loadData();
              } catch (err) {
                message.error(getErrorMessage(err));
              } finally {
                setTestingId(null);
              }
            }}
          >
            测试
          </Button>
          {r.external_ui_url && (
            <Tooltip title="穿透打开原系统控制台">
              <Button
                type="link"
                size="small"
                icon={<ExportOutlined />}
                href={r.external_ui_url}
                target="_blank"
                rel="noopener noreferrer"
              />
            </Tooltip>
          )}
          <Button
            type="link"
            size="small"
            icon={<EditOutlined />}
            disabled={!isAdmin}
            onClick={() => {
              setEditing(r);
              form.setFieldsValue({
                name: r.name,
                category: r.category,
                connector_type: r.connector_type,
                connection_mode: r.connection_mode,
                base_url: r.base_url,
                external_ui_url: r.external_ui_url || "",
                auth_config_json: "",
                webhook_secret: "",
                extra_config_json: JSON.stringify(r.extra_config || {}, null, 2),
                enabled: r.enabled,
              });
              setModalOpen(true);
            }}
          >
            编辑
          </Button>
          <Popconfirm
            title={`确认删除连接器 ${r.name}？`}
            okText="删除"
            cancelText="取消"
            disabled={!isAdmin}
            onConfirm={async () => {
              try {
                await mcpApi.deleteConnector(r.id);
                await loadData();
              } catch (err) {
                message.error(getErrorMessage(err));
              }
            }}
          >
            <Button type="link" size="small" danger icon={<DeleteOutlined />} disabled={!isAdmin} />
          </Popconfirm>
        </Space>
      ),
    },
  ];

  const toolColumns: ColumnsType<MCPToolSchema> = [
    {
      title: "标准 Tool ID",
      dataIndex: "tool_id",
      width: 215,
      render: (id: string) => (
        <Tag color="cyan" className="mono-text" style={{ marginInlineEnd: 0 }}>
          {id}
        </Tag>
      ),
    },
    {
      title: "所属连接器",
      key: "conn",
      width: 185,
      render: (_, r) => (
        <Space direction="vertical" size={2}>
          <span style={{ fontWeight: 500 }}>{r.connector_name}</span>
          <ModeBadge mode={r.connection_mode} />
        </Space>
      ),
    },
    {
      title: "权限级别",
      dataIndex: "permission_level",
      width: 105,
      render: (perm: string) =>
        perm === "WRITE" ? (
          <Tag color="volcano">WRITE (写)</Tag>
        ) : (
          <Tag color="blue">READ (只读)</Tag>
        ),
    },
    {
      title: "工具能力说明",
      dataIndex: "description",
      width: 340,
      ellipsis: { showTitle: true },
    },
    {
      title: "调试",
      key: "debug",
      width: 105,
      render: (_, r) => {
        const disabled = r.permission_level === "WRITE" && !canOperate;
        return (
          <Tooltip title={disabled ? "WRITE 级工具仅限 admin / operator 调用" : "受控调试并写入审计"}>
            <Button
              type="primary"
              ghost
              size="small"
              icon={<PlayCircleOutlined />}
              disabled={disabled}
              onClick={() => openInvokeDrawer(r)}
            >
              调试调用
            </Button>
          </Tooltip>
        );
      },
    },
  ];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <Alert
        type="info"
        showIcon
        message="MCP 统一连接器底座（「一鱼多吃」）：同一套适配器同时服务统一可观测/交付门户、DAG 编排节点、资产同步桥梁及全局 AI 排障助手。所有凭据 AES-256-GCM 密文落库且内置 SSRF / 禁重定向保护。"
      />

      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
        <span style={{ fontWeight: 600, fontSize: 15 }}>已注册 MCP 连接器（{connectors.length}）</span>
        <Space>
          <Button icon={<ReloadOutlined />} onClick={() => void loadData()} loading={loading}>
            刷新
          </Button>
          <Button
            type="primary"
            icon={<PlusOutlined />}
            disabled={!isAdmin}
            onClick={() => {
              setEditing(null);
              form.resetFields();
              form.setFieldsValue({
                category: "monitoring",
                connector_type: "zabbix",
                connection_mode: "live",
                extra_config_json: "{}",
                enabled: true,
              });
              setModalOpen(true);
            }}
          >
            新增 MCP 连接器
          </Button>
        </Space>
      </div>

      <Table
        rowKey="id"
        columns={connectorColumns}
        dataSource={connectors}
        loading={loading}
        scroll={{ x: 980 }}
        pagination={false}
        size="middle"
      />

      <Divider style={{ margin: "6px 0" }} />

      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
        <Space>
          <CodeOutlined style={{ color: "#0284c7" }} />
          <span style={{ fontWeight: 600, fontSize: 15 }}>标准 MCP Tools 注册清单与受控调试台（{filteredTools.length}）</span>
        </Space>
        <Space wrap>
          <Select
            allowClear
            placeholder="按分类筛选"
            style={{ width: 170 }}
            value={categoryFilter}
            onChange={setCategoryFilter}
            options={CATEGORY_OPTIONS}
          />
          <Select
            allowClear
            placeholder="按权限筛选"
            style={{ width: 140 }}
            value={permFilter}
            onChange={setPermFilter}
            options={[
              { label: "READ (只读)", value: "READ" },
              { label: "WRITE (写)", value: "WRITE" },
            ]}
          />
        </Space>
      </div>

      <Table
        rowKey={(r) => `${r.connector_id}-${r.name}`}
        columns={toolColumns}
        dataSource={filteredTools}
        loading={loading}
        scroll={{ x: 920 }}
        pagination={{ pageSize: 8, showSizeChanger: false }}
        size="middle"
      />

      {/* Connector Modal */}
      <Modal
        title={editing ? `编辑 MCP 连接器：${editing.name}` : "注册 MCP 连接器"}
        open={modalOpen}
        onCancel={() => setModalOpen(false)}
        onOk={() => void handleSave()}
        confirmLoading={submitting}
        okText="加密保存"
        cancelText="取消"
        width={650}
      >
        <Form form={form} layout="vertical">
          <Space style={{ width: "100%" }} size={12}>
            <Form.Item name="name" label="连接器名称" style={{ flex: 1 }} rules={[{ required: true }]}>
              <Input placeholder="如 prod-zabbix-01" />
            </Form.Item>
            <Form.Item name="connection_mode" label="运行模式" style={{ width: 180 }} rules={[{ required: true }]}>
              <Select
                options={[
                  { label: "真实连接 (Live)", value: "live" },
                  { label: "演练模拟 (Demo Mock)", value: "demo_mock" },
                ]}
              />
            </Form.Item>
          </Space>
          <Space style={{ width: "100%" }} size={12}>
            <Form.Item name="connector_type" label="适配器类型" style={{ flex: 1 }} rules={[{ required: true }]}>
              <Select
                options={CONNECTOR_TYPE_OPTIONS}
                onChange={(val: MCPConnectorType) => {
                  const found = CONNECTOR_TYPE_OPTIONS.find((o) => o.value === val);
                  if (found) form.setFieldValue("category", found.defaultCategory);
                }}
              />
            </Form.Item>
            <Form.Item name="category" label="能力分类" style={{ flex: 1 }} rules={[{ required: true }]}>
              <Select options={CATEGORY_OPTIONS} />
            </Form.Item>
          </Space>
          <Form.Item
            name="base_url"
            label="API Base URL（强制 http/https + SSRF/禁重定向保护）"
            rules={[{ required: true }]}
          >
            <Input placeholder="https://zabbix.internal/api_jsonrpc.php" />
          </Form.Item>
          <Form.Item name="external_ui_url" label="原系统控制台 UI 跳转地址（供门户「穿透至原系统」使用）">
            <Input placeholder="https://zabbix.internal" />
          </Form.Item>
          <Form.Item
            name="auth_config_json"
            label={editing ? "认证凭据 JSON（AES-256-GCM 加密，留空保持不变）" : "认证凭据 JSON（AES-256-GCM 加密）"}
          >
            <Input.TextArea
              rows={2}
              className="mono-text"
              placeholder='{"token": "..."} 或 {"username": "...", "password": "..."}'
            />
          </Form.Item>
          <Form.Item
            name="webhook_secret"
            label="Webhook / Push Token 密钥（AES-256-GCM 加密，留空不改）"
          >
            <Input.Password placeholder="供告警 Webhook 或 Discovery Push API 验签" />
          </Form.Item>
          <Form.Item name="extra_config_json" label="扩展配置 extra_config JSON">
            <Input.TextArea rows={3} className="mono-text" />
          </Form.Item>
          <Form.Item name="enabled" label="启用连接器" valuePropName="checked">
            <Switch />
          </Form.Item>
        </Form>
      </Modal>

      {/* Tool Invoke Drawer */}
      <Drawer
        title={
          activeTool ? (
            <Space>
              <CodeOutlined />
              <span>MCP 工具受控调试：{activeTool.tool_id}</span>
              <Tag color={activeTool.permission_level === "WRITE" ? "volcano" : "blue"}>
                {activeTool.permission_level}
              </Tag>
            </Space>
          ) : (
            "MCP 工具调试"
          )
        }
        open={Boolean(activeTool)}
        onClose={() => setActiveTool(null)}
        width={620}
      >
        {activeTool && (
          <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
            <Alert
              type={activeTool.permission_level === "WRITE" ? "warning" : "info"}
              showIcon
              message={activeTool.description}
              description={`连接器：${activeTool.connector_name}（${activeTool.connection_mode}）· 所有调用全量写入安全审计日志`}
            />
            <div>
              <div style={{ fontWeight: 600, marginBottom: 6 }}>Input Schema（参数定义）</div>
              <pre
                className="mono-text"
                style={{
                  background: "#f8fafc",
                  border: "1px solid #e2e8f0",
                  borderRadius: 8,
                  padding: 10,
                  fontSize: 12,
                  maxHeight: 160,
                  overflow: "auto",
                }}
              >
                {JSON.stringify(activeTool.input_schema, null, 2)}
              </pre>
            </div>
            <div>
              <div style={{ fontWeight: 600, marginBottom: 6 }}>调用入参 JSON</div>
              <Input.TextArea
                rows={5}
                className="mono-text"
                value={invokeArgsJson}
                onChange={(e) => setInvokeArgsJson(e.target.value)}
              />
            </div>
            <Button
              type="primary"
              icon={<PlayCircleOutlined />}
              loading={invoking}
              onClick={() => void handleInvokeTool()}
            >
              执行调用并记录审计
            </Button>

            {invokeResult && (
              <div>
                <div style={{ fontWeight: 600, marginBottom: 6 }}>
                  返回结果（耗时 {invokeResult.duration_ms}ms · 模式：{invokeResult.connection_mode}）
                </div>
                <pre
                  className="mono-text"
                  style={{
                    background: "#0f172a",
                    color: "#e2e8f0",
                    borderRadius: 8,
                    padding: 12,
                    fontSize: 12,
                    maxHeight: 300,
                    overflow: "auto",
                  }}
                >
                  {JSON.stringify(invokeResult.result, null, 2)}
                </pre>
              </div>
            )}
          </div>
        )}
      </Drawer>
    </div>
  );
};
