import React, { useCallback, useEffect, useState } from "react";
import {
  ApiOutlined,
  CheckCircleOutlined,
  CloudServerOutlined,
  KeyOutlined,
  ReloadOutlined,
  RobotOutlined,
  SafetyCertificateOutlined,
  WarningFilled,
} from "@ant-design/icons";
import {
  App,
  Button,
  Card,
  Col,
  Progress,
  Row,
  Space,
  Steps,
  Table,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs from "dayjs";
import { useNavigate } from "react-router-dom";
import { getErrorMessage } from "../../api/client";
import { dashboardApi, hostsApi } from "../../api/endpoints";
import { EnvBadge } from "../../components/EnvBadge";
import { OpsChart } from "../../components/OpsChart";
import { StatusBadge } from "../../components/StatusBadge";
import { useAuth } from "../../contexts/AuthContext";
import { useCopilot } from "../../contexts/CopilotContext";
import type { DashboardSummary, Host } from "../../types/api";

const { Text } = Typography;

export const DashboardPage: React.FC = () => {
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [batchProbing, setBatchProbing] = useState(false);
  const [probingId, setProbingId] = useState<string | null>(null);
  const { canOperate } = useAuth();
  const { openCopilot } = useCopilot();
  const navigate = useNavigate();
  const { message } = App.useApp();

  const fetchSummary = useCallback(async () => {
    setLoading(true);
    try {
      const data = await dashboardApi.summary();
      setSummary(data);
    } catch (err) {
      message.error(getErrorMessage(err, "加载总览数据失败"));
    } finally {
      setLoading(false);
    }
  }, [message]);

  useEffect(() => {
    void fetchSummary();
  }, [fetchSummary]);

  const handleBatchProbeAll = async () => {
    setBatchProbing(true);
    try {
      const res = await hostsApi.batchTestConnection([]);
      message.success(`全量探测完成：在线 ${res.online_count} 台，离线 ${res.offline_count} 台`);
      await fetchSummary();
    } catch (err) {
      message.error(getErrorMessage(err, "批量 SSH 探测失败"));
    } finally {
      setBatchProbing(false);
    }
  };

  const handleSingleProbe = async (host: Host) => {
    setProbingId(host.id);
    try {
      const res = await hostsApi.testConnection(host.id);
      if (res.ok) {
        message.success(`${host.hostname} 连通正常（${res.latency_ms}ms）`);
      } else {
        message.warning(`${host.hostname} 探测异常：${res.message}`);
      }
      await fetchSummary();
    } catch (err) {
      message.error(getErrorMessage(err, "SSH 探测请求失败"));
    } finally {
      setProbingId(null);
    }
  };

  const hostColumns: ColumnsType<Host> = [
    {
      title: "主机 / CI 主键",
      key: "name",
      render: (_, record) => (
        <div>
          <div style={{ fontWeight: 600, color: "#0f172a" }}>{record.hostname}</div>
          <Text type="secondary" className="mono-text" style={{ fontSize: 11.5 }}>
            {record.ci_id}
          </Text>
        </div>
      ),
    },
    {
      title: "环境",
      dataIndex: "env_tag",
      width: 90,
      render: (env) => <EnvBadge env={env} compact />,
    },
    {
      title: "连接地址",
      key: "addr",
      width: 150,
      render: (_, record) => (
        <span className="mono-text" style={{ fontSize: 12 }}>
          {record.ip}:{record.port}
        </span>
      ),
    },
    {
      title: "连通状态",
      key: "status",
      width: 120,
      render: (_, record) => (
        <Space size={4}>
          <StatusBadge status={record.status} />
          {record.last_check_latency_ms != null && record.status === "online" && (
            <Text type="secondary" style={{ fontSize: 11.5 }}>
              {record.last_check_latency_ms}ms
            </Text>
          )}
        </Space>
      ),
    },
    {
      title: "操作",
      key: "action",
      width: 84,
      render: (_, record) => (
        <Tooltip title={canOperate ? "执行真实 AsyncSSH 连通性探测" : "当前角色为只读权限"}>
          <Button
            size="small"
            icon={<ApiOutlined />}
            disabled={!canOperate}
            loading={probingId === record.id}
            onClick={() => void handleSingleProbe(record)}
          >
            探测
          </Button>
        </Tooltip>
      ),
    },
  ];

  const envBarColors: Record<string, string> = {
    PRD: "#cf1322",
    UAT: "#fa8c16",
    TEST: "#1677ff",
    DEV: "#52c41a",
  };

  const trendItems = summary?.execution_trend_7d ?? [];
  const trendChartOption = {
    tooltip: { trigger: "axis" as const },
    legend: { data: ["总执行次数", "成功次数", "成功率(%)"], bottom: 2 },
    grid: { left: 42, right: 44, top: 24, bottom: 52 },
    xAxis: {
      type: "category" as const,
      data: trendItems.map((d) => d.date.slice(5)),
      axisLabel: { color: "#64748b", fontSize: 11 },
    },
    yAxis: [
      { type: "value" as const, name: "次数", minInterval: 1, splitLine: { lineStyle: { color: "#f1f5f9" } } },
      { type: "value" as const, name: "%", min: 0, max: 100, splitLine: { show: false } },
    ],
    series: [
      {
        name: "总执行次数",
        type: "bar" as const,
        barWidth: 16,
        itemStyle: { color: "#3b82f6", borderRadius: [4, 4, 0, 0] },
        data: trendItems.map((d) => d.total),
      },
      {
        name: "成功次数",
        type: "bar" as const,
        barWidth: 16,
        itemStyle: { color: "#10b981", borderRadius: [4, 4, 0, 0] },
        data: trendItems.map((d) => d.success),
      },
      {
        name: "成功率(%)",
        type: "line" as const,
        yAxisIndex: 1,
        smooth: true,
        symbolSize: 6,
        lineStyle: { width: 2.5, color: "#7c3aed" },
        itemStyle: { color: "#7c3aed" },
        areaStyle: { color: "rgba(124, 58, 237, 0.10)" },
        data: trendItems.map((d) => d.success_rate),
      },
    ],
  };

  const envDonutOption = {
    tooltip: { trigger: "item" as const, formatter: "{b}: {c} 台 ({d}%)" },
    legend: { bottom: 0, textStyle: { fontSize: 11 } },
    series: [
      {
        name: "主机环境分布",
        type: "pie" as const,
        radius: ["48%", "72%"],
        center: ["50%", "44%"],
        label: { show: false },
        data: (summary?.env_distribution ?? []).map((item) => ({
          name: item.env_tag,
          value: item.total,
          itemStyle: { color: envBarColors[item.env_tag] ?? "#2563eb" },
        })),
      },
    ],
  };

  const guardStats = summary?.security_guard_stats ?? {};
  const guardChartOption = {
    tooltip: { trigger: "axis" as const },
    grid: { left: 100, right: 24, top: 14, bottom: 26 },
    xAxis: { type: "value" as const, minInterval: 1, splitLine: { lineStyle: { color: "#f1f5f9" } } },
    yAxis: {
      type: "category" as const,
      data: ["高危指令拦截", "ITSM门禁拦截", "PRD隔离拦截", "敏感拉取拦截", "终端高危预警", "活跃告警事件"],
      axisLabel: { color: "#334155", fontSize: 11 },
    },
    series: [
      {
        type: "bar" as const,
        barWidth: 14,
        itemStyle: { borderRadius: [0, 4, 4, 0] },
        data: [
          { value: guardStats.blocked_commands ?? 0, itemStyle: { color: "#dc2626" } },
          { value: guardStats.change_gate_blocked ?? 0, itemStyle: { color: "#ea580c" } },
          { value: guardStats.prd_isolation_blocked ?? 0, itemStyle: { color: "#d97706" } },
          { value: guardStats.sensitive_fetch_blocked ?? 0, itemStyle: { color: "#9333ea" } },
          { value: guardStats.terminal_high_risk ?? 0, itemStyle: { color: "#e11d48" } },
          { value: guardStats.firing_alerts ?? 0, itemStyle: { color: "#2563eb" } },
        ],
      },
    ],
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
      {/* Top KPI Row */}
      <Row gutter={[16, 16]}>
        <Col xs={24} sm={12} lg={6}>
          <Card className="ops-card" loading={loading} styles={{ body: { padding: 20 } }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start" }}>
              <div>
                <Text type="secondary">纳管主机资产</Text>
                <div style={{ fontSize: 30, fontWeight: 700, color: "#0f172a", marginTop: 6 }}>
                  {summary?.total_hosts ?? 0}
                </div>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  在线 {summary?.online_hosts ?? 0} · 离线 {summary?.offline_hosts ?? 0} · 未探测{" "}
                  {summary?.unknown_hosts ?? 0}
                </Text>
              </div>
              <div
                style={{
                  width: 42,
                  height: 42,
                  borderRadius: 10,
                  background: "#eff6ff",
                  color: "#2563eb",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  fontSize: 20,
                }}
              >
                <CloudServerOutlined />
              </div>
            </div>
          </Card>
        </Col>

        <Col xs={24} sm={12} lg={6}>
          <Card
            className="ops-card"
            loading={loading}
            style={{ borderColor: (summary?.prd_hosts ?? 0) > 0 ? "#fecaca" : undefined }}
            styles={{ body: { padding: 20 } }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start" }}>
              <div>
                <Text type="secondary">生产受控主机 (PRD)</Text>
                <div style={{ fontSize: 30, fontWeight: 700, color: "#cf1322", marginTop: 6 }}>
                  {summary?.prd_hosts ?? 0}
                </div>
                <Text style={{ fontSize: 12, color: "#cf1322" }}>
                  强环境隔离 · 后续执行须走变更门禁
                </Text>
              </div>
              <div
                style={{
                  width: 42,
                  height: 42,
                  borderRadius: 10,
                  background: "#fff1f0",
                  color: "#cf1322",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  fontSize: 20,
                }}
              >
                <WarningFilled />
              </div>
            </div>
          </Card>
        </Col>

        <Col xs={24} sm={12} lg={6}>
          <Card className="ops-card" loading={loading} styles={{ body: { padding: 20 } }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start" }}>
              <div>
                <Text type="secondary">资产在线健康率</Text>
                <div style={{ fontSize: 30, fontWeight: 700, color: "#15803d", marginTop: 6 }}>
                  {summary?.online_rate ?? 0}%
                </div>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  基于 AsyncSSH 实时探测结果
                </Text>
              </div>
              <div
                style={{
                  width: 42,
                  height: 42,
                  borderRadius: 10,
                  background: "#f0fdf4",
                  color: "#16a34a",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  fontSize: 20,
                }}
              >
                <CheckCircleOutlined />
              </div>
            </div>
          </Card>
        </Col>

        <Col xs={24} sm={12} lg={6}>
          <Card className="ops-card" loading={loading} styles={{ body: { padding: 20 } }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start" }}>
              <div>
                <Text type="secondary">加密凭证库 (Vault)</Text>
                <div style={{ fontSize: 30, fontWeight: 700, color: "#0f172a", marginTop: 6 }}>
                  {summary?.total_credentials ?? 0}
                </div>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  脚本 {summary?.platform_metrics_preview?.total_scripts ?? 0} · 编排{" "}
                  {summary?.platform_metrics_preview?.active_workflows ?? 0} · 连接器{" "}
                  {summary?.platform_metrics_preview?.mcp_connectors ?? 0} · AI 会话{" "}
                  {summary?.platform_metrics_preview?.ai_chat_sessions ?? 0} · 归因{" "}
                  {summary?.platform_metrics_preview?.ai_failure_analyses ?? 0}
                </Text>
              </div>
              <div
                style={{
                  width: 42,
                  height: 42,
                  borderRadius: 10,
                  background: "#f5f3ff",
                  color: "#7c3aed",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  fontSize: 20,
                }}
              >
                <KeyOutlined />
              </div>
            </div>
          </Card>
        </Col>
      </Row>

      {/* Commercial ECharts Analytics Row */}
      <Row gutter={[16, 16]}>
        <Col xs={24} lg={10}>
          <Card className="ops-card" title="近 7 天作业执行趋势（执行量 & 成功率）" styles={{ body: { padding: 14 } }}>
            <OpsChart option={trendChartOption} height={250} />
          </Card>
        </Col>
        <Col xs={24} md={12} lg={6}>
          <Card className="ops-card" title="主机环境资产分布" styles={{ body: { padding: 14 } }}>
            <OpsChart option={envDonutOption} height={250} />
          </Card>
        </Col>
        <Col xs={24} md={12} lg={8}>
          <Card className="ops-card" title="安全护栏拦截与活跃告警" styles={{ body: { padding: 14 } }}>
            <OpsChart option={guardChartOption} height={250} />
          </Card>
        </Col>
      </Row>

      {/* Environment Distribution + M1 Governance Roadmap */}
      <Row gutter={[16, 16]}>
        <Col xs={24} lg={10}>
          <Card
            className="ops-card"
            title="环境隔离分布"
            extra={
              <Button type="link" size="small" onClick={() => navigate("/assets")}>
                管理主机
              </Button>
            }
            styles={{ body: { padding: 20 } }}
          >
            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              {(summary?.env_distribution ?? []).map((item) => {
                const percent =
                  summary && summary.total_hosts > 0
                    ? Math.round((item.total / summary.total_hosts) * 100)
                    : 0;
                return (
                  <div key={item.env_tag}>
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        marginBottom: 4,
                      }}
                    >
                      <EnvBadge env={item.env_tag} />
                      <Text style={{ fontSize: 12 }} type="secondary">
                        共 <b>{item.total}</b> 台（在线 {item.online} / 离线 {item.offline} / 未探测{" "}
                        {item.unknown}）
                      </Text>
                    </div>
                    <Progress
                      percent={percent}
                      showInfo={false}
                      strokeColor={envBarColors[item.env_tag] ?? "#1677ff"}
                      trailColor="#f1f5f9"
                      size="small"
                    />
                  </div>
                );
              })}
            </div>
          </Card>
        </Col>

        <Col xs={24} lg={14}>
          <Card
            className="ops-card"
            title={
              <Space>
                <SafetyCertificateOutlined style={{ color: "#2563eb" }} />
                <span>AI Ops Hub V2.0 全栈能力演进矩阵</span>
              </Space>
            }
            extra={
              <Space size={8}>
                <Button size="small" type="primary" icon={<RobotOutlined />} onClick={openCopilot}>
                  唤起 AI 排障助手
                </Button>
                <Tag color="success">V2.0 商业版已就绪</Tag>
              </Space>
            }
            styles={{ body: { padding: 20 } }}
          >
            <Steps
              direction="vertical"
              size="small"
              current={summary?.milestone_stages?.length ?? 7}
              items={(summary?.milestone_stages ?? []).map((stage) => ({
                title: (
                  <Space size={8}>
                    <span style={{ fontWeight: 600 }}>
                      {stage.sprint} · {stage.title}
                    </span>
                    <Tag color={stage.status === "ready" ? "success" : "default"}>
                      {stage.status === "ready" ? "已就绪" : "规划中"}
                    </Tag>
                  </Space>
                ),
                status: stage.status === "ready" ? "finish" : "wait",
                description: (
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    {stage.description}
                  </Text>
                ),
              }))}
            />
          </Card>
        </Col>
      </Row>

      {/* Recent Managed Hosts Quick Probe Table + Live Audit Feed */}
      <Row gutter={[16, 16]}>
        <Col xs={24} lg={15}>
          <Card
            className="ops-card"
            title="纳管主机连通性快照"
            extra={
              <Space>
                <Button icon={<ReloadOutlined />} onClick={() => void fetchSummary()} loading={loading}>
                  刷新
                </Button>
                <Tooltip title={canOperate ? "并发探测全部纳管主机 SSH 连通性" : "当前角色为只读权限"}>
                  <Button
                    type="primary"
                    icon={<ApiOutlined />}
                    disabled={!canOperate}
                    loading={batchProbing}
                    onClick={() => void handleBatchProbeAll()}
                  >
                    全量 SSH 探测
                  </Button>
                </Tooltip>
              </Space>
            }
            styles={{ body: { padding: 0 } }}
          >
            <Table
              rowKey="id"
              columns={hostColumns}
              dataSource={summary?.recent_hosts ?? []}
              loading={loading}
              pagination={false}
              size="middle"
            />
          </Card>
        </Col>
        <Col xs={24} lg={9}>
          <Card
            className="ops-card"
            title="近期实时安全与作业动态流"
            extra={
              <Button type="link" size="small" onClick={() => navigate("/audit")}>
                审计中心
              </Button>
            }
            styles={{ body: { padding: 14 } }}
          >
            <div style={{ display: "flex", flexDirection: "column", gap: 8, maxHeight: 340, overflowY: "auto" }}>
              {(summary?.recent_activities ?? []).length === 0 ? (
                <Text type="secondary">暂无近期动态记录</Text>
              ) : (
                (summary?.recent_activities ?? []).map((act) => (
                  <div
                    key={act.id}
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      gap: 8,
                      padding: "7px 10px",
                      borderRadius: 8,
                      background: "#f8fafc",
                      border: "1px solid #e2e8f0",
                      fontSize: 12,
                    }}
                  >
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <Space size={4} wrap>
                        <Tag
                          color={
                            act.risk_level === "CRITICAL"
                              ? "error"
                              : act.risk_level === "HIGH"
                                ? "volcano"
                                : act.risk_level === "MEDIUM"
                                  ? "warning"
                                  : "blue"
                          }
                          style={{ marginInlineEnd: 0, fontSize: 10.5 }}
                        >
                          {act.risk_level}
                        </Tag>
                        {act.env_tag && <EnvBadge env={act.env_tag} compact />}
                        <Text strong className="mono-text" style={{ fontSize: 11.5 }}>
                          {act.action}
                        </Text>
                      </Space>
                      <div style={{ fontSize: 11, color: "#64748b", marginTop: 2 }}>
                        操作人：{act.actor_name} · 资源：{act.resource_type}
                      </div>
                    </div>
                    <span className="mono-text" style={{ fontSize: 11, color: "#64748b", flexShrink: 0 }}>
                      {dayjs(act.created_at).format("HH:mm:ss")}
                    </span>
                  </div>
                ))
              )}
            </div>
          </Card>
        </Col>
      </Row>
    </div>
  );
};
