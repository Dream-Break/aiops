import React, { useEffect, useState } from "react";
import {
  ApartmentOutlined,
  AuditOutlined,
  BookOutlined,
  CloudDownloadOutlined,
  CloudServerOutlined,
  CloudSyncOutlined,
  CodeOutlined,
  DashboardOutlined,
  DeploymentUnitOutlined,
  FieldTimeOutlined,
  FileSearchOutlined,
  KeyOutlined,
  LinkOutlined,
  LogoutOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  MonitorOutlined,
  PlaySquareOutlined,
  RobotOutlined,
  RocketOutlined,
  SafetyCertificateOutlined,
  SwapOutlined,
  TeamOutlined,
  UserOutlined,
} from "@ant-design/icons";
import { App, Avatar, Button, Dropdown, Layout, Menu, Space, Tag, Tooltip } from "antd";
import type { MenuProps } from "antd";
import { Outlet, useLocation, useNavigate } from "react-router-dom";
import { apiClient, getErrorMessage } from "../api/client";
import { CopilotFloatingDrawer } from "../components/CopilotFloatingDrawer";
import { RoleBadge } from "../components/RoleBadge";
import { useAuth } from "../contexts/AuthContext";

const { Header, Sider, Content } = Layout;

const ROUTE_TITLES: Record<string, string> = {
  "/dashboard": "运维自动化总览",
  "/ai-copilot": "全局 AI 运维排障副驾驶 (OpsPilot)",
  "/knowledge": "企业运维知识库 RAG 与复盘闭环",
  "/assets": "主机资产管理",
  "/asset-bridge": "多源资产同步桥梁",
  "/credentials": "加密凭证库",
  "/users": "用户与 RBAC 权限",
  "/scripts": "AI 脚本治理工作台",
  "/workflows": "可视化 DAG 编排",
  "/executions": "作业执行与实时终端",
  "/file-transfer": "批量文件分发与安全拉取",
  "/schedules": "定时巡检任务与健康报告",
  "/integrations": "集成中心 · ITSM / MCP / AI 网关",
  "/audit": "全量安全审计中心",
  "/observability/monitoring": "统一监控与告警视图",
  "/observability/logs": "统一日志检索视图",
  "/observability/cicd": "统一 CI/CD 交付看板",
  "/topology": "应用与资产依赖拓扑图",
};

const DEMO_QUICK_ACCOUNTS: Array<{ username: string; password: string; label: string }> = [
  { username: "admin", password: "Admin!2026", label: "系统管理员 (admin)" },
  { username: "operator", password: "Operator!2026", label: "运维工程师 (operator)" },
  { username: "reviewer", password: "Reviewer!2026", label: "变更评审员 (reviewer)" },
  { username: "auditor", password: "Auditor!2026", label: "合规审计员 (auditor)" },
];

