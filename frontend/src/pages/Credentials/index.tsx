import React, { useCallback, useEffect, useState } from "react";
import {
  DeleteOutlined,
  EditOutlined,
  KeyOutlined,
  LockOutlined,
  PlusOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  Form,
  Input,
  Modal,
  Popconfirm,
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
import { credentialsApi } from "../../api/endpoints";
import { useAuth } from "../../contexts/AuthContext";
import type { AuthType, Credential } from "../../types/api";

const { Text } = Typography;

export const CredentialsPage: React.FC = () => {
  const [credentials, setCredentials] = useState<Credential[]>([]);
  const [loading, setLoading] = useState(false);
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<Credential | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [form] = Form.useForm();
  const watchedAuthType = Form.useWatch("auth_type", form);

  const { canOperate, isAdmin } = useAuth();
  const { message } = App.useApp();

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      setCredentials(await credentialsApi.list());
    } catch (err) {
      message.error(getErrorMessage(err, "加载凭证库失败"));
    } finally {
      setLoading(false);
    }
  }, [message]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const openCreate = () => {
    setEditing(null);
    form.resetFields();
    form.setFieldsValue({ auth_type: "password" });
    setModalOpen(true);
  };

  const openEdit = (cred: Credential) => {
    setEditing(cred);
    form.setFieldsValue({
      name: cred.name,
      description: cred.description ?? "",
      auth_type: cred.auth_type,
      username: cred.username,
      secret: "",
    });
    setModalOpen(true);
  };

  const handleSave = async () => {
    try {
      const values = await form.validateFields();
      setSubmitting(true);
      if (editing) {
        await credentialsApi.update(editing.id, {
          name: values.name,
          description: values.description || undefined,
          auth_type: values.auth_type,
          username: values.username,
          secret: values.secret?.trim() ? values.secret : undefined,
        });
        message.success(
          values.secret?.trim() ? "凭证元数据及密钥已加密轮换更新" : "凭证元数据已更新",
        );
      } else {
        await credentialsApi.create({
          name: values.name,
          description: values.description || undefined,
          auth_type: values.auth_type,
          username: values.username,
          secret: values.secret,
        });
        message.success("凭证已通过 AES-256-GCM 加密入库");
      }
      setModalOpen(false);
      await loadData();
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "保存凭证失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleDelete = async (cred: Credential) => {
    try {
      await credentialsApi.remove(cred.id);
      message.success(`凭证 ${cred.name} 已删除`);
      await loadData();
    } catch (err) {
      message.error(getErrorMessage(err, "删除凭证失败"));
    }
  };

  const columns: ColumnsType<Credential> = [
    {
      title: "凭证名称",
      key: "name",
      width: 220,
      render: (_, record) => (
        <div>
          <Space size={6}>
            <KeyOutlined style={{ color: "#7c3aed" }} />
            <span style={{ fontWeight: 600, color: "#0f172a" }}>{record.name}</span>
          </Space>
          {record.description && (
            <div style={{ fontSize: 12, color: "#64748b", marginTop: 2 }}>{record.description}</div>
          )}
        </div>
      ),
    },
    {
      title: "认证方式",
      dataIndex: "auth_type",
      width: 110,
      render: (type: AuthType) =>
        type === "ssh_key" ? <Tag color="geekblue">SSH 私钥</Tag> : <Tag color="blue">密码认证</Tag>,
    },
    {
      title: "登录用户名",
      dataIndex: "username",
      width: 120,
      render: (val) => <span className="mono-text">{val}</span>,
    },
    {
      title: "密文保护状态",
      key: "secret_mask",
      width: 185,
      render: () => (
        <Space size={6}>
          <LockOutlined style={{ color: "#16a34a" }} />
          <span className="mono-text" style={{ color: "#64748b", letterSpacing: 1 }}>
            ••••••••
          </span>
          <Tag color="success" style={{ fontSize: 11, marginInlineEnd: 0 }}>
            AES-256-GCM
          </Tag>
        </Space>
      ),
    },
    {
      title: "凭证提供方",
      dataIndex: "provider_type",
      width: 115,
      render: (val) => <Tag>{val}</Tag>,
    },
    {
      title: "关联主机",
      dataIndex: "host_count",
      width: 100,
      render: (count: number) => (
        <Tag color={count > 0 ? "processing" : "default"}>{count} 台主机</Tag>
      ),
    },
    {
      title: "更新时间",
      dataIndex: "updated_at",
      width: 165,
      render: (val) => dayjs(val).format("YYYY-MM-DD HH:mm:ss"),
    },
    {
      title: "操作",
      key: "actions",
      fixed: "right",
      width: 190,
      render: (_, record) => (
        <Space size={4}>
          <Button
            type="link"
            size="small"
            icon={<EditOutlined />}
            disabled={!canOperate}
            onClick={() => openEdit(record)}
          >
            编辑/覆写
          </Button>
          <Tooltip
            title={
              !isAdmin
                ? "仅管理员允许删除凭证"
                : record.host_count > 0
                  ? `正被 ${record.host_count} 台主机引用，请先解绑`
                  : "删除凭证"
            }
          >
            <span>
              <Popconfirm
                title={`确认永久删除凭证 ${record.name}？`}
                okText="确认删除"
                cancelText="取消"
                okButtonProps={{ danger: true }}
                disabled={!isAdmin || record.host_count > 0}
                onConfirm={() => void handleDelete(record)}
              >
                <Button
                  type="link"
                  size="small"
                  danger
                  icon={<DeleteOutlined />}
                  disabled={!isAdmin || record.host_count > 0}
                >
                  删除
                </Button>
              </Popconfirm>
            </span>
          </Tooltip>
        </Space>
      ),
    },
  ];

  const authTypeChanged = Boolean(editing && watchedAuthType && watchedAuthType !== editing.auth_type);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {!canOperate && (
        <Alert
          type="info"
          showIcon
          message="当前账号为只读角色（评审员 / 审计员），仅可查看加密凭证元数据与关联状态，新增、覆写与删除均受 RBAC 拦截保护。"
        />
      )}

      <Alert
        type="success"
        showIcon
        icon={<SafetyCertificateOutlined />}
        message="加密凭证库安全红线：AES-256-GCM 密文落库 · 永不返回明文"
        description="所有密码与 SSH 私钥均在后端使用独立随机 Nonce 进行 AES-256-GCM 加密后持久化。API 响应与审计日志永不回传明文，编辑时仅支持留空保留或输入新密钥覆写。"
      />

      <Card
        className="ops-card"
        title="凭证资产清单"
        extra={
          <Space>
            <Button icon={<ReloadOutlined />} onClick={() => void loadData()} loading={loading}>
              刷新
            </Button>
            <Button
              type="primary"
              icon={<PlusOutlined />}
              disabled={!canOperate}
              onClick={openCreate}
            >
              新增凭证
            </Button>
          </Space>
        }
      >
        <Table
          rowKey="id"
          columns={columns}
          dataSource={credentials}
          loading={loading}
          scroll={{ x: 1080 }}
          pagination={{ pageSize: 10, showTotal: (t) => `共 ${t} 条加密凭证` }}
        />
      </Card>

      <Modal
        title={editing ? `编辑 / 覆写凭证：${editing.name}` : "新增 AES-256-GCM 加密凭证"}
        open={modalOpen}
        onCancel={() => setModalOpen(false)}
        onOk={() => void handleSave()}
        confirmLoading={submitting}
        okText="加密保存"
        cancelText="取消"
        width={540}
      >
        {editing && (
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 16 }}
            message="安全提示：不支持查看原密码/私钥"
            description="下方密钥输入框留空将保留现有密文不变；若填写新内容则会重新生成随机 Nonce 覆写加密。"
          />
        )}

        <Form form={form} layout="vertical">
          <Form.Item
            name="name"
            label="凭证名称"
            rules={[{ required: true, message: "请输入唯一凭证名称" }]}
          >
            <Input placeholder="如 prod-linux-ops-ssh" />
          </Form.Item>

          <Form.Item name="description" label="用途说明">
            <Input placeholder="如 核心交易集群 Linux 通用运维账号" />
          </Form.Item>

          <Space style={{ width: "100%" }} size={12}>
            <Form.Item name="auth_type" label="认证方式" style={{ flex: 1 }}>
              <Select<AuthType>
                options={[
                  { label: "密码认证 (Password)", value: "password" },
                  { label: "SSH 私钥 (Private Key)", value: "ssh_key" },
                ]}
              />
            </Form.Item>

            <Form.Item
              name="username"
              label="目标主机登录用户名"
              style={{ flex: 1 }}
              rules={[{ required: true, message: "请输入目标主机登录用户名" }]}
            >
              <Input placeholder="如 opsadmin" />
            </Form.Item>
          </Space>

          <Form.Item
            name="secret"
            label={
              watchedAuthType === "ssh_key"
                ? editing && !authTypeChanged
                  ? "新 SSH 私钥（留空则保持不变）"
                  : "SSH 私钥 PEM 内容（必填）"
                : editing && !authTypeChanged
                  ? "新密码（留空则保持不变）"
                  : "登录密码（必填）"
            }
            rules={
              editing && !authTypeChanged
                ? []
                : [
                    {
                      required: true,
                      message: authTypeChanged
                        ? "切换认证方式时必须提供新的密钥内容"
                        : "请输入密码或私钥内容",
                    },
                  ]
            }
          >
            {watchedAuthType === "ssh_key" ? (
              <Input.TextArea
                rows={5}
                className="mono-text"
                placeholder="-----BEGIN OPENSSH PRIVATE KEY-----&#10;..."
              />
            ) : (
              <Input.Password placeholder={editing ? "留空则保留现有密码" : "请输入目标主机密码"} />
            )}
          </Form.Item>
          <Text type="secondary" style={{ fontSize: 12 }}>
            凭证提供方架构已预留 CredentialProvider 抽象，V2 可平滑切换至 JumpServer / 堡垒机动态取密。
          </Text>
        </Form>
      </Modal>
    </div>
  );
};
