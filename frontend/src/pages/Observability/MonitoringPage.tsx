import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertOutlined,
  CheckCircleOutlined,
  ExportOutlined,
  MonitorOutlined,
  PlayCircleOutlined,
  ReloadOutlined,
  RobotOutlined,
  SearchOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  Col,
  Input,
  Progress,
  Row,
  Select,
  Space,
  Statistic,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs from "dayjs";
import { useNavigate } from "react-router-dom";
import { getErrorMessage } from "../../api/client";
import { hostsApi, observabilityApi } from "../../api/endpoints";
import { EnvBadge } from "../../components/EnvBadge";
import { OpsChart } from "../../components/OpsChart";
import { useAuth } from "../../contexts/AuthContext";
import { useCopilot } from "../../contexts/CopilotContext";
import type {
  AlertSeverity,
  AlertStatus,
  Host,
  HostMetricsSeriesResponse,
  MonitoringOverview,
  UnifiedAlert,
} from "../../types/api";
import { ModeBadge } from "../Integrations/MCPConnectorsTab";

const { Text } = Typography;

const SEVERITY_META: Record<AlertSeverity, { label: string; color: string }> = {
  CRITICAL: { label: "CRITICAL 紧急", color: "error" },
  HIGH: { label: "HIGH 严重", color: "volcano" },
  WARNING: { label: "WARNING 警告", color: "warning" },
  INFO: { label: "INFO 提示", color: "blue" },
};

const ALERT_STATUS_META: Record<AlertStatus, { label: string; color: string }> = {
  FIRING: { label: "告警中", color: "error" },
  ACKED: { label: "已确认", color: "processing" },
  RESOLVED: { label: "已恢复", color: "success" },
};