export const MainLayout: React.FC = () => {
  const [collapsed, setCollapsed] = useState(false);
  const [demoMode, setDemoMode] = useState(false);
  const { user, isAdmin, login, logout } = useAuth();
  const { message } = App.useApp();
  const location = useLocation();
  const navigate = useNavigate();

  useEffect(() => {
    apiClient
      .get<{ demo_mode?: boolean }>("/health")
      .then((res) => setDemoMode(Boolean(res.data?.demo_mode)))
      .catch(() => {});
  }, []);

  const menuItems: MenuProps["items"] = [
    {
      key: "/dashboard",
      icon: <DashboardOutlined />,
      label: "总览大屏",
    },
    {
      key: "/ai-copilot",
      icon: <RobotOutlined />,
      label: "AI 排障助手",
    },
    {
      key: "/knowledge",
      icon: <BookOutlined />,
      label: "运维知识库 RAG",
    },
    {
      type: "group",
      label: collapsed ? "" : "基础资产与治理",
      children: [
        {
          key: "/assets",
          icon: <CloudServerOutlined />,
          label: "主机资产",
        },
        {
          key: "/asset-bridge",
          icon: <CloudSyncOutlined />,
          label: "多源资产同步",
        },
        {
          key: "/credentials",
          icon: <KeyOutlined />,
          label: "加密凭证库",
        },
        {
          key: "/scripts",
          icon: <CodeOutlined />,
          label: "脚本工作台",
        },
      ],
    },
    {
      type: "group",
      label: collapsed ? "" : "可观测与交付聚合",
      children: [
        {
          key: "/observability/monitoring",
          icon: <MonitorOutlined />,
          label: "统一监控告警",
        },
        {
          key: "/observability/logs",
          icon: <FileSearchOutlined />,
          label: "统一日志检索",
        },
        {
          key: "/observability/cicd",
          icon: <RocketOutlined />,
          label: "CI/CD 交付看板",
        },
        {
          key: "/topology",
          icon: <DeploymentUnitOutlined />,
          label: "应用资产拓扑",
        },
      ],
    },
    {
      type: "group",
      label: collapsed ? "" : "执行编排与合规闭环",
      children: [
        {
          key: "/executions",
          icon: <PlaySquareOutlined />,
          label: "作业执行终端",
        },
        {
          key: "/workflows",
          icon: <ApartmentOutlined />,
          label: "DAG 编排画布",
        },
        {
          key: "/file-transfer",
          icon: <CloudDownloadOutlined />,
          label: "文件分发与拉取",
        },
        {
          key: "/schedules",
          icon: <FieldTimeOutlined />,
          label: "定时巡检与报告",
        },
        {
          key: "/integrations",
          icon: <LinkOutlined />,
          label: "集成中心 / MCP",
        },
        ...(user?.role !== "operator"
          ? [
              {
                key: "/audit",
                icon: <AuditOutlined />,
                label: "全量审计中心",
              },
            ]
          : []),
        ...(isAdmin
          ? [
              {
                key: "/users",
                icon: <TeamOutlined />,
                label: "用户与权限",
              },
            ]
          : []),
      ],
    },
  ];

  const userMenu: MenuProps["items"] = [
    ...(demoMode
      ? [
          {
            key: "demo_switch",
            icon: <SwapOutlined />,
            label: "快速切换演示角色",
            children: DEMO_QUICK_ACCOUNTS.map((acc) => ({
              key: `switch_${acc.username}`,
              label: acc.label,
              disabled: user?.username === acc.username,
              onClick: async () => {
                try {
                  await login(acc.username, acc.password);
                  message.success(`已切换演示角色：${acc.label}`);
                  if (acc.username === "operator" && location.pathname === "/audit") {
                    navigate("/dashboard", { replace: true });
                  } else if (acc.username !== "admin" && location.pathname === "/users") {
                    navigate("/dashboard", { replace: true });
                  }
                } catch (err) {
                  message.error(getErrorMessage(err, "切换演示角色失败"));
                }
              },
            })),
          },
          { type: "divider" as const },
        ]
      : []),
    {
      key: "logout",
      icon: <LogoutOutlined />,
      label: "退出登录",
      danger: true,
      onClick: async () => {
        await logout();
        navigate("/login", { replace: true });
      },
    },
  ];

  const currentTitle = ROUTE_TITLES[location.pathname] ?? "AI Ops Hub";

  return (
    <Layout style={{ minHeight: "100vh" }}>
      <Sider
        className="ops-sider"
        collapsible
        collapsed={collapsed}
        onCollapse={setCollapsed}
        trigger={null}
        width={236}
        style={{
          background: "#0B1220",
          borderRight: "1px solid rgba(148, 163, 184, 0.14)",
          position: "sticky",
          top: 0,
          height: "100vh",
          overflowY: "auto",
        }}
      >
        <div
          style={{
            height: 60,
            display: "flex",
            alignItems: "center",
            gap: 10,
            padding: collapsed ? "0 20px" : "0 18px",
            borderBottom: "1px solid rgba(148, 163, 184, 0.12)",
          }}
        >
          <div
            style={{
              width: 34,
              height: 34,
              borderRadius: 9,
              background: "linear-gradient(135deg, #2563eb 0%, #0ea5e9 100%)",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              color: "#fff",
              fontSize: 18,
              flexShrink: 0,
              boxShadow: "0 4px 12px rgba(37,99,235,0.35)",
            }}
          >
            <SafetyCertificateOutlined />
          </div>
          {!collapsed && (
            <div style={{ overflow: "hidden" }}>
              <div style={{ color: "#f8fafc", fontWeight: 700, fontSize: 15, lineHeight: 1.2 }}>
                AI Ops Hub
              </div>
              <div style={{ color: "#94a3b8", fontSize: 11, marginTop: 2 }}>
                受控运维自动化中枢
              </div>
            </div>
          )}
        </div>

        <Menu
          theme="dark"
          mode="inline"
          selectedKeys={[location.pathname]}
          items={menuItems}
          onClick={({ key }) => navigate(key)}
          style={{ marginTop: 10, borderInlineEnd: 0 }}
        />
      </Sider>

      <Layout style={{ background: "#F4F6F9" }}>
        <Header
          style={{
            background: "#ffffff",
            height: 60,
            padding: "0 24px",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            borderBottom: "1px solid #e5e7eb",
            position: "sticky",
            top: 0,
            zIndex: 10,
          }}
        >
          <Space size={14}>
            <Button
              type="text"
              icon={collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
              onClick={() => setCollapsed((c) => !c)}
            />
            <span style={{ fontSize: 16, fontWeight: 600, color: "#0f172a" }}>{currentTitle}</span>
            <Tag color="purple" style={{ marginInlineStart: 4 }}>
              V2.0 商业版
            </Tag>
          </Space>

          <Space size={16}>
            <Tooltip title="生产主机(PRD)强制环境隔离，凭证库全程 AES-256-GCM 加密">
              <Tag color="green" icon={<SafetyCertificateOutlined />}>
                安全护栏已启用
              </Tag>
            </Tooltip>

            {user && (
              <Dropdown menu={{ items: userMenu }} placement="bottomRight">
                <Space style={{ cursor: "pointer" }}>
                  <Avatar size={32} icon={<UserOutlined />} style={{ backgroundColor: "#2563eb" }} />
                  <div style={{ lineHeight: 1.2 }}>
                    <div style={{ fontSize: 13, fontWeight: 600, color: "#0f172a" }}>
                      {user.display_name}
                    </div>
                    <div style={{ marginTop: 2 }}>
                      <RoleBadge role={user.role} />
                    </div>
                  </div>
                </Space>
              </Dropdown>
            )}
          </Space>
        </Header>

        <Content style={{ padding: 24, maxWidth: 1560, width: "100%", margin: "0 auto" }}>
          <Outlet />
        </Content>
        <CopilotFloatingDrawer />
      </Layout>
    </Layout>
  );
};
