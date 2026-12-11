import React, { useCallback, useEffect, useState } from "react";
import {
  BellOutlined,
  DeleteOutlined,
  EditOutlined,
  LockOutlined,
  PlusOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  SendOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  Checkbox,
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
import { notificationsApi } from "../../api/endpoints";
import { useAuth } from "../../contexts/AuthContext";
import type {
  NotificationChannel,
  NotificationChannelType,
  NotificationLog,
} from "../../types/api";

const { Text } = Typography;

const CHANNEL_LABEL: Record<NotificationChannelType, { label: string; color: string }> = {
  feishu: { label: "飞书机器人", color: "blue" },
  wecom: { label: "企业微信", color: "green" },
  dingtalk: { label: "钉钉机器人", color: "cyan" },
  generic_webhook: { label: "通用 Webhook", color: "default" },
};

const EVENT_OPTIONS = [
  { label: "CRITICAL / HIGH 紧急告警 (ALERT_CRITICAL)", value: "ALERT_CRITICAL" },
  { label: "DAG 审批 / 灰度门禁挂起 (DAG_WAITING_APPROVAL)", value: "DAG_WAITING_APPROVAL" },
  { label: "高危指令 / WebSSH 拦截 (COMMAND_BLOCKED)", value: "COMMAND_BLOCKED" },
  { label: "定时巡检日报生成 (INSPECTION_REPORT)", value: "INSPECTION_REPORT" },
];

export const ChatOpsTab: React.FC = () => {
  const { isAdmin, canOperate } = useAuth();
  const { message } = App.useApp();

  const [channels, setChannels] = useState<NotificationChannel[]>([]);
  const [logs, setLogs] = useState<NotificationLog[]>([]);
  const [loading, setLoading] = useState(false);
  const [testingId, setTestingId] = useState<string | null>(null);

  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<NotificationChannel | null>(null);
  const [saving, setSaving] = useState(false);
  const [form] = Form.useForm();

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [chList, logList] = await Promise.all([
        notificationsApi.listChannels(),
        notificationsApi.listLogs(),
      ]);
      setChannels(chList);
      setLogs(logList);
    } catch (err) {
      message.error(getErrorMessage(err, "加载 ChatOps 通知通道失败"));
    } finally {
      setLoading(false);
    }
  }, [message]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleSave = async () => {
    try {
      const vals = await form.validateFields();
      setSaving(true);
      if (editing) {
        await notificationsApi.updateChannel(editing.id, {
          name: vals.name,
          channel_type: vals.channel_type,
          connection_mode: vals.connection_mode,
          webhook_url: vals.webhook_url?.trim() || undefined,
          sign_secret: vals.sign_secret?.trim() || undefined,
          subscribed_events: vals.subscribed_events || [],
          enabled: vals.enabled !== false,
        });
        message.success("ChatOps 通道已更新");
      } else {
        await notificationsApi.createChannel({
          name: String(vals.name).trim(),
          channel_type: vals.channel_type,
          connection_mode: vals.connection_mode,
          webhook_url: String(vals.webhook_url).trim(),
          sign_secret: vals.sign_secret?.trim() || undefined,
          subscribed_events: vals.subscribed_events || [],
          enabled: vals.enabled !== false,
        });
        message.success("ChatOps 通道已加密保存");
      }
      setModalOpen(false);
      await loadAll();
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "保存通道失败"));
    } finally {
      setSaving(false);
    }
  };

  const handleTest = async (ch: NotificationChannel) => {
    setTestingId(ch.id);
    try {
      const logRes = await notificationsApi.testChannel(ch.id);
      if (logRes.status === "FAILED") {
        message.error(`测试卡片推送失败：${logRes.error_message || "请检查 Webhook 地址"}`);
      } else {
        message.success(`测试卡片已发送（状态：${logRes.status}）`);
      }
      await loadAll();
    } catch (err) {
      message.error(getErrorMessage(err, "测试卡片发送失败"));
    } finally {
      setTestingId(null);
    }
  };

  const channelCols: ColumnsType<NotificationChannel> = [
    {
      title: "通道名称",
      key: "name",
      width: 170,
      render: (_, r) => (
        <Space size={6}>
          <BellOutlined style={{ color: "#2563eb" }} />
          <span style={{ fontWeight: 600 }}>{r.name}</span>
        </Space>
      ),
    },
    {
      title: "平台 / 模式",
      key: "type",
      width: 170,
      render: (_, r) => {
        const meta = CHANNEL_LABEL[r.channel_type] ?? { label: r.channel_type, color: "default" };
        return (
          <Space size={4}>
            <Tag color={meta.color}>{meta.label}</Tag>
            <Tag color={r.connection_mode === "live" ? "green" : "gold"}>
              {r.connection_mode === "live" ? "Live" : "Demo Mock"}
            </Tag>
          </Space>
        );
      },
    },
    {
      title: "Webhook 地址（脱敏展示）",
      dataIndex: "webhook_url_masked",
      width: 240,
      render: (url: string, r) => (
        <Space size={4}>
          <LockOutlined style={{ color: "#16a34a" }} />
          <Text className="mono-text" ellipsis={{ tooltip: url }} style={{ maxWidth: 195, fontSize: 11.5 }}>
            {url}
          </Text>
          {r.has_sign_secret && <Tag color="purple">加签</Tag>}
        </Space>
      ),
    },
    {
      title: "订阅事件",
      dataIndex: "subscribed_events",
      width: 210,
      render: (evs: string[]) => (
        <Space wrap size={4}>
          {(evs || []).map((e) => (
            <Tag key={e} style={{ fontSize: 10.5, marginInlineEnd: 0 }}>
              {e}
            </Tag>
          ))}
        </Space>
      ),
    },
    {
      title: "状态",
      dataIndex: "enabled",
      width: 75,
      render: (en: boolean) => (en ? <Tag color="success">启用</Tag> : <Tag>停用</Tag>),
    },
    {
      title: "操作",
      key: "ops",
      width: 205,
      render: (_, r) => (
        <Space size={2}>
          <Button
            type="link"
            size="small"
            icon={<SendOutlined />}
            disabled={!canOperate}
            loading={testingId === r.id}
            onClick={() => void handleTest(r)}
          >
            测试卡片
          </Button>
          <Button
            type="link"
            size="small"
            icon={<EditOutlined />}
            disabled={!isAdmin}
            onClick={() => {
              setEditing(r);
              form.setFieldsValue({
                name: r.name,
                channel_type: r.channel_type,
                connection_mode: r.connection_mode,
                webhook_url: "",
                sign_secret: "",
                subscribed_events: r.subscribed_events,
                enabled: r.enabled,
              });
              setModalOpen(true);
            }}
          >
            编辑
          </Button>
          <Popconfirm
            title={`删除通道 ${r.name}？`}
            okText="删除"
            cancelText="取消"
            disabled={!isAdmin}
            onConfirm={async () => {
              try {
                await notificationsApi.deleteChannel(r.id);
                message.success("通知通道已删除");
                await loadAll();
              } catch (err) {
                message.error(getErrorMessage(err, "删除通知通道失败"));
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

  const logCols: ColumnsType<NotificationLog> = [
    {
      title: "时间",
      dataIndex: "created_at",
      width: 135,
      render: (dt: string) => <span className="mono-text">{dayjs(dt).format("MM-DD HH:mm:ss")}</span>,
    },
    { title: "通道", dataIndex: "channel_name", width: 155 },
    { title: "事件", dataIndex: "event_type", width: 165, render: (e: string) => <Tag color="blue">{e}</Tag> },
    { title: "卡片标题", dataIndex: "title", width: 240, ellipsis: true },
    {
      title: "状态",
      dataIndex: "status",
      width: 120,
      render: (st: string) => (
        <Tag color={st === "SUCCESS" ? "success" : st === "DEMO_SIMULATED" ? "processing" : "error"}>
          {st}
        </Tag>
      ),
    },
    {
      title: "耗时 / 摘要",
      key: "err",
      render: (_, r) => (
        <span style={{ fontSize: 12, color: r.error_message ? "#dc2626" : "#64748b" }}>
          {r.duration_ms}ms {r.error_message ? `· ${r.error_message}` : ""}
        </span>
      ),
    },
  ];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      <Alert
        type="info"
        showIcon
        icon={<SafetyCertificateOutlined />}
        message="飞书 / 企业微信 / 钉钉 ChatOps 卡片协同：Webhook URL 与加签密钥全程 AES-256-GCM 密文落库，接口仅回显脱敏掩码；Live 发送强制经过 SSRF 防护与禁用重定向。"
      />

      <div style={{ display: "flex", justifyContent: "flex-end" }}>
        <Space>
          <Button icon={<ReloadOutlined />} onClick={() => void loadAll()} loading={loading}>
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
                channel_type: "feishu",
                connection_mode: "live",
                subscribed_events: [
                  "ALERT_CRITICAL",
                  "DAG_WAITING_APPROVAL",
                  "COMMAND_BLOCKED",
                  "INSPECTION_REPORT",
                ],
                enabled: true,
              });
              setModalOpen(true);
            }}
          >
            新增 ChatOps 通道
          </Button>
        </Space>
      </div>

      <Table
        rowKey="id"
        columns={channelCols}
        dataSource={channels}
        loading={loading}
        pagination={false}
        size="small"
      />

      <Card size="small" title={`近期卡片推送记录（${logs.length}）`}>
        <Table
          rowKey="id"
          columns={logCols}
          dataSource={logs}
          loading={loading}
          pagination={{ pageSize: 8 }}
          size="small"
        />
      </Card>

      <Modal
        open={modalOpen}
        title={editing ? `编辑通道：${editing.name}` : "新增飞书 / 企微 / 钉钉 ChatOps 通道"}
        onCancel={() => setModalOpen(false)}
        onOk={() => void handleSave()}
        confirmLoading={saving}
        width={600}
      >
        <Form form={form} layout="vertical">
          <Form.Item name="name" label="通道名称" rules={[{ required: true }]}>
            <Input placeholder="例如：生产运维值班飞书群" />
          </Form.Item>
          <Space style={{ width: "100%" }} size={12}>
            <Form.Item name="channel_type" label="通道平台" style={{ flex: 1 }}>
              <Select
                options={[
                  { label: "飞书机器人 (Feishu)", value: "feishu" },
                  { label: "企业微信 (WeCom)", value: "wecom" },
                  { label: "钉钉机器人 (DingTalk)", value: "dingtalk" },
                  { label: "通用 Webhook", value: "generic_webhook" },
                ]}
              />
            </Form.Item>
            <Form.Item name="connection_mode" label="运行模式" style={{ flex: 1 }}>
              <Select
                options={[
                  { label: "Live 真实推送", value: "live" },
                  { label: "Demo Mock 离线仿真", value: "demo_mock" },
                ]}
              />
            </Form.Item>
          </Space>
          <Form.Item
            name="webhook_url"
            label={editing ? "Webhook URL（留空保持原加密地址不变）" : "Webhook URL（AES-256-GCM 加密存储）"}
            rules={editing ? [] : [{ required: true, message: "请输入 https:// 或 http:// Webhook 地址" }]}
          >
            <Input.Password placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..." />
          </Form.Item>
          <Form.Item name="sign_secret" label="加签密钥（可选，飞书/钉钉 HMAC-SHA256 校验）">
            <Input.Password placeholder="留空表示不启用签名或保持不变" />
          </Form.Item>
          <Form.Item name="subscribed_events" label="订阅自动推送事件">
            <Checkbox.Group options={EVENT_OPTIONS} style={{ display: "flex", flexDirection: "column", gap: 6 }} />
          </Form.Item>
          <Form.Item name="enabled" label="启用通道" valuePropName="checked">
            <Switch />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
};
