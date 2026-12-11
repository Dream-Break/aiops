import React, { useCallback, useEffect, useMemo, useState } from "react";
import { ExportOutlined, FileSearchOutlined, SearchOutlined, WarningOutlined } from "@ant-design/icons";
import { Alert, App, Button, Card, Col, Input, Row, Select, Space, Table, Tag, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs from "dayjs";
import { getErrorMessage } from "../../api/client";
import { mcpApi, observabilityApi } from "../../api/endpoints";
import { OpsChart } from "../../components/OpsChart";
import type { LogSearchResponse, MCPConnector } from "../../types/api";
import { ModeBadge } from "../Integrations/MCPConnectorsTab";

const { Text } = Typography;

const LEVEL_COLOR: Record<string, string> = {
  ERROR: "error",
  WARN: "warning",
  INFO: "blue",
};

export const LogsPage: React.FC = () => {
  const { message } = App.useApp();

  const [esConnectors, setEsConnectors] = useState<MCPConnector[]>([]);
  const [connectorId, setConnectorId] = useState<string | undefined>(undefined);
  const [keyword, setKeyword] = useState("");
  const [level, setLevel] = useState("ALL");
  const [hostname, setHostname] = useState("");
  const [minutes, setMinutes] = useState(60);
  const [loading, setLoading] = useState(false);
  const [data, setData] = useState<LogSearchResponse | null>(null);
  const [selectedBucket, setSelectedBucket] = useState<string | null>(null);

  const loadLogs = useCallback(
    async (cid?: string, overrideLevel?: string) => {
      setLoading(true);
      try {
        const res = await observabilityApi.searchLogs({
          connector_id: cid ?? connectorId ?? null,
          keyword: keyword.trim() || undefined,
          level: overrideLevel ?? level,
          hostname: hostname.trim() || undefined,
          minutes,
          size: 50,
        });
        setData(res);
      } catch (err) {
        message.error(getErrorMessage(err, "检索日志失败"));
      } finally {
        setLoading(false);
      }
    },
    [connectorId, keyword, level, hostname, minutes, message],
  );

  useEffect(() => {
    void mcpApi
      .listConnectors({ connector_type: "elasticsearch" })
      .then((list) => {
        setEsConnectors(list);
        if (list.length > 0 && !connectorId) {
          setConnectorId(list[0].id);
        }
      })
      .catch(() => {});
    void loadLogs();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const histogramOption = useMemo(() => {
    const buckets = data?.buckets ?? [];
    return {
      tooltip: { trigger: "axis" as const, axisPointer: { type: "shadow" as const } },
      legend: { data: ["ERROR", "WARN", "INFO"], bottom: 0, textStyle: { fontSize: 11 } },
      grid: { left: 36, right: 16, top: 16, bottom: 44 },
      xAxis: {
        type: "category" as const,
        data: buckets.map((b) => b.label),
        axisLabel: { color: "#475569", fontSize: 11 },
      },
      yAxis: { type: "value" as const, minInterval: 1, splitLine: { lineStyle: { color: "#f1f5f9" } } },
      series: [
        {
          name: "ERROR",
          type: "bar" as const,
          stack: "logs",
          barWidth: 26,
          itemStyle: { color: "#ef4444" },
          data: buckets.map((b) => b.error ?? b.errors ?? 0),
        },
        {
          name: "WARN",
          type: "bar" as const,
          stack: "logs",
          barWidth: 26,
          itemStyle: { color: "#f59e0b" },
          data: buckets.map((b) => b.warn ?? Math.max(0, Math.round((b.total - (b.errors ?? 0)) * 0.4))),
        },
        {
          name: "INFO",
          type: "bar" as const,
          stack: "logs",
          barWidth: 26,
          itemStyle: { color: "#3b82f6", borderRadius: [4, 4, 0, 0] },
          data: buckets.map((b) =>
            b.info ?? Math.max(0, b.total - (b.errors ?? 0) - Math.round((b.total - (b.errors ?? 0)) * 0.4)),
          ),
        },
      ],
    };
  }, [data?.buckets]);

  const handleBarClick = useCallback(
    (p: { seriesName?: string; name?: string }) => {
      const targetLvl =
        p.seriesName === "ERROR" || p.seriesName === "WARN" || p.seriesName === "INFO"
          ? p.seriesName
          : "ERROR";
      setLevel(targetLvl);
      if (p.name) {
        setSelectedBucket(p.name);
      }
      void loadLogs(undefined, targetLvl);
    },
    [loadLogs],
  );

  const displayedHits = useMemo(() => {
    const allHits = data?.hits ?? [];
    if (!selectedBucket) return allHits;
    const prefix = selectedBucket.replace("...", "").trim();
    const matched = allHits.filter((h) => {
      const ts = h.timestamp ? dayjs(String(h.timestamp)).format("HH:mm") : "";
      return ts.startsWith(prefix.slice(0, 4)) || ts.includes(prefix);
    });
    return matched.length > 0 ? matched : allHits;
  }, [data?.hits, selectedBucket]);

  const columns: ColumnsType<Record<string, unknown>> = [
    {
      title: "时间",
      dataIndex: "timestamp",
      width: 155,
      render: (val) => (
        <span className="mono-text" style={{ fontSize: 11.5 }}>
          {val ? dayjs(String(val)).format("MM-DD HH:mm:ss") : "-"}
        </span>
      ),
    },
    {
      title: "级别",
      dataIndex: "level",
      width: 90,
      render: (lvl: unknown) => {
        const s = String(lvl || "INFO").toUpperCase();
        return (
          <Tag color={LEVEL_COLOR[s] ?? "default"} style={{ marginInlineEnd: 0 }}>
            {s}
          </Tag>
        );
      },
    },
    {
      title: "主机 / 服务",
      key: "host_svc",
      width: 210,
      render: (_, r) => (
        <Space direction="vertical" size={1}>
          <span className="mono-text" style={{ fontSize: 12, fontWeight: 600 }}>
            {String(r.hostname || "-")}
          </span>
          <Text type="secondary" style={{ fontSize: 11.5 }}>
            {String(r.service || r.index || "-")}
          </Text>
        </Space>
      ),
    },
    {
      title: "日志内容",
      dataIndex: "message",
      width: 520,
      render: (msg: unknown) => (
        <span className="mono-text" style={{ fontSize: 12, wordBreak: "break-word" }}>
          {String(msg || "")}
        </span>
      ),
    },
    {
      title: "Trace ID",
      dataIndex: "trace_id",
      width: 120,
      render: (tr: unknown) => <span className="mono-text" style={{ fontSize: 11.5 }}>{String(tr || "-")}</span>,
    },
  ];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <Alert
        type="info"
        showIcon
        message="统一日志检索聚合门户：面向运维排障高频的关键字搜索、级别过滤与高频错误模式聚类；重度多维 Discover 分析请穿透至 Kibana 原系统。"
      />

      {/* Search Bar */}
      <Card
        className="ops-card"
        size="small"
        title={
          <Space>
            <FileSearchOutlined style={{ color: "#2563eb" }} />
            <span>Elasticsearch 日志检索</span>
            {data?.connector_name && <Tag color="geekblue">{data.connector_name}</Tag>}
            {data && <ModeBadge mode={data.connection_mode} />}
          </Space>
        }
        extra={
          data?.external_ui_url && (
            <Button
              type="primary"
              ghost
              size="small"
              icon={<ExportOutlined />}
              href={data.external_ui_url}
              target="_blank"
              rel="noopener noreferrer"
            >
              穿透至 Kibana
            </Button>
          )
        }
      >
        <Space wrap size={10} style={{ width: "100%" }}>
          {esConnectors.length > 0 && (
            <Select
              style={{ width: 190 }}
              value={connectorId}
              onChange={(v) => {
                setConnectorId(v);
                void loadLogs(v);
              }}
              options={esConnectors.map((c) => ({ label: c.name, value: c.id }))}
            />
          )}
          <Input
            allowClear
            placeholder="关键字（如 timeout / nginx / 502）"
            prefix={<SearchOutlined />}
            style={{ width: 250 }}
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
            onPressEnter={() => void loadLogs()}
          />
          <Select
            style={{ width: 120 }}
            value={level}
            onChange={setLevel}
            options={[
              { label: "全部级别", value: "ALL" },
              { label: "ERROR", value: "ERROR" },
              { label: "WARN", value: "WARN" },
              { label: "INFO", value: "INFO" },
            ]}
          />
          <Input
            allowClear
            placeholder="过滤主机名"
            style={{ width: 160 }}
            value={hostname}
            onChange={(e) => setHostname(e.target.value)}
          />
          <Select
            style={{ width: 120 }}
            value={minutes}
            onChange={setMinutes}
            options={[
              { label: "最近 15 分钟", value: 15 },
              { label: "最近 1 小时", value: 60 },
              { label: "最近 24 小时", value: 1440 },
            ]}
          />
          <Button type="primary" icon={<SearchOutlined />} loading={loading} onClick={() => void loadLogs()}>
            检索日志
          </Button>
        </Space>
      </Card>

      {/* Histogram + Error Patterns */}
      <Row gutter={[16, 16]}>
        <Col xs={24} md={12}>
          <Card
            className="ops-card"
            size="small"
            title="交互式时间分桶直方图（点击柱条聚焦筛选）"
            extra={
              selectedBucket && (
                <Tag color="blue" closable onClose={() => setSelectedBucket(null)}>
                  时间桶：{selectedBucket}
                </Tag>
              )
            }
          >
            <OpsChart option={histogramOption} height={185} onBarClick={handleBarClick} />
          </Card>
        </Col>
        <Col xs={24} md={12}>
          <Card
            className="ops-card"
            size="small"
            title={
              <Space>
                <WarningOutlined style={{ color: "#ea580c" }} />
                <span>高频错误模式 Top 聚合</span>
              </Space>
            }
          >
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {(data?.error_patterns ?? []).map((p, idx) => (
                <div
                  key={`${p.service}-${idx}`}
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    gap: 8,
                    padding: "6px 10px",
                    background: "#fff7ed",
                    borderRadius: 6,
                    border: "1px solid #fed7aa",
                  }}
                >
                  <Text ellipsis={{ tooltip: p.pattern }} className="mono-text" style={{ fontSize: 12, maxWidth: 430 }}>
                    [{p.service}] {p.pattern}
                  </Text>
                  <Tag color="volcano" style={{ marginInlineEnd: 0 }}>
                    {p.count} 次
                  </Tag>
                </div>
              ))}
            </div>
          </Card>
        </Col>
      </Row>

      {/* Log Hits Table */}
      <Card
        className="ops-card"
        title={`日志检索结果（${displayedHits.length} / ${data?.total ?? 0} 条）`}
      >
        <Table
          rowKey={(r, idx) => String(r.id ?? idx)}
          columns={columns}
          dataSource={displayedHits}
          loading={loading}
          scroll={{ x: 1120 }}
          pagination={{ pageSize: 15, showSizeChanger: false }}
          size="small"
        />
      </Card>
    </div>
  );
};
