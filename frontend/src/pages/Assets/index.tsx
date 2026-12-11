import React, { useCallback, useEffect, useState } from "react";
import {
  ApiOutlined,
  CodeOutlined,
  DeleteOutlined,
  EditOutlined,
  PlusOutlined,
  ReloadOutlined,
  SearchOutlined,
  WarningFilled,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  Drawer,
  Form,
  Input,
  InputNumber,
  Popconfirm,
  Segmented,
  Select,
  Space,
  Table,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs from "dayjs";
import { getErrorMessage } from "../../api/client";
import { credentialsApi, hostsApi } from "../../api/endpoints";
import { EnvBadge } from "../../components/EnvBadge";
import { StatusBadge } from "../../components/StatusBadge";
import { WebSSHTerminalDrawer } from "../../components/WebSSHTerminalDrawer";
import { useAuth } from "../../contexts/AuthContext";
import type { Credential, EnvTag, Host, HostStatus, OsFamily } from "../../types/api";

const { Text } = Typography;

export const AssetsPage: React.FC = () => {
  const [hosts, setHosts] = useState<Host[]>([]);
  const [total, setTotal] = useState(0);
  const [credentials, setCredentials] = useState<Credential[]>([]);
  const [loading, setLoading] = useState(false);

  const [envFilter, setEnvFilter] = useState<string>("ALL");
  const [statusFilter, setStatusFilter] = useState<HostStatus | undefined>(undefined);
  const [searchText, setSearchText] = useState("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);

  const [selectedRowKeys, setSelectedRowKeys] = useState<React.Key[]>([]);
  const [probingId, setProbingId] = useState<string | null>(null);
  const [batchProbing, setBatchProbing] = useState(false);

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [editingHost, setEditingHost] = useState<Host | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [sshHost, setSshHost] = useState<Host | null>(null);
  const [sshOpen, setSshOpen] = useState(false);
  const [form] = Form.useForm();
  const watchedEnv = Form.useWatch("env_tag", form);

  const { canOperate, isAdmin } = useAuth();
  const { message, notification } = App.useApp();

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [hostRes, credList] = await Promise.all([
        hostsApi.list({
          env_tag: envFilter === "ALL" ? undefined : (envFilter as EnvTag),
          status: statusFilter,
          q: searchText.trim() || undefined,
          page,
          page_size: pageSize,
        }),
        credentialsApi.list(),
      ]);
      setHosts(hostRes.items);
      setTotal(hostRes.total);
      setCredentials(credList);
    } catch (err) {
      message.error(getErrorMessage(err, "加载主机资产失败"));
    } finally {
      setLoading(false);
    }
  }, [envFilter, statusFilter, searchText, page, pageSize, message]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const openCreateDrawer = () => {
    setEditingHost(null);
    form.resetFields();
    form.setFieldsValue({
      port: 22,
      os_family: "linux",
      env_tag: "DEV",
      tags_text: "",
    });
    setDrawerOpen(true);
  };

  const openEditDrawer = (host: Host) => {
    setEditingHost(host);
    const tagsText = Object.entries(host.tags || {})
      .map(([k, v]) => `${k}=${v}`)
      .join(", ");
    form.setFieldsValue({
      ci_id: host.ci_id,
      hostname: host.hostname,
      ip: host.ip,
      port: host.port,
      os_family: host.os_family,
      os_distro: host.os_distro ?? "",
      env_tag: host.env_tag,
      credential_id: host.credential_id ?? undefined,
      tags_text: tagsText,
    });
    setDrawerOpen(true);
  };

  const parseTags = (raw?: string): Record<string, string> => {
    const result: Record<string, string> = {};
    if (!raw || !raw.trim()) return result;
    for (const pair of raw.split(",")) {
      const idx = pair.indexOf("=");
      if (idx > 0) {
        const k = pair.slice(0, idx).trim();
        const v = pair.slice(idx + 1).trim();
        if (k) result[k] = v;
      }
    }
    return result;
  };

  const handleSave = async () => {
    try {
      const values = await form.validateFields();
      setSubmitting(true);
      const tags = parseTags(values.tags_text);
      if (editingHost) {
        await hostsApi.update(editingHost.id, {
          hostname: values.hostname,
          ip: values.ip,
          port: values.port,
          os_family: values.os_family,
          os_distro: values.os_distro || undefined,
          env_tag: values.env_tag,
          credential_id: values.credential_id || null,
          clear_credential: !values.credential_id,
          tags,
        });
        message.success(`主机 ${values.hostname} 已更新`);
      } else {
        await hostsApi.create({
          ci_id: values.ci_id,
          hostname: values.hostname,
          ip: values.ip,
          port: values.port,
          os_family: values.os_family,
          os_distro: values.os_distro || undefined,
          env_tag: values.env_tag,
          credential_id: values.credential_id || null,
          tags,
        });
        message.success(`主机 ${values.hostname} 创建成功`);
      }
      setDrawerOpen(false);
      await loadData();
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "保存主机资产失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleDelete = async (host: Host) => {
    try {
      await hostsApi.remove(host.id);
      message.success(`已删除主机 ${host.hostname}`);
      setSelectedRowKeys((keys) => keys.filter((k) => k !== host.id));
      await loadData();
    } catch (err) {
      message.error(getErrorMessage(err, "删除主机失败"));
    }
  };

  const handleProbeSingle = async (host: Host) => {
    setProbingId(host.id);
    try {
      const res = await hostsApi.testConnection(host.id);
      if (res.ok) {
        notification.success({
          message: `SSH 连通性探测通过：${res.hostname}`,
          description: (
            <div style={{ fontSize: 12 }}>
              <div>延迟：{res.latency_ms} ms</div>
              {res.remote_hostname && <div>远端主机名：{res.remote_hostname}</div>}
              {res.detected_os_distro && <div>系统发行版：{res.detected_os_distro}</div>}
            </div>
          ),
        });
      } else {
        notification.error({
          message: `SSH 探测失败：${res.hostname}`,
          description: res.message,
        });
      }
      await loadData();
    } catch (err) {
      message.error(getErrorMessage(err, "探测调用失败"));
    } finally {
      setProbingId(null);
    }
  };

  const handleBatchProbe = async () => {
    setBatchProbing(true);
    try {
      const ids = selectedRowKeys.map(String);
      const res = await hostsApi.batchTestConnection(ids);
      notification.info({
        message: `批量 SSH 探测完成（共 ${res.total} 台）`,
        description: `在线 ${res.online_count} 台，离线 ${res.offline_count} 台。状态与系统信息已自动刷新。`,
      });
      await loadData();
    } catch (err) {
      message.error(getErrorMessage(err, "批量探测失败"));
    } finally {
      setBatchProbing(false);
    }
  };

  const columns: ColumnsType<Host> = [
    {
      title: "CI 主键 / 主机名",
      key: "host",
      width: 210,
      render: (_, record) => (
        <div>
          <div style={{ fontWeight: 600, color: "#0f172a" }}>{record.hostname}</div>
          <Text type="secondary" className="mono-text" style={{ fontSize: 12 }}>
            {record.ci_id}
          </Text>
        </div>
      ),
    },
    {
      title: "环境标签",
      dataIndex: "env_tag",
      width: 120,
      render: (env: EnvTag) => <EnvBadge env={env} />,
    },
    {
      title: "管理地址",
      key: "addr",
      width: 180,
      render: (_, record) => (
        <span className="mono-text">
          {record.ip}:{record.port}
        </span>
      ),
    },
    {
      title: "操作系统",
      key: "os",
      width: 170,
      render: (_, record) => (
        <div>
          <Tag color={record.os_family === "linux" ? "blue" : "geekblue"}>
            {record.os_family.toUpperCase()}
          </Tag>
          <div style={{ fontSize: 12, color: "#475569", marginTop: 2 }}>
            {record.os_distro || "-"}
          </div>
        </div>
      ),
    },
    {
      title: "绑定凭证",
      key: "cred",
      width: 180,
      render: (_, record) =>
        record.credential ? (
          <div>
            <Tag color="purple" style={{ marginInlineEnd: 0 }}>
              {record.credential.name}
            </Tag>
            <div style={{ fontSize: 11, color: "#64748b", marginTop: 2 }}>
              {record.credential.username} ({record.credential.auth_type === "ssh_key" ? "私钥" : "密码"})
            </div>
          </div>
        ) : (
          <Text type="secondary">未绑定</Text>
        ),
    },
    {
      title: "连通状态",
      key: "status",
      width: 190,
      render: (_, record) => (
        <div>
          <Space size={6}>
            <StatusBadge status={record.status} />
            {record.last_check_latency_ms != null && record.status === "online" && (
              <Tag color="success" style={{ fontSize: 11 }}>
                {record.last_check_latency_ms}ms
              </Tag>
            )}
          </Space>
          {record.last_checked_at && (
            <div style={{ fontSize: 11, color: "#64748b", marginTop: 2 }}>
              {dayjs(record.last_checked_at).format("MM-DD HH:mm:ss")}
            </div>
          )}
          {record.status === "offline" && record.last_check_message && (
            <Tooltip title={record.last_check_message}>
              <div
                style={{
                  fontSize: 11,
                  color: "#dc2626",
                  maxWidth: 175,
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  whiteSpace: "nowrap",
                }}
              >
                {record.last_check_message}
              </div>
            </Tooltip>
          )}
        </div>
      ),
    },
    {
      title: "CMDB 标签",
      dataIndex: "tags",
      width: 180,
      render: (tags: Record<string, string>) => {
        const entries = Object.entries(tags || {});
        if (entries.length === 0) return <Text type="secondary">-</Text>;
        return (
          <Space size={[4, 4]} wrap>
            {entries.slice(0, 3).map(([k, v]) => (
              <Tag key={k} style={{ fontSize: 11, marginInlineEnd: 0 }}>
                {k}:{v}
              </Tag>
            ))}
          </Space>
        );
      },
    },
    {
      title: "操作",
      key: "actions",
      fixed: "right",
      width: 280,
      render: (_, record) => {
        const canModifyRow = isAdmin || (canOperate && record.env_tag !== "PRD");
        const canSsh = canOperate && record.os_family === "linux" && Boolean(record.credential_id);
        return (
          <Space size={0}>
            <Tooltip title={canOperate ? "实时 SSH 连通性探测" : "当前角色为只读权限"}>
              <Button
                type="link"
                size="small"
                style={{ paddingInline: 5 }}
                icon={<ApiOutlined />}
                disabled={!canOperate}
                loading={probingId === record.id}
                onClick={() => void handleProbeSingle(record)}
              >
                探测
              </Button>
            </Tooltip>
            <Tooltip title={canSsh ? "打开在线 WebSSH 终端" : "仅支持已绑定凭证的 Linux 主机（admin/operator）"}>
              <Button
                type="link"
                size="small"
                style={{ paddingInline: 5 }}
                icon={<CodeOutlined />}
                disabled={!canSsh}
                onClick={() => {
                  setSshHost(record);
                  setSshOpen(true);
                }}
              >
                终端
              </Button>
            </Tooltip>
            <Tooltip
              title={
                !canOperate
                  ? "当前角色为只读权限"
                  : !canModifyRow
                    ? "编辑 PRD 生产主机仅限管理员操作"
                    : undefined
              }
            >
              <span>
                <Button
                  type="link"
                  size="small"
                  style={{ paddingInline: 5 }}
                  icon={<EditOutlined />}
                  disabled={!canModifyRow}
                  onClick={() => openEditDrawer(record)}
                >
                  编辑
                </Button>
              </span>
            </Tooltip>
            <Tooltip
              title={
                !canOperate
                  ? "当前角色为只读权限"
                  : !canModifyRow
                    ? "删除 PRD 生产主机仅限管理员操作"
                    : undefined
              }
            >
              <span>
                <Popconfirm
                  title={`确认删除主机 ${record.hostname}？`}
                  description={record.env_tag === "PRD" ? "警告：该主机为 PRD 生产资产！" : undefined}
                  okText="确认删除"
                  cancelText="取消"
                  okButtonProps={{ danger: true }}
                  disabled={!canModifyRow}
                  onConfirm={() => void handleDelete(record)}
                >
                  <Button
                    type="link"
                    size="small"
                    style={{ paddingInline: 5 }}
                    danger
                    icon={<DeleteOutlined />}
                    disabled={!canModifyRow}
                  >
                    删除
                  </Button>
                </Popconfirm>
              </span>
            </Tooltip>
          </Space>
        );
      },
    },
  ];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {!canOperate && (
        <Alert
          type="info"
          showIcon
          message="当前账号为只读角色（评审员 / 审计员），可查看全部主机资产与连通状态，写操作与探测已受 RBAC 保护。"
        />
      )}

      <Card className="ops-card" styles={{ body: { padding: 16 } }}>
        <div
          style={{
            display: "flex",
            flexWrap: "wrap",
            gap: 10,
            justifyContent: "space-between",
            alignItems: "center",
            marginBottom: 14,
          }}
        >
          <Space wrap size={8}>
            <Segmented
              value={envFilter}
              onChange={(val) => {
                setEnvFilter(String(val));
                setPage(1);
              }}
              options={[
                { label: "全部", value: "ALL" },
                { label: "PRD", value: "PRD" },
                { label: "UAT", value: "UAT" },
                { label: "TEST", value: "TEST" },
                { label: "DEV", value: "DEV" },
              ]}
            />
            <Select
              allowClear
              placeholder="连通状态"
              style={{ width: 108 }}
              value={statusFilter}
              onChange={(val) => {
                setStatusFilter(val);
                setPage(1);
              }}
              options={[
                { label: "在线", value: "online" },
                { label: "离线", value: "offline" },
                { label: "未探测", value: "unknown" },
              ]}
            />
            <Input
              allowClear
              prefix={<SearchOutlined />}
              placeholder="搜索 CI ID / 主机名 / IP"
              style={{ width: 200 }}
              value={searchText}
              onChange={(e) => {
                setSearchText(e.target.value);
                setPage(1);
              }}
            />
          </Space>

          <Space wrap size={8}>
            <Button icon={<ReloadOutlined />} onClick={() => void loadData()} loading={loading}>
              刷新
            </Button>
            <Button
              icon={<ApiOutlined />}
              disabled={!canOperate}
              loading={batchProbing}
              onClick={() => void handleBatchProbe()}
            >
              {selectedRowKeys.length > 0
                ? `批量探测 (${selectedRowKeys.length})`
                : "批量探测"}
            </Button>
            <Button
              type="primary"
              icon={<PlusOutlined />}
              disabled={!canOperate}
              onClick={openCreateDrawer}
            >
              新增主机
            </Button>
          </Space>
        </div>

        <Table
          rowKey="id"
          columns={columns}
          dataSource={hosts}
          loading={loading}
          scroll={{ x: 1240 }}
          rowSelection={{
            selectedRowKeys,
            onChange: setSelectedRowKeys,
          }}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            showTotal: (t) => `共 ${t} 台主机资产`,
            onChange: (p, ps) => {
              setPage(p);
              setPageSize(ps);
            },
          }}
        />
      </Card>

      <Drawer
        title={editingHost ? `编辑主机资产：${editingHost.hostname}` : "新增主机资产"}
        open={drawerOpen}
        width={520}
        onClose={() => setDrawerOpen(false)}
        extra={
          <Space>
            <Button onClick={() => setDrawerOpen(false)}>取消</Button>
            <Button type="primary" loading={submitting} onClick={() => void handleSave()}>
              保存
            </Button>
          </Space>
        }
      >
        {watchedEnv === "PRD" && (
          <Alert
            type="error"
            showIcon
            icon={<WarningFilled />}
            style={{ marginBottom: 16 }}
            message="生产环境 (PRD) 强隔离提醒"
            description="标记为 PRD 的主机将受平台最严格的环境隔离门禁约束：草稿与未实测脚本在引擎层物理禁止下发。"
          />
        )}

        <Form form={form} layout="vertical">
          <Form.Item
            name="ci_id"
            label="CMDB 唯一主键 (CI ID)"
            rules={[
              { required: true, message: "请输入唯一 CI ID（如 ci-web-01）" },
              { pattern: /^[a-zA-Z0-9._:-]+$/, message: "仅支持字母、数字及 . _ : -" },
            ]}
          >
            <Input disabled={Boolean(editingHost)} placeholder="如 ci-dev-01" />
          </Form.Item>

          <Form.Item
            name="hostname"
            label="主机名"
            rules={[{ required: true, message: "请输入主机名" }]}
          >
            <Input placeholder="如 target-dev-01" />
          </Form.Item>

          <Space style={{ width: "100%" }} size={12}>
            <Form.Item
              name="ip"
              label="管理 IP / 内部域名"
              style={{ flex: 1 }}
              rules={[{ required: true, message: "请输入 IP 或主机域名" }]}
            >
              <Input placeholder="如 10.0.1.12 或 target-dev-01" />
            </Form.Item>

            <Form.Item
              name="port"
              label="端口"
              style={{ width: 120 }}
              rules={[{ required: true, message: "请输入端口" }]}
            >
              <InputNumber min={1} max={65535} style={{ width: "100%" }} />
            </Form.Item>
          </Space>

          <Space style={{ width: "100%" }} size={12}>
            <Form.Item name="os_family" label="操作系统家族" style={{ flex: 1 }}>
              <Select<OsFamily>
                onChange={(val) => {
                  const curPort = form.getFieldValue("port");
                  if (val === "windows" && curPort === 22) form.setFieldValue("port", 5985);
                  if (val === "linux" && curPort === 5985) form.setFieldValue("port", 22);
                }}
                options={[
                  { label: "Linux (SSH)", value: "linux" },
                  { label: "Windows (WinRM)", value: "windows" },
                ]}
              />
            </Form.Item>

            <Form.Item
              name="env_tag"
              label="环境标签（门禁依据）"
              style={{ flex: 1 }}
              extra={editingHost && !isAdmin ? "变更环境标签仅限管理员操作" : undefined}
            >
              <Select<EnvTag>
                disabled={Boolean(editingHost && !isAdmin)}
                options={[
                  { label: "DEV 开发环境", value: "DEV" },
                  { label: "TEST 测试环境", value: "TEST" },
                  { label: "UAT 预发环境", value: "UAT" },
                  { label: "PRD 生产环境（高危受控）", value: "PRD" },
                ]}
              />
            </Form.Item>
          </Space>

          <Form.Item name="os_distro" label="OS 发行版（SSH 探测成功时自动回填）">
            <Input placeholder="如 Ubuntu 24.04 LTS / Kylin V10" />
          </Form.Item>

          <Form.Item name="credential_id" label="绑定加密凭证">
            <Select
              allowClear
              placeholder="选择已录入的加密凭证"
              options={credentials.map((c) => ({
                label: `${c.name} (${c.username} · ${c.auth_type === "ssh_key" ? "SSH 私钥" : "密码"})`,
                value: c.id,
              }))}
            />
          </Form.Item>

          <Form.Item
            name="tags_text"
            label="CMDB 标签（逗号分隔，格式 key=value）"
            extra="示例：app=payment-gateway, tier=core, owner=ops"
          >
            <Input placeholder="app=order-service, zone=cn-east" />
          </Form.Item>
        </Form>
      </Drawer>

      <WebSSHTerminalDrawer
        host={sshHost}
        open={sshOpen}
        onClose={() => {
          setSshOpen(false);
          setSshHost(null);
        }}
      />
    </div>
  );
};
