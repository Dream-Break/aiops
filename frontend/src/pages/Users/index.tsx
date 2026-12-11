import React, { useCallback, useEffect, useState } from "react";
import { EditOutlined, PlusOutlined, ReloadOutlined } from "@ant-design/icons";
import { App, Button, Card, Form, Input, Modal, Select, Space, Switch, Table, Tag } from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs from "dayjs";
import { getErrorMessage } from "../../api/client";
import { usersApi } from "../../api/endpoints";
import { RoleBadge } from "../../components/RoleBadge";
import { useAuth } from "../../contexts/AuthContext";
import type { User, UserRole } from "../../types/api";

export const UsersPage: React.FC = () => {
  const [users, setUsers] = useState<User[]>([]);
  const [loading, setLoading] = useState(false);
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<User | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [form] = Form.useForm();
  const { user: currentUser } = useAuth();
  const { message } = App.useApp();

  const loadUsers = useCallback(async () => {
    setLoading(true);
    try {
      setUsers(await usersApi.list());
    } catch (err) {
      message.error(getErrorMessage(err, "加载用户列表失败"));
    } finally {
      setLoading(false);
    }
  }, [message]);

  useEffect(() => {
    void loadUsers();
  }, [loadUsers]);

  const openCreate = () => {
    setEditing(null);
    form.resetFields();
    form.setFieldsValue({ role: "operator", is_active: true });
    setModalOpen(true);
  };

  const openEdit = (u: User) => {
    setEditing(u);
    form.setFieldsValue({
      username: u.username,
      display_name: u.display_name,
      role: u.role,
      is_active: u.is_active,
      password: "",
    });
    setModalOpen(true);
  };

  const handleSave = async () => {
    try {
      const values = await form.validateFields();
      setSubmitting(true);
      if (editing) {
        await usersApi.update(editing.id, {
          display_name: values.display_name,
          role: values.role,
          is_active: values.is_active,
          password: values.password?.trim() ? values.password : undefined,
        });
        message.success(`用户 ${editing.username} 已更新`);
      } else {
        await usersApi.create({
          username: values.username,
          password: values.password,
          display_name: values.display_name,
          role: values.role,
          is_active: values.is_active,
        });
        message.success(`用户 ${values.username} 创建成功`);
      }
      setModalOpen(false);
      await loadUsers();
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "保存用户失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const columns: ColumnsType<User> = [
    {
      title: "用户名",
      dataIndex: "username",
      render: (val) => <span className="mono-text font-semibold">{val}</span>,
    },
    {
      title: "姓名 / 显示名",
      dataIndex: "display_name",
    },
    {
      title: "RBAC 角色",
      dataIndex: "role",
      render: (role: UserRole) => <RoleBadge role={role} />,
    },
    {
      title: "账号状态",
      dataIndex: "is_active",
      render: (active: boolean) =>
        active ? <Tag color="success">启用中</Tag> : <Tag color="error">已禁用</Tag>,
    },
    {
      title: "创建时间",
      dataIndex: "created_at",
      render: (val) => dayjs(val).format("YYYY-MM-DD HH:mm:ss"),
    },
    {
      title: "操作",
      key: "action",
      width: 110,
      render: (_, record) => (
        <Button type="link" size="small" icon={<EditOutlined />} onClick={() => openEdit(record)}>
          编辑
        </Button>
      ),
    },
  ];

  return (
    <Card
      className="ops-card"
      title="平台用户与 RBAC 角色管理"
      extra={
        <Space>
          <Button icon={<ReloadOutlined />} onClick={() => void loadUsers()} loading={loading}>
            刷新
          </Button>
          <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
            新增用户
          </Button>
        </Space>
      }
    >
      <Table rowKey="id" columns={columns} dataSource={users} loading={loading} pagination={false} />

      <Modal
        title={editing ? `编辑用户：${editing.username}` : "新增 RBAC 用户"}
        open={modalOpen}
        onCancel={() => setModalOpen(false)}
        onOk={() => void handleSave()}
        confirmLoading={submitting}
        okText="保存"
        cancelText="取消"
      >
        <Form form={form} layout="vertical">
          <Form.Item
            name="username"
            label="用户名"
            rules={[
              { required: true, message: "请输入用户名" },
              { pattern: /^[a-zA-Z0-9._-]+$/, message: "仅支持字母、数字及 . _ -" },
            ]}
          >
            <Input disabled={Boolean(editing)} placeholder="如 zhangsan" />
          </Form.Item>

          <Form.Item
            name="display_name"
            label="显示名称"
            rules={[{ required: true, message: "请输入显示名称" }]}
          >
            <Input placeholder="如 张三（资深运维）" />
          </Form.Item>

          <Form.Item name="role" label="RBAC 角色" rules={[{ required: true }]}>
            <Select<UserRole>
              disabled={editing?.id === currentUser?.id}
              options={[
                { label: "管理员 (admin) - 全量权限与用户管理", value: "admin" },
                { label: "运维工程师 (operator) - 主机/凭证操作与探测", value: "operator" },
                { label: "变更评审员 (reviewer) - 只读查看（Sprint 2 脚本评审）", value: "reviewer" },
                { label: "合规审计员 (auditor) - 只读查看（Sprint 4 审计查阅）", value: "auditor" },
              ]}
            />
          </Form.Item>

          <Form.Item
            name="password"
            label={editing ? "重置密码（留空不修改）" : "初始密码（至少 8 位）"}
            rules={
              editing
                ? [{ min: 8, message: "密码长度至少 8 位" }]
                : [
                    { required: true, message: "请输入初始密码" },
                    { min: 8, message: "密码长度至少 8 位" },
                  ]
            }
          >
            <Input.Password placeholder={editing ? "留空保持原密码" : "请输入至少 8 位密码"} />
          </Form.Item>

          <Form.Item name="is_active" label="启用账号" valuePropName="checked">
            <Switch disabled={editing?.id === currentUser?.id} />
          </Form.Item>
        </Form>
      </Modal>
    </Card>
  );
};
