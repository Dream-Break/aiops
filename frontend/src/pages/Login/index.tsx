import React, { useState } from "react";
import { LockOutlined, SafetyCertificateOutlined, UserOutlined } from "@ant-design/icons";
import { Alert, App, Button, Card, Divider, Form, Input, Space, Tag, Typography } from "antd";
import { useNavigate } from "react-router-dom";
import { getErrorMessage } from "../../api/client";
import { useAuth } from "../../contexts/AuthContext";

const { Title, Text } = Typography;

const DEMO_ROLES = [
  { username: "admin", label: "管理员", color: "purple", desc: "全量权限 + 用户管理" },
  { username: "operator", label: "运维工程师", color: "blue", desc: "主机/凭证维护与 SSH 探测" },
  { username: "reviewer", label: "变更评审员", color: "gold", desc: "只读视角（越权写操作拦截）" },
  { username: "auditor", label: "合规审计员", color: "cyan", desc: "只读视角（越权写操作拦截）" },
];

export const LoginPage: React.FC = () => {
  const [form] = Form.useForm();
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const { login } = useAuth();
  const navigate = useNavigate();
  const { message } = App.useApp();

  const onFinish = async (values: { username: string; password: string }) => {
    setSubmitting(true);
    setErrorMsg(null);
    try {
      const user = await login(values.username.trim(), values.password);
      message.success(`欢迎回来，${user.display_name}`);
      navigate("/dashboard", { replace: true });
    } catch (err) {
      setErrorMsg(getErrorMessage(err, "登录失败，请检查用户名和密码"));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      style={{
        minHeight: "100vh",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        background:
          "radial-gradient(circle at 20% 20%, #1e3a8a 0%, #0b1220 48%, #020617 100%)",
        padding: 24,
      }}
    >
      <div
        style={{
          width: "100%",
          maxWidth: 960,
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))",
          gap: 28,
          alignItems: "stretch",
        }}
      >
        {/* Left brand panel */}
        <div
          style={{
            background: "rgba(15, 23, 42, 0.72)",
            border: "1px solid rgba(148, 163, 184, 0.18)",
            borderRadius: 16,
            padding: 36,
            color: "#f8fafc",
            display: "flex",
            flexDirection: "column",
            justifyContent: "space-between",
          }}
        >
          <div>
            <Space size={12} style={{ marginBottom: 24 }}>
              <div
                style={{
                  width: 44,
                  height: 44,
                  borderRadius: 12,
                  background: "linear-gradient(135deg, #2563eb 0%, #0ea5e9 100%)",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  fontSize: 22,
                  color: "#fff",
                }}
              >
                <SafetyCertificateOutlined />
              </div>
              <div>
                <div style={{ fontSize: 20, fontWeight: 700, letterSpacing: 0.3 }}>AI Ops Hub</div>
                <div style={{ fontSize: 12, color: "#94a3b8" }}>Governed AI Ops & Automation Hub</div>
              </div>
            </Space>

            <Title level={3} style={{ color: "#f8fafc", marginTop: 8, marginBottom: 14 }}>
              企业级受控运维自动化中枢
            </Title>
            <Text style={{ color: "#cbd5e1", lineHeight: 1.8, display: "block" }}>
              利旧现有监控、日志、CI/CD 与 ITSM 投资，以“加密凭证隔离 + 环境标签强管控 + 非生产实测 + 变更窗口门禁”打通安全自动化最后一公里。
            </Text>

            <div style={{ marginTop: 28, display: "grid", gap: 12 }}>
              {[
                "AES-256-GCM 凭证密文落库，零明文回显",
                "PRD / UAT / TEST / DEV 环境强视觉与引擎隔离",
                "细粒度 RBAC 后端强制鉴权，关键操作全量留痕",
              ].map((item) => (
                <div
                  key={item}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 10,
                    fontSize: 13,
                    color: "#e2e8f0",
                  }}
                >
                  <span
                    style={{
                      width: 7,
                      height: 7,
                      borderRadius: "50%",
                      background: "#38bdf8",
                      flexShrink: 0,
                    }}
                  />
                  <span>{item}</span>
                </div>
              ))}
            </div>
          </div>

          <div style={{ marginTop: 32, paddingTop: 16, borderTop: "1px solid rgba(148,163,184,0.16)" }}>
            <Text style={{ color: "#94a3b8", fontSize: 12 }}>
              V2.0 商业版 · 受控 AI 运维自动化与集成中枢
            </Text>
          </div>
        </div>

        {/* Right login card */}
        <Card
          style={{
            borderRadius: 16,
            boxShadow: "0 20px 50px rgba(0, 0, 0, 0.35)",
            border: "1px solid #e2e8f0",
          }}
          styles={{ body: { padding: 36 } }}
        >
          <Title level={4} style={{ marginTop: 0, marginBottom: 6 }}>
            账号登录
          </Title>
          <Text type="secondary" style={{ display: "block", marginBottom: 22 }}>
            请使用分配的 RBAC 运维账号登录受控操作门户
          </Text>

          {errorMsg && (
            <Alert type="error" showIcon message={errorMsg} style={{ marginBottom: 18 }} />
          )}

          <Form form={form} layout="vertical" onFinish={onFinish} size="large">
            <Form.Item
              name="username"
              label="用户名"
              rules={[{ required: true, message: "请输入用户名" }]}
            >
              <Input prefix={<UserOutlined />} placeholder="请输入用户名（如 admin）" autoComplete="username" />
            </Form.Item>

            <Form.Item
              name="password"
              label="密码"
              rules={[{ required: true, message: "请输入密码" }]}
            >
              <Input.Password
                prefix={<LockOutlined />}
                placeholder="请输入密码"
                autoComplete="current-password"
              />
            </Form.Item>

            <Button
              type="primary"
              htmlType="submit"
              block
              loading={submitting}
              style={{ height: 44, fontWeight: 600, marginTop: 4 }}
            >
              安全登录
            </Button>
          </Form>

          <Divider style={{ margin: "22px 0 14px" }}>
            <Text type="secondary" style={{ fontSize: 12 }}>
              演练环境 RBAC 角色说明（点击快速填入用户名）
            </Text>
          </Divider>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
            {DEMO_ROLES.map((r) => (
              <div
                key={r.username}
                onClick={() => form.setFieldValue("username", r.username)}
                style={{
                  border: "1px solid #e5e7eb",
                  borderRadius: 8,
                  padding: "8px 10px",
                  cursor: "pointer",
                  background: "#f8fafc",
                }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span className="mono-text" style={{ fontWeight: 600, fontSize: 12 }}>
                    {r.username}
                  </span>
                  <Tag color={r.color} style={{ marginInlineEnd: 0, fontSize: 11 }}>
                    {r.label}
                  </Tag>
                </div>
                <div style={{ fontSize: 11, color: "#64748b", marginTop: 4 }}>{r.desc}</div>
              </div>
            ))}
          </div>
        </Card>
      </div>
    </div>
  );
};
