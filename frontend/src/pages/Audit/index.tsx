import React, { useCallback, useEffect, useState } from "react";
import {
  AuditOutlined,
  CodeOutlined,
  EyeOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  SearchOutlined,
  StopOutlined,
  WarningFilled,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Badge,
  Button,
  Card,
  Col,
  Descriptions,
  Drawer,
  Input,
  Result,
  Row,
  Select,
  Space,
  Table,
  Tabs,
  Tag,
  Typography,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs from "dayjs";
import { getErrorMessage } from "../../api/client";
import { auditApi, terminalApi } from "../../api/endpoints";
import { EnvBadge } from "../../components/EnvBadge";
import { useAuth } from "../../contexts/AuthContext";
import type { AuditLogItem, AuditStats, EnvTag, TerminalSession } from "../../types/api";

const { Text } = Typography;

const RISK_TAG_COLOR: Record<string, string> = {
  LOW: "default",
  MEDIUM: "warning",
  HIGH: "volcano",
  CRITICAL: "error",
};

export const AuditPage: React.FC = () => {
  const { user } = useAuth();
  const canViewAudit = user?.role === "admin" || user?.role === "auditor" || user?.role === "reviewer";
  const { message } = App.useApp();

  const [stats, setStats] = useState<AuditStats | null>(null);
  const [logs, setLogs] = useState<AuditLogItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);

  const [riskFilter, setRiskFilter] = useState<string | undefined>(undefined);
  const [envFilter, setEnvFilter] = useState<EnvTag | undefined>(undefined);
  const [q, setQ] = useState("");
  const [debouncedQ, setDebouncedQ] = useState("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [selectedLog, setSelectedLog] = useState<AuditLogItem | null>(null);

  // WebSSH Session Audit & Replay state
  const [termSessions, setTermSessions] = useState<TerminalSession[]>([]);
  const [termLoading, setTermLoading] = useState(false);
  const [replaySession, setReplaySession] = useState<TerminalSession | null>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQ(q.trim());
    }, 300);
    return () => window.clearTimeout(timer);
  }, [q]);

  const loadData = useCallback(async () => {
    if (!canViewAudit) return;
    setLoading(true);
    try {
      const [s, l] = await Promise.all([
        auditApi.stats(),
        auditApi.list({
          risk_level: riskFilter,
          env_tag: envFilter,
          q: debouncedQ || undefined,
          page,
          page_size: pageSize,
        }),
      ]);
      setStats(s);
      setLogs(l.items);
      setTotal(l.total);
    } catch (err) {
      message.error(getErrorMessage(err, "加载审计日志失败"));
    } finally {
      setLoading(false);
    }
  }, [canViewAudit, riskFilter, envFilter, debouncedQ, page, pageSize, message]);

  const loadTerminalSessions = useCallback(async () => {
    if (!canViewAudit) return;
    setTermLoading(true);
    try {
      setTermSessions(await terminalApi.listSessions());
    } catch (err) {
      message.error(getErrorMessage(err, "加载 WebSSH 会话审计记录失败"));
    } finally {
      setTermLoading(false);
    }
  }, [canViewAudit, message]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  useEffect(() => {
    void loadTerminalSessions();
  }, [loadTerminalSessions]);

  if (!canViewAudit) {
    return (
      <Card className="ops-card">
        <Result
          status="403"
          title="无权查阅全量安全审计中心"
          subTitle="根据职责分离合规要求，全量审计日志仅对 admin / auditor / reviewer 角色开放查阅。"
        />
      </Card>
    );
  }

  const columns: ColumnsType<AuditLogItem> = [
    {
      title: "时间 (UTC+8)",
      dataIndex: "created_at",
      width: 165,
      render: (val) => dayjs(val).format("YYYY-MM-DD HH:mm:ss"),
    },
    {
      title: "操作人",
      dataIndex: "actor_name",
      width: 120,
      render: (val) => <span className="mono-text font-semibold">{val}</span>,
    },
    {
      title: "审计动作",
      dataIndex: "action",
      width: 210,
      render: (act: string) => (
        <Tag
          color={
            act.includes("BLOCKED") || act.includes("FAILED")
              ? "error"
              : act.includes("PUBLISHED") || act.includes("APPROVED") || act.includes("PASSED")
                ? "success"
                : "blue"
          }
          className="mono-text"
          style={{ fontSize: 11.5 }}
        >
          {act}
        </Tag>
      ),
    },
    {
      title: "风险级别",
      dataIndex: "risk_level",
      width: 95,
      render: (lvl: string) => (
        <Tag color={RISK_TAG_COLOR[lvl] ?? "default"} style={{ fontWeight: 600 }}>
          {lvl}
        </Tag>
      ),
    },
    {
      title: "环境",
      dataIndex: "env_tag",
      width: 105,
      render: (env?: EnvTag | null) => (env ? <EnvBadge env={env} compact /> : <Text type="secondary">-</Text>),
    },
    {
      title: "资源类型 / ID",
      key: "res",
      width: 220,
      render: (_, r) => (
        <div>
          <Tag style={{ fontSize: 11 }}>{r.resource_type}</Tag>
          <span className="mono-text" style={{ fontSize: 11.5, color: "#475569" }}>
            {r.resource_id ? r.resource_id.slice(0, 18) : "-"}
          </span>
        </div>
      ),
    },
    {
      title: "来源 IP",
      dataIndex: "client_ip",
      width: 150,
      render: (val) => (
        <span className="mono-text" style={{ whiteSpace: "nowrap" }}>
          {val || "-"}
        </span>
      ),
    },
    {
      title: "详情",
      key: "detail",
      fixed: "right",
      width: 85,
      render: (_, r) => (
        <Button type="link" size="small" icon={<EyeOutlined />} onClick={() => setSelectedLog(r)}>
          查看
        </Button>
      ),
    },
  ];

  const termColumns: ColumnsType<TerminalSession> = [
    {
      title: "接入时间",
      dataIndex: "started_at",
      width: 160,
      render: (val: string) => dayjs(val).format("YYYY-MM-DD HH:mm:ss"),
    },
    {
      title: "运维操作人",
      dataIndex: "username",
      width: 120,
      render: (val: string) => <span className="mono-text font-semibold">{val}</span>,
    },
    {
      title: "目标主机 / 环境",
      key: "host",
      width: 220,
      render: (_, r) => (
        <Space size={6}>
          <EnvBadge env={r.host_env_tag} compact />
          <span className="mono-text">{r.host_hostname}</span>
        </Space>
      ),
    },
    {
      title: "状态",
      dataIndex: "status",
      width: 100,
      render: (st: string) =>
        st === "ACTIVE" ? <Badge status="processing" text="在线" /> : <Badge status="default" text="已关闭" />,
    },
    {
      title: "命令数",
      dataIndex: "command_count",
      width: 85,
      render: (cnt: number) => <Tag color="blue">{cnt}</Tag>,
    },
    {
      title: "高危拦截",
      dataIndex: "high_risk_hits",
      width: 95,
      render: (hits: number) =>
        hits > 0 ? <Tag color="error">{hits} 次拦截</Tag> : <Tag color="success">0</Tag>,
    },
    {
      title: "来源 IP",
      dataIndex: "client_ip",
      width: 140,
      render: (val?: string | null) => <span className="mono-text">{val || "-"}</span>,
    },
    {
      title: "命令回放",
      key: "replay",
      fixed: "right",
      width: 105,
      render: (_, r) => (
        <Button type="link" size="small" icon={<CodeOutlined />} onClick={() => setReplaySession(r)}>
          回放 ({r.command_history?.length ?? 0})
        </Button>
      ),
    },
  ];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <Alert
        type="success"
        showIcon
        icon={<SafetyCertificateOutlined />}
        message="全链路不可篡改操作审计（仅追加写入 · 严禁物理删除 · 敏感凭据自动脱敏 · WebSSH 逐命令回放）"
      />

      <Row gutter={[16, 16]}>
        <Col xs={12} lg={6}>
          <Card className="ops-card" styles={{ body: { padding: 16 } }}>
            <Text type="secondary">累计审计事件</Text>
            <div style={{ fontSize: 28, fontWeight: 700, marginTop: 4 }}>{stats?.total_logs ?? 0}</div>
          </Card>
        </Col>
        <Col xs={12} lg={6}>
          <Card className="ops-card" styles={{ body: { padding: 16 } }}>
            <Space size={6}>
              <WarningFilled style={{ color: "#ea580c" }} />
              <Text type="secondary">高危 / 阻断事件</Text>
            </Space>
            <div style={{ fontSize: 28, fontWeight: 700, color: "#ea580c", marginTop: 4 }}>
              {stats?.high_risk_count ?? 0}
            </div>
          </Card>
        </Col>
        <Col xs={12} lg={6}>
          <Card className="ops-card" styles={{ body: { padding: 16 } }}>
            <Space size={6}>
              <StopOutlined style={{ color: "#cf1322" }} />
              <Text type="secondary">高危命令硬拦截</Text>
            </Space>
            <div style={{ fontSize: 28, fontWeight: 700, color: "#cf1322", marginTop: 4 }}>
              {stats?.command_blocked_count ?? 0}
            </div>
          </Card>
        </Col>
        <Col xs={12} lg={6}>
          <Card className="ops-card" styles={{ body: { padding: 16 } }}>
            <Space size={6}>
              <AuditOutlined style={{ color: "#2563eb" }} />
              <Text type="secondary">ITSM 门禁与 Webhook</Text>
            </Space>
            <div style={{ fontSize: 28, fontWeight: 700, color: "#2563eb", marginTop: 4 }}>
              {stats?.itsm_gate_count ?? 0}
            </div>
          </Card>
        </Col>
      </Row>

      <Card className="ops-card" styles={{ body: { padding: "8px 16px 16px" } }}>
        <Tabs
          items={[
            {
              key: "audit_logs",
              label: (
                <Space size={6}>
                  <AuditOutlined />
                  <span>全量合规审计流水</span>
                </Space>
              ),
              children: (
                <>
                  <div
                    style={{
                      display: "flex",
                      flexWrap: "wrap",
                      gap: 10,
                      justifyContent: "space-between",
                      marginBottom: 14,
                    }}
                  >
                    <Space wrap size={8}>
                      <Select
                        allowClear
                        placeholder="风险级别"
                        style={{ width: 120 }}
                        value={riskFilter}
                        onChange={(v) => {
                          setRiskFilter(v);
                          setPage(1);
                        }}
                        options={[
                          { label: "CRITICAL", value: "CRITICAL" },
                          { label: "HIGH", value: "HIGH" },
                          { label: "MEDIUM", value: "MEDIUM" },
                          { label: "LOW", value: "LOW" },
                        ]}
                      />
                      <Select
                        allowClear
                        placeholder="环境标签"
                        style={{ width: 110 }}
                        value={envFilter}
                        onChange={(v) => {
                          setEnvFilter(v);
                          setPage(1);
                        }}
                        options={[
                          { label: "PRD", value: "PRD" },
                          { label: "UAT", value: "UAT" },
                          { label: "TEST", value: "TEST" },
                          { label: "DEV", value: "DEV" },
                        ]}
                      />
                      <Input
                        allowClear
                        prefix={<SearchOutlined />}
                        placeholder="搜索动作 / 操作人 / 资源ID"
                        style={{ width: 240 }}
                        value={q}
                        onChange={(e) => {
                          setQ(e.target.value);
                          setPage(1);
                        }}
                      />
                    </Space>

                    <Button icon={<ReloadOutlined />} onClick={() => void loadData()} loading={loading}>
                      刷新
                    </Button>
                  </div>

                  <Table
                    rowKey="id"
                    columns={columns}
                    dataSource={logs}
                    loading={loading}
                    scroll={{ x: 1120 }}
                    pagination={{
                      current: page,
                      pageSize,
                      total,
                      showSizeChanger: true,
                      showTotal: (t) => `共 ${t} 条不可变审计记录`,
                      onChange: (p, ps) => {
                        setPage(p);
                        setPageSize(ps);
                      },
                    }}
                  />
                </>
              ),
            },
            {
              key: "webssh_replay",
              label: (
                <Space size={6}>
                  <CodeOutlined />
                  <span>WebSSH 会话审计与命令回放 ({termSessions.length})</span>
                </Space>
              ),
              children: (
                <>
                  <div style={{ display: "flex", justifyContent: "flex-end", marginBottom: 12 }}>
                    <Button icon={<ReloadOutlined />} onClick={() => void loadTerminalSessions()} loading={termLoading}>
                      刷新会话
                    </Button>
                  </div>
                  <Table
                    rowKey="id"
                    columns={termColumns}
                    dataSource={termSessions}
                    loading={termLoading}
                    scroll={{ x: 1020 }}
                    pagination={{ pageSize: 15 }}
                    size="small"
                  />
                </>
              ),
            },
          ]}
        />
      </Card>

      <Drawer
        title={
          replaySession
            ? `WebSSH 命令回放：${replaySession.username} @ ${replaySession.host_hostname}`
            : "WebSSH 命令回放"
        }
        open={Boolean(replaySession)}
        width={680}
        onClose={() => setReplaySession(null)}
      >
        {replaySession && (
          <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
            <Descriptions bordered column={2} size="small">
              <Descriptions.Item label="操作人">{replaySession.username}</Descriptions.Item>
              <Descriptions.Item label="主机环境">
                <Space size={6}>
                  <EnvBadge env={replaySession.host_env_tag} compact />
                  <span className="mono-text">{replaySession.host_hostname}</span>
                </Space>
              </Descriptions.Item>
              <Descriptions.Item label="接入时间">
                {dayjs(replaySession.started_at).format("YYYY-MM-DD HH:mm:ss")}
              </Descriptions.Item>
              <Descriptions.Item label="结束时间">
                {replaySession.closed_at ? dayjs(replaySession.closed_at).format("YYYY-MM-DD HH:mm:ss") : "会话进行中"}
              </Descriptions.Item>
            </Descriptions>

            <div
              className="mono-text"
              style={{
                background: "#090d16",
                color: "#e2e8f0",
                borderRadius: 8,
                padding: 14,
                minHeight: 280,
                maxHeight: 460,
                overflowY: "auto",
                fontSize: 12.5,
                lineHeight: 1.7,
                border: "1px solid #1e293b",
              }}
            >
              {(replaySession.command_history ?? []).length === 0 ? (
                <div style={{ color: "#64748b" }}>本次 WebSSH 会话暂未捕获输入命令行。</div>
              ) : (
                replaySession.command_history.map((item, idx) => (
                  <div
                    key={idx}
                    style={{
                      padding: "4px 6px",
                      borderRadius: 4,
                      marginBottom: 4,
                      background: item.blocked ? "rgba(239, 68, 68, 0.16)" : "transparent",
                      borderLeft: item.blocked ? "3px solid #ef4444" : "3px solid transparent",
                    }}
                  >
                    <span style={{ color: "#64748b", marginRight: 8 }}>
                      [{dayjs(item.ts).format("HH:mm:ss")}]
                    </span>
                    <span style={{ color: "#38bdf8", marginRight: 6 }}>$</span>
                    <span style={{ color: item.blocked ? "#fca5a5" : "#e2e8f0" }}>{item.command}</span>
                    {item.blocked && (
                      <Tag color="error" style={{ marginLeft: 8, fontSize: 10.5 }}>
                        已拦截 ({(item.rule_ids ?? []).join(", ")})
                      </Tag>
                    )}
                  </div>
                ))
              )}
            </div>
          </div>
        )}
      </Drawer>

      <Drawer
        title="审计事件详情快照"
        open={Boolean(selectedLog)}
        width={560}
        onClose={() => setSelectedLog(null)}
      >
        {selectedLog && (
          <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            <Descriptions bordered column={1} size="small">
              <Descriptions.Item label="事件 ID">
                <span className="mono-text">{selectedLog.id}</span>
              </Descriptions.Item>
              <Descriptions.Item label="发生时间">
                {dayjs(selectedLog.created_at).format("YYYY-MM-DD HH:mm:ss")}
              </Descriptions.Item>
              <Descriptions.Item label="操作人">{selectedLog.actor_name}</Descriptions.Item>
              <Descriptions.Item label="审计动作">
                <Tag color="blue">{selectedLog.action}</Tag>
              </Descriptions.Item>
              <Descriptions.Item label="风险等级">
                <Tag color={RISK_TAG_COLOR[selectedLog.risk_level] ?? "default"}>
                  {selectedLog.risk_level}
                </Tag>
              </Descriptions.Item>
              <Descriptions.Item label="环境">
                {selectedLog.env_tag ? <EnvBadge env={selectedLog.env_tag} /> : "-"}
              </Descriptions.Item>
              <Descriptions.Item label="资源">
                {selectedLog.resource_type} / {selectedLog.resource_id || "-"}
              </Descriptions.Item>
              <Descriptions.Item label="客户端 IP">{selectedLog.client_ip || "-"}</Descriptions.Item>
            </Descriptions>

            <div>
              <Text strong>结构化审计明细（敏感字段已脱敏）：</Text>
              <pre
                className="mono-text"
                style={{
                  marginTop: 8,
                  padding: 14,
                  borderRadius: 8,
                  background: "#0f172a",
                  color: "#e2e8f0",
                  fontSize: 12,
                  overflowX: "auto",
                  maxHeight: 380,
                }}
              >
                {JSON.stringify(selectedLog.detail, null, 2)}
              </pre>
            </div>
          </div>
        )}
      </Drawer>
    </div>
  );
};
