import React, { useCallback, useEffect, useState } from "react";
import {
  DeleteOutlined,
  PlusOutlined,
  RobotOutlined,
  SafetyCertificateOutlined,
  SettingOutlined,
  ToolOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  Drawer,
  Empty,
  Form,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Typography,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs from "dayjs";
import { getErrorMessage } from "../../api/client";
import { agentsApi, copilotApi, knowledgeApi } from "../../api/endpoints";
import { CopilotChatPanel } from "../../components/CopilotChatPanel";
import { useAuth } from "../../contexts/AuthContext";
import { useCopilot } from "../../contexts/CopilotContext";
import type { AIAgent, AIChatSession, KnowledgeBase, ReadOnlyToolCatalog } from "../../types/api";

const { Text } = Typography;

const TOOL_CATEGORIES = [
  { label: "监控告警 (monitoring)", value: "monitoring" },
  { label: "日志检索 (logging)", value: "logging" },
  { label: "CI/CD 交付 (cicd)", value: "cicd" },
  { label: "资产 CMDB (cmdb)", value: "cmdb" },
  { label: "自动化资产 (automation)", value: "automation" },
  { label: "只读诊断/历史 (execution)", value: "execution" },
  { label: "资产发现拓扑 (discovery)", value: "discovery" },
  { label: "合规审计日志 (audit)", value: "audit" },
];

export const AICopilotPage: React.FC = () => {
  const { message } = App.useApp();
  const { isAdmin } = useAuth();
  const {
    agents,
    activeAgent,
    setActiveAgent,
    refreshAgents,
    activeSession,
    messages,
    loadingMessages,
    sending,
    selectSession,
    startNewSession,
    clearSession,
    sendMessage,
  } = useCopilot();

  const [sessions, setSessions] = useState<AIChatSession[]>([]);
  const [loadingSessions, setLoadingSessions] = useState(false);
  const [toolsModalOpen, setToolsModalOpen] = useState(false);
  const [toolCatalog, setToolCatalog] = useState<ReadOnlyToolCatalog | null>(null);

  const [studioOpen, setStudioOpen] = useState(false);
  const [kbs, setKbs] = useState<KnowledgeBase[]>([]);
  const [editingAgent, setEditingAgent] = useState<AIAgent | null>(null);
  const [agentFormOpen, setAgentFormOpen] = useState(false);
  const [savingAgent, setSavingAgent] = useState(false);
  const [agentForm] = Form.useForm();

  const loadSessions = useCallback(async () => {
    setLoadingSessions(true);
    try {
      const [list] = await Promise.all([copilotApi.listSessions(), refreshAgents()]);
      setSessions(list);
      if (list.length > 0 && (!activeSession || !list.some((s) => s.id === activeSession.id))) {
        await selectSession(list[0]);
      }
    } catch (err) {
      message.error(getErrorMessage(err, "加载 AI 会话列表失败"));
    } finally {
      setLoadingSessions(false);
    }
  }, [activeSession, selectSession, refreshAgents, message]);

  useEffect(() => {
    void loadSessions();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const handleOpenToolsModal = async () => {
    setToolsModalOpen(true);
    try {
      setToolCatalog(await copilotApi.readonlyTools(activeAgent?.id));
    } catch (err) {
      message.error(getErrorMessage(err, "加载只读工具清单失败"));
    }
  };

  const handleOpenStudio = async () => {
    setStudioOpen(true);
    try {
      const [kbList] = await Promise.all([knowledgeApi.listBases(), refreshAgents()]);
      setKbs(kbList);
    } catch {
      // ignore
    }
  };

  const handleSwitchAgent = async (agentId: string) => {
    const found = agents.find((a) => a.id === agentId) ?? null;
    setActiveAgent(found);
    if (found) {
      const created = await startNewSession(`${found.name}会话`, found.id);
      setSessions((prev) => [created, ...prev]);
    }
  };

  const handleCreateSession = async () => {
    const created = await startNewSession(
      activeAgent ? `${activeAgent.name}会话` : "新排障会话",
      activeAgent?.id ?? null,
    );
    setSessions((prev) => [created, ...prev]);
  };

  const handleDeleteSession = async (id: string) => {
    try {
      await copilotApi.deleteSession(id);
      const remaining = sessions.filter((s) => s.id !== id);
      setSessions(remaining);
      if (activeSession?.id === id) {
        if (remaining.length > 0) {
          await selectSession(remaining[0]);
        } else {
          clearSession();
        }
      }
    } catch (err) {
      message.error(getErrorMessage(err, "删除会话失败"));
    }
  };

  const handleSendAndRefresh = async (text: string) => {
    await sendMessage(text);
    const list = await copilotApi.listSessions();
    setSessions(list);
  };

  const handleSaveAgent = async () => {
    try {
      const vals = await agentForm.validateFields();
      setSavingAgent(true);
      const qPrompts = String(vals.quick_prompts_text || "")
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean);

      if (editingAgent) {
        await agentsApi.update(editingAgent.id, {
          name: vals.name,
          description: vals.description,
          role_badge: vals.role_badge,
          system_prompt: vals.system_prompt,
          bound_kb_ids: vals.bound_kb_ids || [],
          allowed_tool_categories: vals.allowed_tool_categories || [],
          allow_readonly_script_exec: Boolean(vals.allow_readonly_script_exec),
          quick_prompts: qPrompts,
          enabled: vals.enabled !== false,
        });
        message.success("智能体配置已更新");
      } else {
        await agentsApi.create({
          slug: String(vals.slug).trim(),
          name: String(vals.name).trim(),
          description: vals.description,
          role_badge: vals.role_badge || "自定义智能体",
          system_prompt: vals.system_prompt,
          bound_kb_ids: vals.bound_kb_ids || [],
          allowed_tool_categories: vals.allowed_tool_categories || [],
          allow_readonly_script_exec: Boolean(vals.allow_readonly_script_exec),
          quick_prompts: qPrompts,
          enabled: true,
        });
        message.success("自定义专项智能体已创建（物理只读边界已自动生效）");
      }
      setAgentFormOpen(false);
      await refreshAgents();
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "保存智能体失败"));
    } finally {
      setSavingAgent(false);
    }
  };

  const toolCols: ColumnsType<ReadOnlyToolCatalog["tools"][number]> = [
    {
      title: "Tool ID",
      dataIndex: "tool_id",
      width: 240,
      render: (id: string) => (
        <Tag color="cyan" className="mono-text" style={{ marginInlineEnd: 0 }}>
          {id}
        </Tag>
      ),
    },
    { title: "来源", dataIndex: "connector_name", width: 170 },
    {
      title: "权限",
      dataIndex: "permission_level",
      width: 90,
      render: () => <Tag color="blue">READ</Tag>,
    },
    { title: "说明", dataIndex: "description" },
  ];

  return (
    <div style={{ display: "flex", gap: 16, alignItems: "stretch", height: "calc(100vh - 116px)", minHeight: 580 }}>
      {/* Left agent switcher + session sidebar */}
      <Card
        className="ops-card"
        style={{ width: 295, flexShrink: 0, display: "flex", flexDirection: "column" }}
        styles={{ body: { padding: 12, display: "flex", flexDirection: "column", height: "100%", gap: 10 } }}
      >
        <div
          style={{
            padding: 10,
            borderRadius: 8,
            background: "#f8fafc",
            border: "1px solid #e2e8f0",
            display: "flex",
            flexDirection: "column",
            gap: 6,
          }}
        >
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span style={{ fontWeight: 700, fontSize: 12.5, color: "#0f172a" }}>专项智能体切换</span>
            {isAdmin && (
              <Button size="small" type="link" icon={<SettingOutlined />} onClick={() => void handleOpenStudio()}>
                Agent Studio
              </Button>
            )}
          </div>
          <Select
            size="small"
            value={activeAgent?.id}
            onChange={(v) => void handleSwitchAgent(v)}
            options={agents
              .filter((a) => a.enabled)
              .map((a) => ({
                label: `${a.name} (${a.role_badge})`,
                value: a.id,
              }))}
          />
          {activeAgent && (
            <Text type="secondary" style={{ fontSize: 11, lineHeight: 1.4 }}>
              {activeAgent.description}
            </Text>
          )}
        </div>

        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <Space size={6}>
            <RobotOutlined style={{ color: "#2563eb" }} />
            <span style={{ fontWeight: 700 }}>排障会话列表</span>
          </Space>
          <Button size="small" type="primary" icon={<PlusOutlined />} onClick={() => void handleCreateSession()}>
            新建
          </Button>
        </div>

        <div style={{ flex: 1, overflowY: "auto", display: "flex", flexDirection: "column", gap: 8 }}>
          {sessions.length === 0 && !loadingSessions ? (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无排障会话" />
          ) : (
            sessions.map((s) => {
              const active = activeSession?.id === s.id;
              return (
                <div
                  key={s.id}
                  onClick={() => void selectSession(s)}
                  style={{
                    padding: "9px 10px",
                    borderRadius: 8,
                    cursor: "pointer",
                    border: active ? "1px solid #2563eb" : "1px solid #e5e7eb",
                    background: active ? "#eff6ff" : "#ffffff",
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "flex-start",
                    gap: 6,
                  }}
                >
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <Text strong ellipsis={{ tooltip: s.title }} style={{ fontSize: 12.5, display: "block" }}>
                      {s.title}
                    </Text>
                    <Space size={4} wrap style={{ marginTop: 4 }}>
                      <Tag style={{ fontSize: 10.5, marginInlineEnd: 0 }}>{s.context_type}</Tag>
                      {s.agent_name && (
                        <Tag color="purple" style={{ fontSize: 10, marginInlineEnd: 0 }}>
                          {s.agent_name.slice(0, 8)}
                        </Tag>
                      )}
                      <Text type="secondary" style={{ fontSize: 11 }}>
                        {dayjs(s.updated_at).format("MM-DD HH:mm")}
                      </Text>
                    </Space>
                  </div>
                  <Popconfirm
                    title="确认删除该排障会话？"
                    okText="删除"
                    cancelText="取消"
                    onConfirm={(e) => {
                      e?.stopPropagation();
                      void handleDeleteSession(s.id);
                    }}
                  >
                    <Button
                      type="text"
                      size="small"
                      danger
                      icon={<DeleteOutlined />}
                      onClick={(e) => e.stopPropagation()}
                    />
                  </Popconfirm>
                </div>
              );
            })
          )}
        </div>

        <Button icon={<ToolOutlined />} onClick={() => void handleOpenToolsModal()} block>
          当前智能体只读工具白名单
        </Button>
      </Card>

      {/* Main chat area */}
      <Card
        className="ops-card"
        style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column" }}
        styles={{ body: { padding: 16, display: "flex", flexDirection: "column", height: "100%" } }}
      >
        <CopilotChatPanel
          session={activeSession}
          messages={messages}
          loading={loadingMessages}
          sending={sending}
          onSend={handleSendAndRefresh}
        />
      </Card>

      <Modal
        title={
          <Space>
            <SafetyCertificateOutlined style={{ color: "#16a34a" }} />
            <span>
              {activeAgent ? `「${activeAgent.name}」` : ""}物理只读工具白名单（WRITE 工具已物理隔离）
            </span>
          </Space>
        }
        open={toolsModalOpen}
        onCancel={() => setToolsModalOpen(false)}
        footer={null}
        width={860}
      >
        {toolCatalog && (
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            <Alert
              type="success"
              showIcon
              message={`当前智能体已授权 ${toolCatalog.tools.length} 个只读工具；已物理剔除 ${toolCatalog.excluded_write_tools_count} 个 WRITE 写操作工具（单轮最大调用步数：${toolCatalog.max_agent_steps}）。`}
            />
            <Table
              rowKey={(r) => `${r.connector_id}-${r.tool_id}`}
              columns={toolCols}
              dataSource={toolCatalog.tools}
              pagination={{ pageSize: 8, showSizeChanger: false }}
              size="small"
              scroll={{ x: 760 }}
            />
          </div>
        )}
      </Modal>

      <Drawer
        open={studioOpen}
        onClose={() => setStudioOpen(false)}
        width={700}
        title="Agent Studio · 多场景专项智能体治理"
        extra={
          <Button
            type="primary"
            size="small"
            icon={<PlusOutlined />}
            onClick={() => {
              setEditingAgent(null);
              agentForm.resetFields();
              agentForm.setFieldsValue({
                role_badge: "自定义专家",
                allowed_tool_categories: ["monitoring", "logging", "cmdb"],
                allow_readonly_script_exec: false,
                enabled: true,
              });
              setAgentFormOpen(true);
            }}
          >
            新建自定义智能体
          </Button>
        }
      >
        <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <Alert
            type="info"
            showIcon
            message="安全铁律：任何自定义智能体均强制运行于 ReadOnlyToolDispatcher 物理只读隔离层之上，严禁授权 WRITE 工具。"
          />
          {agents.map((ag) => (
            <Card
              key={ag.id}
              size="small"
              title={
                <Space>
                  <span>{ag.name}</span>
                  <Tag color="purple">{ag.role_badge}</Tag>
                  {ag.is_builtin && <Tag color="blue">官方预置</Tag>}
                  {!ag.enabled && <Tag>已停用</Tag>}
                </Space>
              }
              extra={
                <Space size={4}>
                  <Button
                    size="small"
                    type="link"
                    onClick={() => {
                      setEditingAgent(ag);
                      agentForm.setFieldsValue({
                        slug: ag.slug,
                        name: ag.name,
                        description: ag.description,
                        role_badge: ag.role_badge,
                        system_prompt: ag.system_prompt,
                        bound_kb_ids: ag.bound_kb_ids,
                        allowed_tool_categories: ag.allowed_tool_categories,
                        allow_readonly_script_exec: ag.allow_readonly_script_exec,
                        quick_prompts_text: (ag.quick_prompts || []).join("\n"),
                        enabled: ag.enabled,
                      });
                      setAgentFormOpen(true);
                    }}
                  >
                    配置
                  </Button>
                  {!ag.is_builtin && (
                    <Popconfirm
                      title={`删除智能体 ${ag.name}？`}
                      okText="删除"
                      cancelText="取消"
                      onConfirm={async () => {
                        await agentsApi.remove(ag.id);
                        await refreshAgents();
                      }}
                    >
                      <Button size="small" type="link" danger>
                        删除
                      </Button>
                    </Popconfirm>
                  )}
                </Space>
              }
            >
              <div style={{ fontSize: 12, color: "#475569", marginBottom: 6 }}>{ag.description}</div>
              <Space wrap size={4}>
                {ag.allowed_tool_categories.map((cat) => (
                  <Tag key={cat} color="cyan" style={{ fontSize: 11, marginInlineEnd: 0 }}>
                    {cat}
                  </Tag>
                ))}
                <Tag color={ag.allow_readonly_script_exec ? "green" : "default"} style={{ fontSize: 11 }}>
                  {ag.allow_readonly_script_exec ? "允许只读诊断脚本" : "禁用远程脚本"}
                </Tag>
              </Space>
            </Card>
          ))}
        </div>
      </Drawer>

      <Modal
        open={agentFormOpen}
        title={editingAgent ? `配置智能体：${editingAgent.name}` : "新建自定义专项智能体"}
        onCancel={() => setAgentFormOpen(false)}
        onOk={() => void handleSaveAgent()}
        confirmLoading={savingAgent}
        width={620}
      >
        <Form form={agentForm} layout="vertical">
          {!editingAgent && (
            <Form.Item
              name="slug"
              label="唯一标识 Slug（小写字母/数字/连字符）"
              rules={[{ required: true, pattern: /^[a-z0-9-]+$/ }]}
            >
              <Input placeholder="例如：k8s-network-expert" className="mono-text" />
            </Form.Item>
          )}
          <Form.Item name="name" label="智能体名称" rules={[{ required: true }]}>
            <Input placeholder="例如：Kubernetes 网络排障专家" />
          </Form.Item>
          <Form.Item name="role_badge" label="角色徽标">
            <Input placeholder="例如：K8S 专家" />
          </Form.Item>
          <Form.Item name="description" label="场景说明">
            <Input placeholder="一句话说明适用场景" />
          </Form.Item>
          <Form.Item name="system_prompt" label="系统提示词 (System Prompt)" rules={[{ required: true, min: 10 }]}>
            <Input.TextArea rows={3} />
          </Form.Item>
          <Form.Item name="bound_kb_ids" label="绑定检索知识库（留空默认检索全部已发布知识库）">
            <Select
              mode="multiple"
              allowClear
              options={kbs.map((k) => ({ label: k.name, value: k.id }))}
            />
          </Form.Item>
          <Form.Item name="allowed_tool_categories" label="允许调用的只读工具分类子集">
            <Select mode="multiple" options={TOOL_CATEGORIES} />
          </Form.Item>
          <Form.Item
            name="allow_readonly_script_exec"
            label="允许触发已定稿只读诊断脚本（仅对 admin/operator 生效）"
            valuePropName="checked"
          >
            <Switch />
          </Form.Item>
          <Form.Item name="quick_prompts_text" label="快捷提问模板（每行一条）">
            <Input.TextArea rows={3} placeholder="每行输入一条快捷排障提问" />
          </Form.Item>
          {editingAgent && (
            <Form.Item name="enabled" label="启用状态" valuePropName="checked">
              <Switch />
            </Form.Item>
          )}
        </Form>
      </Modal>
    </div>
  );
};