export const MonitoringPage: React.FC = () => {
  const { canOperate } = useAuth();
  const { openCopilotWithContext } = useCopilot();
  const { message } = App.useApp();
  const navigate = useNavigate();

  const [overview, setOverview] = useState<MonitoringOverview | null>(null);
  const [alerts, setAlerts] = useState<UnifiedAlert[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [ackingId, setAckingId] = useState<string | null>(null);

  const [severity, setSeverity] = useState<string | undefined>(undefined);
  const [statusFilter, setStatusFilter] = useState<string | undefined>(undefined);
  const [envFilter, setEnvFilter] = useState<string | undefined>(undefined);
  const [keyword, setKeyword] = useState("");
  const [debouncedKeyword, setDebouncedKeyword] = useState("");
  const [page, setPage] = useState(1);

  // V2.0-A Real Host Telemetry State
  const [hosts, setHosts] = useState<Host[]>([]);
  const [selectedHostId, setSelectedHostId] = useState<string | undefined>(undefined);
  const selectedHostIdRef = useRef<string | undefined>(undefined);
  selectedHostIdRef.current = selectedHostId;
  const [metricWindow, setMetricWindow] = useState<"15m" | "1h" | "6h" | "24h">("1h");
  const [autoRefresh, setAutoRefresh] = useState<boolean>(true);
  const [metricsSeries, setMetricsSeries] = useState<HostMetricsSeriesResponse | null>(null);
  const [samplingNow, setSamplingNow] = useState(false);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedKeyword(keyword.trim());
    }, 300);
    return () => window.clearTimeout(timer);
  }, [keyword]);

  const loadMetrics = useCallback(async (hid?: string, win?: "15m" | "1h" | "6h" | "24h") => {
    const targetId = hid ?? selectedHostIdRef.current;
    if (!targetId) return;
    try {
      const res = await observabilityApi.hostMetrics(targetId, win ?? metricWindow);
      setMetricsSeries(res);
    } catch {
      // ignore transient error
    }
  }, [metricWindow]);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [ov, alRes, hRes] = await Promise.all([
        observabilityApi.monitoringOverview(),
        observabilityApi.listAlerts({
          severity,
          status: statusFilter,
          env_tag: envFilter,
          q: debouncedKeyword || undefined,
          page,
          page_size: 10,
        }),
        hostsApi.list({ page: 1, page_size: 100 }),
      ]);
      setOverview(ov);
      setAlerts(alRes.items);
      setTotal(alRes.total);
      setHosts(hRes.items);
      if (hRes.items.length > 0 && !selectedHostIdRef.current) {
        const prdDefault = hRes.items.find((h) => h.hostname === "target-prd-01") ?? hRes.items[0];
        setSelectedHostId(prdDefault.id);
      }
    } catch (err) {
      message.error(getErrorMessage(err, "加载统一监控视图失败"));
    } finally {
      setLoading(false);
    }
  }, [severity, statusFilter, envFilter, debouncedKeyword, page, message]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  useEffect(() => {
    if (selectedHostId) {
      void loadMetrics(selectedHostId, metricWindow);
    }
  }, [selectedHostId, metricWindow, loadMetrics]);

  useEffect(() => {
    if (!autoRefresh || !selectedHostId) return;
    const timer = window.setInterval(() => {
      void loadMetrics(selectedHostId, metricWindow);
    }, 30000);
    return () => window.clearInterval(timer);
  }, [autoRefresh, selectedHostId, metricWindow, loadMetrics]);

  const handleSampleNow = async () => {
    if (!selectedHostId) return;
    setSamplingNow(true);
    try {
      const res = await observabilityApi.sampleHostNow(selectedHostId);
      if (res.sampled) {
        message.success("已完成一次实时 SSH 只读采样");
        await loadMetrics(selectedHostId, metricWindow);
      } else {
        message.warning(res.message || "采样未返回数据");
      }
    } catch (err) {
      message.error(getErrorMessage(err));
    } finally {
      setSamplingNow(false);
    }
  };

  const buildMetricOption = useCallback((
    title: string,
    color: string,
    areaColor: string,
    values: number[],
    times: string[],
    unit: string,
    maxY?: number,
  ) => {
    return {
      title: { text: title, textStyle: { fontSize: 12.5, fontWeight: 600, color: "#0f172a" }, left: 6, top: 4 },
      tooltip: { trigger: "axis" as const, valueFormatter: (v: unknown) => `${v}${unit}` },
      grid: { left: 42, right: 14, top: 32, bottom: 26 },
      xAxis: {
        type: "category" as const,
        data: times.length ? times : ["--"],
        axisLabel: { fontSize: 10, color: "#64748b" },
      },
      yAxis: {
        type: "value" as const,
        min: 0,
        ...(maxY !== undefined ? { max: maxY } : {}),
        axisLabel: { fontSize: 10, color: "#64748b" },
        splitLine: { lineStyle: { color: "#f1f5f9" } },
      },
      series: [
        {
          type: "line" as const,
          smooth: true,
          showSymbol: values.length <= 20,
          lineStyle: { width: 2, color },
          itemStyle: { color },
          areaStyle: { color: areaColor },
          data: values.length ? values : [0],
        },
      ],
    };
  }, []);

  const { cpuOpt, memOpt, diskOpt, loadOpt } = useMemo(() => {
    const pts = metricsSeries?.points ?? [];
    const times = pts.map((p) => dayjs(p.sampled_at).format("HH:mm:ss"));
    return {
      cpuOpt: buildMetricOption("CPU 使用率 (%)", "#2563eb", "rgba(37,99,235,0.14)", pts.map((p) => p.cpu_pct), times, "%", 100),
      memOpt: buildMetricOption("内存使用率 (%)", "#7c3aed", "rgba(124,58,237,0.14)", pts.map((p) => p.mem_pct), times, "%", 100),
      diskOpt: buildMetricOption("磁盘使用率 (%)", "#ea580c", "rgba(234,88,12,0.14)", pts.map((p) => p.disk_pct), times, "%", 100),
      loadOpt: buildMetricOption("系统 1 分钟负载 (Load 1m)", "#059669", "rgba(5,150,105,0.14)", pts.map((p) => p.load_1m), times, ""),
    };
  }, [metricsSeries, buildMetricOption]);

  const columns: ColumnsType<UnifiedAlert> = [
    {
      title: "等级",
      dataIndex: "severity",
      width: 92,
      render: (sev: AlertSeverity) => {
        const meta = SEVERITY_META[sev] ?? { label: sev, color: "default" };
        return (
          <Tag color={meta.color} style={{ marginInlineEnd: 0, fontSize: 11 }}>
            {sev}
          </Tag>
        );
      },
    },
    {
      title: "告警标题与指纹",
      key: "title",
      width: 195,
      render: (_, r) => (
        <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
          <Text strong ellipsis={{ tooltip: r.title }} style={{ maxWidth: 180 }}>
            {r.title}
          </Text>
          <Text type="secondary" className="mono-text" ellipsis={{ tooltip: `${r.source_type} · ${r.fingerprint}` }} style={{ fontSize: 11, maxWidth: 180 }}>
            {r.source_type} · {r.fingerprint}
          </Text>
        </div>
      ),
    },
    {
      title: "主机 / 环境",
      key: "host",
      width: 130,
      render: (_, r) => (
        <Space size={4} wrap>
          {r.env_tag && <EnvBadge env={r.env_tag} compact />}
          <Text className="mono-text" ellipsis={{ tooltip: r.hostname || r.host_ci_id || "-" }} style={{ fontSize: 11.5, maxWidth: 80 }}>
            {r.hostname || r.host_ci_id || "-"}
          </Text>
        </Space>
      ),
    },
    {
      title: "数据源",
      key: "conn",
      width: 130,
      render: (_, r) => (
        <Space direction="vertical" size={1}>
          <Text ellipsis style={{ fontSize: 11.5, maxWidth: 118 }}>
            {r.connector_name || r.source_type}
          </Text>
          {r.connection_mode && <ModeBadge mode={r.connection_mode} />}
        </Space>
      ),
    },
    {
      title: "状态",
      key: "status",
      width: 66,
      render: (_, r) => {
        const meta = ALERT_STATUS_META[r.status] ?? { label: r.status, color: "default" };
        return (
          <Tooltip title={r.acked_by ? `由 ${r.acked_by} 确认` : undefined}>
            <Tag color={meta.color} style={{ marginInlineEnd: 0, fontSize: 11 }}>
              {meta.label}
            </Tag>
          </Tooltip>
        );
      },
    },
    {
      title: "触发时间",
      dataIndex: "fired_at",
      width: 86,
      render: (dt: string) => (
        <span className="mono-text" style={{ fontSize: 11 }}>
          {dayjs(dt).format("MM-DD HH:mm")}
        </span>
      ),
    },
    {
      title: "联动排障",
      key: "action",
      width: 195,
      render: (_, r) => (
        <Space size={0}>
          <Tooltip title="打开 AI 副驾驶并携带本告警跨系统定位根因">
            <Button
              type="link"
              size="small"
              style={{ paddingInline: 4 }}
              icon={<RobotOutlined />}
              onClick={() =>
                void openCopilotWithContext({
                  contextType: "alert",
                  contextId: r.id,
                  title: `告警诊断：${r.title}`,
                  autoPrompt: `请对告警「${r.title}」（主机：${r.hostname || r.host_ci_id || "未知"}，等级：${r.severity}）进行跨系统只读根因定位并给出安全处置建议。`,
                })
              }
            >
              AI 诊断
            </Button>
          </Tooltip>
          {r.status === "FIRING" && (
            <Button
              type="link"
              size="small"
              style={{ paddingInline: 4 }}
              icon={<CheckCircleOutlined />}
              disabled={!canOperate}
              loading={ackingId === r.id}
              onClick={async () => {
                setAckingId(r.id);
                try {
                  await observabilityApi.ackAlert(r.id);
                  message.success("告警已确认并同步审计");
                  await loadAll();
                } catch (err) {
                  message.error(getErrorMessage(err));
                } finally {
                  setAckingId(null);
                }
              }}
            >
              确认
            </Button>
          )}
          <Tooltip title="携带主机上下文跳转作业执行终端发起诊断">
            <Button
              type="link"
              size="small"
              style={{ paddingInline: 4 }}
              icon={<PlayCircleOutlined />}
              onClick={() => navigate(r.matched_host_id ? `/executions?hostId=${r.matched_host_id}` : "/executions")}
            >
              执行
            </Button>
          </Tooltip>
        </Space>
      ),
    },
  ];

  const sum = overview?.summary;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <Alert
        type="info"
        showIcon
        message="轻量监控告警聚合门户：通过 MCP 底座实时聚合 Zabbix / Prometheus 活跃告警与主机关键水位；复杂大屏与深度指标分析点击右上角「穿透至原系统」直达。"
      />

      {/* Connector Status & Penetrate Links */}
      <Card
        className="ops-card"
        size="small"
        title={
          <Space>
            <MonitorOutlined style={{ color: "#2563eb" }} />
            <span>已接入监控数据源（{overview?.connectors.length ?? 0}）</span>
          </Space>
        }
        extra={
          <Button icon={<ReloadOutlined />} size="small" onClick={() => void loadAll()} loading={loading}>
            刷新数据
          </Button>
        }
      >
        <Space wrap size={12}>
          {(overview?.connectors ?? []).map((c) => (
            <Card key={c.id} size="small" style={{ minWidth: 270, background: "#f8fafc" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                <div>
                  <div style={{ fontWeight: 600 }}>{c.name}</div>
                  <div style={{ marginTop: 4 }}>
                    <ModeBadge mode={c.connection_mode} />
                  </div>
                </div>
                {c.external_ui_url && (
                  <Button
                    type="primary"
                    ghost
                    size="small"
                    icon={<ExportOutlined />}
                    href={c.external_ui_url}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    穿透原系统
                  </Button>
                )}
              </div>
            </Card>
          ))}
        </Space>
      </Card>

      {/* Top KPI Cards */}
      <Row gutter={[16, 16]}>
        <Col xs={24} sm={12} md={6}>
          <Card className="ops-card" size="small">
            <Statistic
              title="活跃告警总数 (Firing)"
              value={sum?.firing_count ?? 0}
              prefix={<AlertOutlined style={{ color: "#dc2626" }} />}
              valueStyle={{ color: "#dc2626" }}
            />
          </Card>
        </Col>
        <Col xs={24} sm={12} md={6}>
          <Card className="ops-card" size="small">
            <Statistic
              title="CRITICAL 紧急告警"
              value={sum?.critical_firing ?? 0}
              valueStyle={{ color: "#b91c1c" }}
            />
          </Card>
        </Col>
        <Col xs={24} sm={12} md={6}>
          <Card className="ops-card" size="small">
            <Statistic
              title="HIGH 严重告警"
              value={sum?.high_firing ?? 0}
              valueStyle={{ color: "#ea580c" }}
            />
          </Card>
        </Col>
        <Col xs={24} sm={12} md={6}>
          <Card className="ops-card" size="small">
            <Statistic
              title="已确认 / 已恢复"
              value={(sum?.acked_count ?? 0) + (sum?.resolved_count ?? 0)}
              valueStyle={{ color: "#16a34a" }}
            />
          </Card>
        </Col>
      </Row>

      {/* Real-time Host Telemetry 4-Panel ECharts */}
      <Card
        className="ops-card"
        styles={{ header: { paddingBlock: 10 } }}
        title={
          <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
            <Space size={8} wrap>
              <MonitorOutlined style={{ color: "#2563eb" }} />
              <span>主机实时性能监控（30s 采样）</span>
              {metricsSeries?.latest && (
                <Tag color="geekblue" className="mono-text" style={{ marginInlineEnd: 0 }}>
                  样本 {(metricsSeries.points ?? []).length} · {dayjs(metricsSeries.latest.sampled_at).format("HH:mm:ss")}
                </Tag>
              )}
            </Space>
            <Space wrap size={8}>
              <Select
                size="small"
                style={{ width: 195 }}
                value={selectedHostId}
                onChange={(v) => setSelectedHostId(v)}
                placeholder="选择监控主机"
                options={hosts.map((h) => ({
                  label: `${h.hostname} (${h.env_tag})`,
                  value: h.id,
                }))}
              />
              <Select
                size="small"
                style={{ width: 78 }}
                value={metricWindow}
                onChange={(v) => setMetricWindow(v)}
                options={[
                  { label: "15m", value: "15m" },
                  { label: "1h", value: "1h" },
                  { label: "6h", value: "6h" },
                  { label: "24h", value: "24h" },
                ]}
              />
              <Space size={4}>
                <span style={{ fontSize: 12, color: "#64748b", fontWeight: 400 }}>自动刷新</span>
                <Switch size="small" checked={autoRefresh} onChange={setAutoRefresh} />
              </Space>
              {canOperate && (
                <Button size="small" icon={<ReloadOutlined />} loading={samplingNow} onClick={() => void handleSampleNow()}>
                  立即采样
                </Button>
              )}
            </Space>
          </div>
        }
      >
        <Row gutter={[14, 14]}>
          <Col xs={24} md={12}>
            <OpsChart option={cpuOpt} height={195} />
          </Col>
          <Col xs={24} md={12}>
            <OpsChart option={memOpt} height={195} />
          </Col>
          <Col xs={24} md={12}>
            <OpsChart option={diskOpt} height={195} />
          </Col>
          <Col xs={24} md={12}>
            <OpsChart option={loadOpt} height={195} />
          </Col>
        </Row>
      </Card>

      {/* Host Resource Metrics Cards */}
      {(overview?.host_metrics.length ?? 0) > 0 && (
        <Row gutter={[16, 16]}>
          {overview!.host_metrics.map((hm) => (
            <Col xs={24} md={8} key={`${hm.connector_name}-${hm.hostname}`}>
              <Card
                className="ops-card"
                size="small"
                title={
                  <Space size={6}>
                    <span className="mono-text">{hm.hostname}</span>
                    <ModeBadge mode={hm.connection_mode} />
                  </Space>
                }
              >
                <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12 }}>
                    <span>CPU 使用率</span>
                    <span className="mono-text">{hm.metrics.cpu_usage_pct ?? 0}%</span>
                  </div>
                  <Progress percent={Number(hm.metrics.cpu_usage_pct ?? 0)} showInfo={false} size="small" />
                  <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12 }}>
                    <span>内存使用率</span>
                    <span className="mono-text">{hm.metrics.memory_usage_pct ?? 0}%</span>
                  </div>
                  <Progress
                    percent={Number(hm.metrics.memory_usage_pct ?? 0)}
                    showInfo={false}
                    size="small"
                    status={Number(hm.metrics.memory_usage_pct ?? 0) > 80 ? "exception" : "normal"}
                  />
                  <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12 }}>
                    <span>磁盘水位</span>
                    <span className="mono-text">{hm.metrics.disk_usage_pct ?? 0}%</span>
                  </div>
                  <Progress
                    percent={Number(hm.metrics.disk_usage_pct ?? 0)}
                    showInfo={false}
                    size="small"
                    status={Number(hm.metrics.disk_usage_pct ?? 0) > 85 ? "exception" : "normal"}
                  />
                </div>
              </Card>
            </Col>
          ))}
        </Row>
      )}

      {/* Alerts Table */}
      <Card
        className="ops-card"
        title="统一告警事件列表"
        extra={
          <Space wrap size={8}>
            <Input
              allowClear
              placeholder="搜索标题/主机/CI"
              prefix={<SearchOutlined />}
              style={{ width: 190 }}
              value={keyword}
              onChange={(e) => {
                setKeyword(e.target.value);
                setPage(1);
              }}
            />
            <Select
              allowClear
              placeholder="级别"
              style={{ width: 120 }}
              value={severity}
              onChange={(v) => {
                setSeverity(v);
                setPage(1);
              }}
              options={[
                { label: "CRITICAL", value: "CRITICAL" },
                { label: "HIGH", value: "HIGH" },
                { label: "WARNING", value: "WARNING" },
                { label: "INFO", value: "INFO" },
              ]}
            />
            <Select
              allowClear
              placeholder="状态"
              style={{ width: 110 }}
              value={statusFilter}
              onChange={(v) => {
                setStatusFilter(v);
                setPage(1);
              }}
              options={[
                { label: "告警中", value: "FIRING" },
                { label: "已确认", value: "ACKED" },
                { label: "已恢复", value: "RESOLVED" },
              ]}
            />
            <Select
              allowClear
              placeholder="环境"
              style={{ width: 105 }}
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
          </Space>
        }
      >
        <Table
          rowKey="id"
          columns={columns}
          dataSource={alerts}
          loading={loading}
          size="small"
          pagination={{
            current: page,
            pageSize: 10,
            total,
            onChange: setPage,
            showTotal: (t) => `共 ${t} 条告警`,
          }}
        />
      </Card>
    </div>
  );
};
