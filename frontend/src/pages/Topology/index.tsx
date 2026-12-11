import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertOutlined,
  CloudServerOutlined,
  CodeOutlined,
  DatabaseOutlined,
  DeploymentUnitOutlined,
  PlayCircleOutlined,
  ReloadOutlined,
  RobotOutlined,
} from "@ant-design/icons";
import {
  Background,
  Controls,
  Handle,
  MiniMap,
  Position,
  ReactFlow,
  useNodesState,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import {
  Alert,
  App,
  Button,
  Card,
  Col,
  Descriptions,
  Drawer,
  Empty,
  Progress,
  Row,
  Space,
  Statistic,
  Tag,
  Typography,
} from "antd";
import dayjs from "dayjs";
import { useNavigate } from "react-router-dom";
import { getErrorMessage } from "../../api/client";
import { hostsApi, observabilityApi } from "../../api/endpoints";
import { EnvBadge } from "../../components/EnvBadge";
import { WebSSHTerminalDrawer } from "../../components/WebSSHTerminalDrawer";
import { useAuth } from "../../contexts/AuthContext";
import { useCopilot } from "../../contexts/CopilotContext";
import type { Host, TopologyNodeItem, TopologyResponse } from "../../types/api";

const { Text } = Typography;

const LED_CLASS: Record<string, string> = {
  healthy: "led-healthy",
  critical: "led-critical",
  warning: "led-warning",
  offline: "led-offline",
};

const KIND_STYLE: Record<string, { border: string; bg: string; tag: string; label: string }> = {
  application: { border: "#2563eb", bg: "#eff6ff", tag: "blue", label: "应用服务" },
  host: { border: "#0f172a", bg: "#ffffff", tag: "geekblue", label: "计算主机" },
  middleware: { border: "#7c3aed", bg: "#f5f3ff", tag: "purple", label: "中间件/DB" },
};

const TopologyCustomNode: React.FC<NodeProps> = ({ data }) => {
  const item = (data as { raw: TopologyNodeItem }).raw;
  const st = KIND_STYLE[item.kind] ?? KIND_STYLE.host;
  const ledCls = LED_CLASS[item.health_status] ?? "led-offline";
  const borderColor =
    item.health_status === "critical"
      ? "#ef4444"
      : item.health_status === "warning"
        ? "#f59e0b"
        : st.border;

  return (
    <div
      style={{
        minWidth: 215,
        padding: "10px 12px",
        borderRadius: 10,
        background: st.bg,
        border: `1.8px solid ${borderColor}`,
        boxShadow: "0 4px 12px rgba(15, 23, 42, 0.08)",
        cursor: item.kind === "host" ? "pointer" : "default",
      }}
    >
      <Handle type="target" position={Position.Top} style={{ background: borderColor }} />
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
        <Space size={6}>
          <span
            className={ledCls}
            style={{ width: 9, height: 9, borderRadius: "50%", display: "inline-block", flexShrink: 0 }}
          />
          <Tag color={st.tag} style={{ marginInlineEnd: 0, fontSize: 10.5 }}>
            {st.label}
          </Tag>
        </Space>
        {item.env_tag && <EnvBadge env={item.env_tag} compact />}
      </div>
      <div style={{ fontWeight: 700, fontSize: 13, color: "#0f172a", marginTop: 6 }}>{item.label}</div>
      {item.kind === "host" && (
        <div style={{ fontSize: 11, color: "#64748b", marginTop: 2 }} className="mono-text">
          {item.ip} · {item.ci_id}
        </div>
      )}
      {item.latest_metrics && (
        <div style={{ display: "flex", gap: 8, marginTop: 6, fontSize: 11, color: "#334155" }} className="mono-text">
          <span>CPU {item.latest_metrics.cpu_pct}%</span>
          <span>MEM {item.latest_metrics.mem_pct}%</span>
          <span>DISK {item.latest_metrics.disk_pct}%</span>
        </div>
      )}
      {item.active_alerts.length > 0 && (
        <Tag color="error" style={{ marginTop: 6, fontSize: 10.5, marginInlineEnd: 0 }}>
          {item.active_alerts.length} 条活跃告警
        </Tag>
      )}
      <Handle type="source" position={Position.Bottom} style={{ background: borderColor }} />
    </div>
  );
};

const nodeTypes = {
  topologyNode: TopologyCustomNode,
};

export const TopologyPage: React.FC = () => {
  const { message } = App.useApp();
  const { canOperate } = useAuth();
  const { openCopilotWithContext } = useCopilot();
  const navigate = useNavigate();

  const [topo, setTopo] = useState<TopologyResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [selectedNode, setSelectedNode] = useState<TopologyNodeItem | null>(null);
  const [sshHost, setSshHost] = useState<Host | null>(null);
  const [sshOpen, setSshOpen] = useState(false);

  const loadTopology = useCallback(async () => {
    setLoading(true);
    try {
      const res = await observabilityApi.topology();
      setTopo(res);
    } catch (err) {
      message.error(getErrorMessage(err, "加载应用资产拓扑失败"));
    } finally {
      setLoading(false);
    }
  }, [message]);

  useEffect(() => {
    void loadTopology();
  }, [loadTopology]);

  const [rfNodes, setRfNodes, onNodesChange] = useNodesState<Node>([]);

  const { builtNodes, rfEdges } = useMemo(() => {
    if (!topo) return { builtNodes: [] as Node[], rfEdges: [] as Edge[] };
    const tiers: Record<number, TopologyNodeItem[]> = {};
    for (const n of topo.nodes) {
      const t = Number.isFinite(n.tier) ? n.tier : 0;
      tiers[t] = tiers[t] ?? [];
      tiers[t].push(n);
    }
    const nextNodes: Node[] = [];
    Object.keys(tiers)
      .map(Number)
      .sort((a, b) => a - b)
      .forEach((tier) => {
        const list = tiers[tier] || [];
        const spacing = 275;
        const startX = Math.max(40, (980 - list.length * spacing) / 2);
        list.forEach((item, idx) => {
          nextNodes.push({
            id: item.id,
            type: "topologyNode",
            position: { x: startX + idx * spacing, y: 40 + tier * 185 },
            data: { raw: item },
          });
        });
      });
    const builtEdges: Edge[] = topo.edges.map((e) => ({
      id: e.id,
      source: e.source,
      target: e.target,
      label: e.label ?? undefined,
      animated: true,
      style: { stroke: "#64748b", strokeWidth: 1.6 },
      labelStyle: { fontSize: 10.5, fill: "#475569" },
    }));
    return { builtNodes: nextNodes, rfEdges: builtEdges };
  }, [topo]);

  useEffect(() => {
    setRfNodes(builtNodes);
  }, [builtNodes, setRfNodes]);

  const openWebSSHForNode = async (node: TopologyNodeItem) => {
    if (!node.host_id) return;
    try {
      const listRes = await hostsApi.list({ page: 1, page_size: 100 });
      const found = listRes.items.find((h) => h.id === node.host_id);
      if (found) {
        setSshHost(found);
        setSshOpen(true);
      } else {
        message.warning("未在主机库找到对应资产详情");
      }
    } catch (err) {
      message.error(getErrorMessage(err));
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <Alert
        type="info"
        showIcon
        message="应用与资产实时依存拓扑：自动融合 CMDB 主机资产、实时资源采样水位、统一告警中心状态与 BMC Discovery 软件实例，点击任意主机节点打开作战抽屉。"
      />

      <Row gutter={[16, 16]}>
        <Col xs={12} sm={6}>
          <Card className="ops-card" size="small">
            <Statistic title="拓扑节点总数" value={topo?.summary.total_nodes ?? 0} prefix={<DeploymentUnitOutlined />} />
          </Card>
        </Col>
        <Col xs={12} sm={6}>
          <Card className="ops-card" size="small">
            <Statistic title="纳管计算主机" value={topo?.summary.hosts ?? 0} prefix={<CloudServerOutlined style={{ color: "#2563eb" }} />} />
          </Card>
        </Col>
        <Col xs={12} sm={6}>
          <Card className="ops-card" size="small">
            <Statistic title="中间件/软件实例" value={topo?.summary.middlewares ?? 0} prefix={<DatabaseOutlined style={{ color: "#7c3aed" }} />} />
          </Card>
        </Col>
        <Col xs={12} sm={6}>
          <Card className="ops-card" size="small">
            <Statistic
              title="CRITICAL 告警节点"
              value={topo?.summary.critical_nodes ?? 0}
              prefix={<AlertOutlined style={{ color: "#dc2626" }} />}
              valueStyle={{ color: (topo?.summary.critical_nodes ?? 0) > 0 ? "#dc2626" : "#16a34a" }}
            />
          </Card>
        </Col>
      </Row>

      <Card
        className="ops-card"
        title={
          <Space>
            <DeploymentUnitOutlined style={{ color: "#2563eb" }} />
            <span>分层服务依赖拓扑画布（应用服务 ↔ 主机 ↔ 中间件/数据库）</span>
          </Space>
        }
        extra={
          <Space>
            <Space size={10} style={{ fontSize: 12 }}>
              <span><span className="led-healthy" style={{ width: 8, height: 8, borderRadius: "50%", display: "inline-block", marginRight: 4 }} />正常</span>
              <span><span className="led-critical" style={{ width: 8, height: 8, borderRadius: "50%", display: "inline-block", marginRight: 4 }} />CRITICAL</span>
              <span><span className="led-warning" style={{ width: 8, height: 8, borderRadius: "50%", display: "inline-block", marginRight: 4 }} />WARNING</span>
              <span><span className="led-offline" style={{ width: 8, height: 8, borderRadius: "50%", display: "inline-block", marginRight: 4 }} />离线</span>
            </Space>
            <Button icon={<ReloadOutlined />} size="small" loading={loading} onClick={() => void loadTopology()}>
              刷新拓扑
            </Button>
          </Space>
        }
        styles={{ body: { padding: 0, height: 560 } }}
      >
        {rfNodes.length === 0 ? (
          <div style={{ paddingTop: 140 }}>
            <Empty description="暂无主机或应用拓扑数据" />
          </div>
        ) : (
          <ReactFlow
            nodes={rfNodes}
            edges={rfEdges}
            onNodesChange={onNodesChange}
            nodeTypes={nodeTypes}
            fitView
            nodesDraggable
            onNodeClick={(_, node) => {
              const raw = (node.data as { raw?: TopologyNodeItem })?.raw;
              if (raw?.kind === "host") setSelectedNode(raw);
            }}
          >
            <Background gap={18} color="#e2e8f0" />
            <Controls />
            <MiniMap pannable zoomable />
          </ReactFlow>
        )}
      </Card>

      {/* Node Combat Drawer */}
      <Drawer
        open={Boolean(selectedNode)}
        onClose={() => setSelectedNode(null)}
        width={480}
        title={
          <Space>
            <span>节点作战抽屉</span>
            {selectedNode?.env_tag && <EnvBadge env={selectedNode.env_tag} />}
            <Tag className="mono-text">{selectedNode?.label}</Tag>
          </Space>
        }
      >
        {selectedNode && (
          <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            <Descriptions bordered size="small" column={1}>
              <Descriptions.Item label="CI 主键">{selectedNode.ci_id || "-"}</Descriptions.Item>
              <Descriptions.Item label="管理 IP">{selectedNode.ip || "-"}</Descriptions.Item>
              <Descriptions.Item label="操作系统">{selectedNode.os_distro || selectedNode.os_family || "-"}</Descriptions.Item>
              <Descriptions.Item label="健康态势">
                <Tag
                  color={
                    selectedNode.health_status === "critical"
                      ? "error"
                      : selectedNode.health_status === "warning"
                        ? "warning"
                        : selectedNode.health_status === "offline"
                          ? "default"
                          : "success"
                  }
                >
                  {selectedNode.health_status.toUpperCase()}
                </Tag>
              </Descriptions.Item>
            </Descriptions>

            <Card size="small" title="实时资源水位快照">
              {selectedNode.latest_metrics ? (
                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  <div>
                    <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12 }}>
                      <span>CPU 使用率</span>
                      <span className="mono-text">{selectedNode.latest_metrics.cpu_pct}%</span>
                    </div>
                    <Progress percent={selectedNode.latest_metrics.cpu_pct} size="small" showInfo={false} />
                  </div>
                  <div>
                    <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12 }}>
                      <span>内存使用率</span>
                      <span className="mono-text">{selectedNode.latest_metrics.mem_pct}%</span>
                    </div>
                    <Progress
                      percent={selectedNode.latest_metrics.mem_pct}
                      size="small"
                      showInfo={false}
                      status={selectedNode.latest_metrics.mem_pct > 85 ? "exception" : "normal"}
                    />
                  </div>
                  <div>
                    <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12 }}>
                      <span>磁盘使用率</span>
                      <span className="mono-text">{selectedNode.latest_metrics.disk_pct}%</span>
                    </div>
                    <Progress
                      percent={selectedNode.latest_metrics.disk_pct}
                      size="small"
                      showInfo={false}
                      status={selectedNode.latest_metrics.disk_pct > 85 ? "exception" : "normal"}
                    />
                  </div>
                  <Text type="secondary" style={{ fontSize: 11 }}>
                    采样时间：{dayjs(selectedNode.latest_metrics.sampled_at).format("YYYY-MM-DD HH:mm:ss")} · Load 1m ={" "}
                    {selectedNode.latest_metrics.load_1m}
                  </Text>
                </div>
              ) : (
                <Text type="secondary">暂无采样快照（可前往统一监控页立即触发一次采样）</Text>
              )}
            </Card>

            <Card size="small" title={`活跃告警（${selectedNode.active_alerts.length}）`}>
              {selectedNode.active_alerts.length === 0 ? (
                <Text type="secondary">当前无未恢复告警</Text>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  {selectedNode.active_alerts.map((al) => (
                    <div
                      key={al.id}
                      style={{
                        padding: "8px 10px",
                        borderRadius: 6,
                        background: "#fef2f2",
                        border: "1px solid #fecaca",
                        fontSize: 12,
                      }}
                    >
                      <Tag color={al.severity === "CRITICAL" ? "error" : "warning"}>{al.severity}</Tag>
                      <span style={{ fontWeight: 600 }}>{al.title}</span>
                    </div>
                  ))}
                </div>
              )}
            </Card>

            <Space direction="vertical" style={{ width: "100%" }}>
              <Button
                type="primary"
                block
                icon={<CodeOutlined />}
                disabled={!canOperate || !selectedNode.has_credential || selectedNode.os_family !== "linux"}
                onClick={() => void openWebSSHForNode(selectedNode)}
              >
                打开 WebSSH 终端
              </Button>
              <Button
                block
                icon={<RobotOutlined />}
                onClick={() => {
                  if (!selectedNode.host_id) return;
                  void openCopilotWithContext({
                    contextType: "host",
                    contextId: selectedNode.host_id,
                    title: `拓扑排障：${selectedNode.label}`,
                    autoPrompt: `请对主机 ${selectedNode.label}（环境 ${selectedNode.env_tag ?? "未知"}）进行只读指标、告警与日志关联诊断。`,
                  });
                }}
              >
                唤起 AI 根因诊断
              </Button>
              <Button
                block
                icon={<PlayCircleOutlined />}
                onClick={() => {
                  if (selectedNode.host_id) {
                    navigate(`/executions?hostId=${selectedNode.host_id}`);
                  }
                }}
              >
                发起受控脚本执行
              </Button>
            </Space>
          </div>
        )}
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
