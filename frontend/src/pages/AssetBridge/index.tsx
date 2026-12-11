import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ApiOutlined,
  CheckCircleOutlined,
  CloudSyncOutlined,
  CopyOutlined,
  DeleteOutlined,
  DiffOutlined,
  EditOutlined,
  PlayCircleOutlined,
  PlusOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  WarningFilled,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  Col,
  Drawer,
  Form,
  Input,
  Modal,
  Popconfirm,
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
import { getErrorMessage } from "../../api/client";
import { assetBridgeApi, mcpApi } from "../../api/endpoints";
import { EnvBadge } from "../../components/EnvBadge";
import { useAuth } from "../../contexts/AuthContext";
import type {
  AssetSyncDiffItem,
  AssetSyncPipeline,
  AssetSyncRun,
  EnvTag,
  MCPConnector,
} from "../../types/api";
import { ModeBadge } from "../Integrations/MCPConnectorsTab";

const { Text } = Typography;

const DIFF_ACTION_META: Record<AssetSyncDiffItem["action"], { label: string; color: string }> = {
  CREATE: { label: "新增主机 CREATE", color: "success" },
  UPDATE: { label: "属性更新 UPDATE", color: "processing" },
  UNCHANGED: { label: "无变化 UNCHANGED", color: "default" },
  SKIPPED: { label: "策略跳过 SKIPPED", color: "default" },
  CONFLICT_PRD_DOWNGRADE: { label: "PRD 防降级冲突拦截", color: "error" },
};

const RUN_STATUS_META: Record<string, { label: string; color: string }> = {
  PREVIEW_READY: { label: "待审预览", color: "gold" },
  SUCCESS: { label: "已提交成功", color: "success" },
  PARTIAL_CONFLICT: { label: "部分完成(含PRD保护拦截)", color: "warning" },
  FAILED: { label: "失败", color: "error" },
  RUNNING: { label: "运行中", color: "processing" },
};

export const AssetBridgePage: React.FC = () => {
  const { user, isAdmin, canOperate } = useAuth();
  const { message, notification } = App.useApp();

  const [pipelines, setPipelines] = useState<AssetSyncPipeline[]>([]);
  const [runs, setRuns] = useState<AssetSyncRun[]>([]);
  const [connectors, setConnectors] = useState<MCPConnector[]>([]);
  const [loading, setLoading] = useState(false);
  const [dryRunningId, setDryRunningId] = useState<string | null>(null);
  const [committingId, setCommittingId] = useState<string | null>(null);

  // Pipeline modal
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<AssetSyncPipeline | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [form] = Form.useForm();

  // Diff drawer
  const [activeRun, setActiveRun] = useState<AssetSyncRun | null>(null);
  const [pushConnectorId, setPushConnectorId] = useState<string>("");

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [pList, rList, cList] = await Promise.all([
        assetBridgeApi.listPipelines(),
        assetBridgeApi.listRuns(),
        mcpApi.listConnectors(),
      ]);
      setPipelines(pList);
      setRuns(rList);
      setConnectors(cList);
    } catch (err) {
      message.error(getErrorMessage(err, "加载资产同步桥梁数据失败"));
    } finally {
      setLoading(false);
    }
  }, [message]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const sourceConnectors = useMemo(
    () => connectors.filter((c) => ["bmc_discovery", "zabbix"].includes(c.connector_type)),
    [connectors],
  );
  const selectedPushConnector = useMemo(
    () => sourceConnectors.find((c) => c.id === pushConnectorId) ?? sourceConnectors[0] ?? null,
    [sourceConnectors, pushConnectorId],
  );
  const pushIngestEndpoint = selectedPushConnector
    ? `${window.location.origin}/api/v1/asset-bridge/ingest/${selectedPushConnector.id}`
    : `${window.location.origin}/api/v1/asset-bridge/ingest/{connector_id}`;
  const pushCurlSample = `curl -X POST "${pushIngestEndpoint}" \\
  -H "Content-Type: application/json" \\
  -H "X-Discovery-Token: <连接器加密 Push Token>" \\
  -d '{"auto_commit": false, "assets": [{"key": "ci-uat-web-02", "name": "uat-web-02", "ip_addr": "10.30.12.102", "os": "linux", "os_version": "Ubuntu 24.04 LTS"}]}'`;
  const cmdbConnectors = useMemo(
    () => connectors.filter((c) => c.connector_type === "external_cmdb"),
    [connectors],
  );

  const activeRunTouchesPrd = useMemo(() => {
    if (!activeRun) return false;
    return activeRun.diff_snapshot.some((item) => {
      if (item.action !== "CREATE" && item.action !== "UPDATE") return false;
      const afterEnv = String((item.after as Record<string, unknown>)?.env_tag ?? "");
      const beforeEnv = String((item.before as Record<string, unknown> | undefined)?.env_tag ?? "");
      return afterEnv === "PRD" || beforeEnv === "PRD";
    });
  }, [activeRun]);

  const handleSavePipeline = async () => {
    try {
      const vals = await form.validateFields();
      let fieldMapping: Record<string, string>;
      let envRules: Array<{ match_field: string; regex: string; env_tag: "DEV" | "TEST" | "UAT" | "PRD" }>;
      try {
        fieldMapping = JSON.parse(vals.field_mapping_json);
        envRules = JSON.parse(vals.env_tag_rules_json);
      } catch {
        message.error("字段映射与环境打标规则必须为合法 JSON");
        return;
      }

      setSubmitting(true);
      if (editing) {
        await assetBridgeApi.updatePipeline(editing.id, {
          name: vals.name,
          description: vals.description,
          source_connector_id: vals.source_connector_id,
          target_type: vals.target_type,
          target_connector_id: vals.target_connector_id || null,
          field_mapping: fieldMapping,
          env_tag_rules: envRules,
          conflict_policy: vals.conflict_policy,
          enabled: vals.enabled,
        });
        message.success("同步管道已更新");
      } else {
        await assetBridgeApi.createPipeline({
          name: vals.name,
          description: vals.description,
          source_connector_id: vals.source_connector_id,
          target_type: vals.target_type,
          target_connector_id: vals.target_connector_id || null,
          field_mapping: fieldMapping,
          env_tag_rules: envRules,
          conflict_policy: vals.conflict_policy,
          enabled: vals.enabled,
        });
        message.success("同步管道已创建");
      }
      setModalOpen(false);
      await loadAll();
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "保存同步管道失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleDryRun = async (pipeline: AssetSyncPipeline) => {
    setDryRunningId(pipeline.id);
    try {
      const run = await assetBridgeApi.dryRun(pipeline.id);
      setActiveRun(run);
      await loadAll();
      if (run.conflict_count > 0) {
        notification.warning({
          message: "Dry-Run 预览就绪：检测到 PRD 防降级保护冲突",
          description: `已安全拦截 ${run.conflict_count} 条试图降级 PRD 主机的外部数据，请审阅 Diff 后提交其余安全变更。`,
        });
      } else {
        message.success("Dry-Run 预览生成完成");
      }
    } catch (err) {
      message.error(getErrorMessage(err, "Dry-Run 执行失败"));
    } finally {
      setDryRunningId(null);
    }
  };

  const handleCommitRun = async (run: AssetSyncRun) => {
    setCommittingId(run.id);
    try {
      const committed = await assetBridgeApi.commitRun(run.id);
      setActiveRun(committed);
      await loadAll();
      notification.success({
        message: "资产同步已提交落库",
        description: `新增 ${committed.created_count} 台、更新 ${committed.updated_count} 台、PRD 保护拦截 ${committed.conflict_count} 条`,
      });
    } catch (err) {
      notification.error({
        message: "资产同步提交被拦截",
        description: getErrorMessage(err),
      });
    } finally {
      setCommittingId(null);
    }
  };

  const pipelineColumns: ColumnsType<AssetSyncPipeline> = [
    {
      title: "同步管道名称",
      key: "name",
      width: 240,
      render: (_, r) => (
        <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
          <Space size={6}>
            <CloudSyncOutlined style={{ color: "#2563eb" }} />
            <span style={{ fontWeight: 600 }}>{r.name}</span>
          </Space>
          {r.description && (
            <Text type="secondary" ellipsis={{ tooltip: r.description }} style={{ fontSize: 11.5, maxWidth: 225 }}>
              {r.description}
            </Text>
          )}
        </div>
      ),
    },
    {
      title: "数据源连接器",
      key: "src",
      width: 225,
      render: (_, r) => (
        <Space direction="vertical" size={2}>
          <span style={{ fontWeight: 500 }}>
            {r.source_connector_name} ({r.source_connector_type})
          </span>
          <ModeBadge mode={r.source_connection_mode} />
        </Space>
      ),
    },
    {
      title: "目标 / 冲突保护策略",
      key: "target",
      width: 215,
      render: (_, r) => (
        <Space direction="vertical" size={4}>
          <Tag color="geekblue" style={{ marginInlineEnd: 0 }}>
            {r.target_type === "local_hosts" ? "平台主机库 (hosts)" : "平台 + 外部 CMDB"}
          </Tag>
          <Tag color="red" icon={<SafetyCertificateOutlined />} style={{ marginInlineEnd: 0 }}>
            {r.conflict_policy}
          </Tag>
        </Space>
      ),
    },
    {
      title: "状态",
      dataIndex: "enabled",
      width: 85,
      render: (en: boolean) => (en ? <Tag color="success">启用</Tag> : <Tag>停用</Tag>),
    },
    {
      title: "操作",
      key: "op",
      fixed: "right",
      width: 220,
      render: (_, r) => (
        <Space size={4}>
          <Button
            type="primary"
            ghost
            size="small"
            icon={<PlayCircleOutlined />}
            disabled={!canOperate || !r.enabled}
            loading={dryRunningId === r.id}
            onClick={() => void handleDryRun(r)}
          >
            Dry-Run 预览
          </Button>
          <Button
            type="link"
            size="small"
            icon={<EditOutlined />}
            disabled={!isAdmin}
            onClick={() => {
              setEditing(r);
              form.setFieldsValue({
                name: r.name,
                description: r.description,
                source_connector_id: r.source_connector_id,
                target_type: r.target_type,
                target_connector_id: r.target_connector_id,
                field_mapping_json: JSON.stringify(r.field_mapping, null, 2),
                env_tag_rules_json: JSON.stringify(r.env_tag_rules, null, 2),
                conflict_policy: r.conflict_policy,
                enabled: r.enabled,
              });
              setModalOpen(true);
            }}
          >
            编辑
          </Button>
          <Popconfirm
            title={`删除管道 ${r.name}？`}
            okText="删除"
            cancelText="取消"
            disabled={!isAdmin}
            onConfirm={async () => {
              try {
                await assetBridgeApi.deletePipeline(r.id);
                message.success("同步管道已删除");
                await loadAll();
              } catch (err) {
                message.error(getErrorMessage(err, "删除同步管道失败"));
              }
            }}
          >
            <Button type="link" size="small" danger icon={<DeleteOutlined />} disabled={!isAdmin} />
          </Popconfirm>
        </Space>
      ),
    },
  ];

  const runColumns: ColumnsType<AssetSyncRun> = [
    { title: "管道名称", dataIndex: "pipeline_name", width: 210 },
    {
      title: "模式",
      dataIndex: "mode",
      width: 110,
      render: (m: string) => <Tag style={{ marginInlineEnd: 0 }}>{m}</Tag>,
    },
    {
      title: "状态",
      dataIndex: "status",
      width: 175,
      render: (st: string) => {
        const meta = RUN_STATUS_META[st] ?? { label: st, color: "default" };
        return (
          <Tag color={meta.color} style={{ marginInlineEnd: 0 }}>
            {meta.label}
          </Tag>
        );
      },
    },
    {
      title: "拉取 / 新增 / 更新 / 冲突拦截",
      key: "counts",
      width: 245,
      render: (_, r) => (
        <Space size={6} className="mono-text" style={{ fontSize: 12 }}>
          <span>拉取:{r.total_fetched}</span>
          <Tag color="success" style={{ marginInlineEnd: 0 }}>
            +{r.created_count}
          </Tag>
          <Tag color="processing" style={{ marginInlineEnd: 0 }}>
            ~{r.updated_count}
          </Tag>
          {r.conflict_count > 0 && (
            <Tag color="error" style={{ marginInlineEnd: 0 }}>
              拦截:{r.conflict_count}
            </Tag>
          )}
        </Space>
      ),
    },
    { title: "触发者", dataIndex: "triggered_by", width: 120 },
    {
      title: "开始时间",
      dataIndex: "started_at",
      width: 145,
      render: (dt: string) => (
        <span className="mono-text" style={{ fontSize: 12 }}>
          {dayjs(dt).format("MM-DD HH:mm:ss")}
        </span>
      ),
    },
    {
      title: "操作",
      key: "op",
      fixed: "right",
      width: 120,
      render: (_, r) => (
        <Button type="link" size="small" icon={<DiffOutlined />} onClick={() => setActiveRun(r)}>
          查看 Diff
        </Button>
      ),
    },
  ];

  const diffColumns: ColumnsType<AssetSyncDiffItem> = [
    {
      title: "变更动作",
      dataIndex: "action",
      width: 175,
      render: (act: AssetSyncDiffItem["action"]) => {
        const meta = DIFF_ACTION_META[act] ?? { label: act, color: "default" };
        return (
          <Tag color={meta.color} style={{ marginInlineEnd: 0 }}>
            {meta.label}
          </Tag>
        );
      },
    },
    {
      title: "CI ID",
      dataIndex: "ci_id",
      width: 140,
      render: (v: string) => <span className="mono-text">{v}</span>,
    },
    {
      title: "目标主机 / IP",
      key: "host",
      width: 210,
      render: (_, r) => (
        <Space direction="vertical" size={1}>
          <span className="mono-text" style={{ fontWeight: 600 }}>
            {String(r.after?.hostname ?? "-")}
          </span>
          <span className="mono-text" style={{ fontSize: 11.5, color: "#64748b" }}>
            {String(r.after?.ip ?? "-")}
          </span>
        </Space>
      ),
    },
    {
      title: "环境变化",
      key: "env",
      width: 145,
      render: (_, r) => (
        <Space size={4}>
          {r.before?.env_tag ? <EnvBadge env={String(r.before.env_tag) as EnvTag} /> : <Tag>NEW</Tag>}
          <span>→</span>
          <EnvBadge env={(String(r.after?.env_tag ?? "DEV") as EnvTag)} />
        </Space>
      ),
    },
    {
      title: "ETL 说明 / 安全拦截原因",
      dataIndex: "reason",
      width: 280,
    },
  ];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <Alert
        type="warning"
        showIcon
        icon={<SafetyCertificateOutlined />}
        message="资产桥梁安全红线：已纳管的 PRD 生产主机严禁被 BMC Discovery / Zabbix 外部脏数据自动降级为 DEV/TEST/UAT；涉及新建或变更 PRD 主机的提交仅限 admin 角色执行。"
      />

      <Card
        className="ops-card"
        title={`多源资产同步管道（${pipelines.length}）`}
        extra={
          <Space>
            <Button icon={<ReloadOutlined />} onClick={() => void loadAll()} loading={loading}>
              刷新
            </Button>
            <Button
              type="primary"
              icon={<PlusOutlined />}
              disabled={!isAdmin || sourceConnectors.length === 0}
              onClick={() => {
                setEditing(null);
                form.resetFields();
                form.setFieldsValue({
                  source_connector_id: sourceConnectors[0]?.id,
                  target_type: "local_hosts",
                  conflict_policy: "protect_prd_downgrade",
                  enabled: true,
                  field_mapping_json: JSON.stringify(
                    {
                      ci_id: "key",
                      hostname: "name",
                      ip: "ip_addr",
                      os_family: "os",
                      os_distro: "os_version",
                    },
                    null,
                    2,
                  ),
                  env_tag_rules_json: JSON.stringify(
                    [
                      { match_field: "hostname", regex: "(?i)prd|prod", env_tag: "PRD" },
                      { match_field: "hostname", regex: "(?i)uat", env_tag: "UAT" },
                      { match_field: "hostname", regex: "(?i)test|qa", env_tag: "TEST" },
                    ],
                    null,
                    2,
                  ),
                });
                setModalOpen(true);
              }}
            >
              新建同步管道
            </Button>
          </Space>
        }
      >
        <Table
          rowKey="id"
          columns={pipelineColumns}
          dataSource={pipelines}
          loading={loading}
          scroll={{ x: 1020 }}
          pagination={false}
        />
      </Card>

      <Card className="ops-card" title="同步运行历史与 Dry-Run 快照">
        <Table
          rowKey="id"
          columns={runColumns}
          dataSource={runs}
          loading={loading}
          scroll={{ x: 1080 }}
          pagination={{ pageSize: 8, showSizeChanger: false }}
        />
      </Card>

      <Card
        className="ops-card"
        size="small"
        title={
          <Space>
            <ApiOutlined style={{ color: "#0284c7" }} />
            <span>Discovery Push Ingest API（自研 Discovery / 外部探针标准推入接入指引）</span>
          </Space>
        }
        extra={
          sourceConnectors.length > 0 && (
            <Select
              size="small"
              style={{ width: 220 }}
              value={selectedPushConnector?.id}
              onChange={setPushConnectorId}
              options={sourceConnectors.map((c) => ({
                label: `${c.name} (${c.connector_type})`,
                value: c.id,
              }))}
            />
          )
        }
      >
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <Alert
            type="info"
            showIcon
            message="标准推入端点受 X-Discovery-Token (AES-256-GCM) 验签保护；推入资产默认生成 PREVIEW_READY 预览快照，与主动拉取共用同一套 ETL 清洗、主键去重与 PRD 防降级保护引擎。"
          />
          <div style={{ display: "flex", flexWrap: "wrap", gap: 12, alignItems: "center" }}>
            <Tag color="geekblue" style={{ marginInlineEnd: 0 }}>
              POST
            </Tag>
            <Text code className="mono-text">
              {pushIngestEndpoint}
            </Text>
            <Tag color="purple" style={{ marginInlineEnd: 0 }}>
              Header: X-Discovery-Token
            </Tag>
            <Button
              size="small"
              icon={<CopyOutlined />}
              onClick={() => {
                void navigator.clipboard?.writeText(pushCurlSample);
                message.success("已复制 Discovery Push Ingest curl 示例");
              }}
            >
              复制 curl 示例
            </Button>
          </div>
          <pre
            className="mono-text"
            style={{
              margin: 0,
              background: "#0f172a",
              color: "#e2e8f0",
              borderRadius: 8,
              padding: "10px 14px",
              fontSize: 12,
              overflowX: "auto",
            }}
          >
            {pushCurlSample}
          </pre>
        </div>
      </Card>

      {/* Pipeline Create/Edit Modal */}
      <Modal
        title={editing ? `编辑资产同步管道：${editing.name}` : "新建多源资产同步管道"}
        open={modalOpen}
        onCancel={() => setModalOpen(false)}
        onOk={() => void handleSavePipeline()}
        confirmLoading={submitting}
        okText="保存管道"
        cancelText="取消"
        width={680}
      >
        <Form form={form} layout="vertical">
          <Form.Item name="name" label="管道名称" rules={[{ required: true }]}>
            <Input placeholder="如 bmc-discovery-to-cmdb-sync" />
          </Form.Item>
          <Form.Item name="description" label="说明">
            <Input placeholder="描述数据源与同步范围" />
          </Form.Item>
          <Space style={{ width: "100%" }} size={12}>
            <Form.Item name="source_connector_id" label="数据源连接器" style={{ flex: 1 }} rules={[{ required: true }]}>
              <Select
                options={sourceConnectors.map((c) => ({
                  label: `${c.name} (${c.connector_type} · ${c.connection_mode})`,
                  value: c.id,
                }))}
              />
            </Form.Item>
            <Form.Item name="target_type" label="同步目标" style={{ flex: 1 }}>
              <Select
                options={[
                  { label: "平台主机库 (local_hosts)", value: "local_hosts" },
                  { label: "平台 + 外部 CMDB", value: "external_cmdb" },
                ]}
              />
            </Form.Item>
          </Space>
          <Space style={{ width: "100%" }} size={12}>
            <Form.Item name="target_connector_id" label="外部 CMDB 连接器（可选）" style={{ flex: 1 }}>
              <Select
                allowClear
                options={cmdbConnectors.map((c) => ({ label: c.name, value: c.id }))}
              />
            </Form.Item>
            <Form.Item name="conflict_policy" label="冲突处理策略" style={{ flex: 1 }}>
              <Select
                options={[
                  { label: "protect_prd_downgrade (强制 PRD 防降级)", value: "protect_prd_downgrade" },
                  { label: "overwrite_non_prd (覆盖非生产主机)", value: "overwrite_non_prd" },
                  { label: "skip_existing (跳过已有主机)", value: "skip_existing" },
                ]}
              />
            </Form.Item>
          </Space>
          <Form.Item name="field_mapping_json" label="字段映射 JSON（标准字段 <- 源路径）" rules={[{ required: true }]}>
            <Input.TextArea rows={5} className="mono-text" />
          </Form.Item>
          <Form.Item name="env_tag_rules_json" label="自动环境打标规则 JSON" rules={[{ required: true }]}>
            <Input.TextArea rows={4} className="mono-text" />
          </Form.Item>
          <Form.Item name="enabled" label="启用管道" valuePropName="checked">
            <Switch />
          </Form.Item>
        </Form>
      </Modal>

      {/* Visual Diff Audit Drawer */}
      <Drawer
        title={
          activeRun ? (
            <Space>
              <DiffOutlined />
              <span>资产同步 Diff 审核：{activeRun.pipeline_name}</span>
              <Tag color={RUN_STATUS_META[activeRun.status]?.color ?? "default"}>
                {RUN_STATUS_META[activeRun.status]?.label ?? activeRun.status}
              </Tag>
            </Space>
          ) : (
            "Diff 审核"
          )
        }
        open={Boolean(activeRun)}
        onClose={() => setActiveRun(null)}
        width={940}
      >
        {activeRun && (
          <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            <Row gutter={[12, 12]}>
              <Col span={6}>
                <Card size="small">
                  <Statistic title="源端拉取总数" value={activeRun.total_fetched} />
                </Card>
              </Col>
              <Col span={6}>
                <Card size="small">
                  <Statistic title="拟新增 (CREATE)" value={activeRun.created_count} valueStyle={{ color: "#16a34a" }} />
                </Card>
              </Col>
              <Col span={6}>
                <Card size="small">
                  <Statistic title="拟更新 (UPDATE)" value={activeRun.updated_count} valueStyle={{ color: "#2563eb" }} />
                </Card>
              </Col>
              <Col span={6}>
                <Card size="small">
                  <Statistic
                    title="PRD 保护拦截"
                    value={activeRun.conflict_count}
                    valueStyle={{ color: activeRun.conflict_count > 0 ? "#dc2626" : "#64748b" }}
                  />
                </Card>
              </Col>
            </Row>

            {activeRun.conflict_count > 0 && (
              <Alert
                type="error"
                showIcon
                icon={<WarningFilled />}
                message={`已自动阻断 ${activeRun.conflict_count} 条试图将 PRD 生产主机降级的外部脏数据`}
                description="上述 CONFLICT_PRD_DOWNGRADE 条目已写入高危审计日志（ASSET_SYNC_PRD_PROTECTED），提交落库时将自动跳过。"
              />
            )}

            {activeRunTouchesPrd && user?.role !== "admin" && activeRun.status === "PREVIEW_READY" && (
              <Alert
                type="warning"
                showIcon
                message="本次同步预览包含 PRD 生产主机的新增或变更，普通运维 (operator) 禁止提交，请由系统管理员 (admin) 审核提交。"
              />
            )}

            <Table
              rowKey={(r) => `${r.ci_id}-${r.action}`}
              columns={diffColumns}
              dataSource={activeRun.diff_snapshot}
              scroll={{ x: 860 }}
              pagination={false}
              size="small"
            />

            {activeRun.status === "PREVIEW_READY" && (
              <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
                <Tooltip
                  title={
                    activeRunTouchesPrd && !isAdmin
                      ? "涉及 PRD 主机变更仅限 admin 提交"
                      : "按上述安全 Diff 快照原子写入平台主机库"
                  }
                >
                  <Button
                    type="primary"
                    icon={<CheckCircleOutlined />}
                    disabled={!canOperate || (activeRunTouchesPrd && !isAdmin)}
                    loading={committingId === activeRun.id}
                    onClick={() => void handleCommitRun(activeRun)}
                  >
                    确认提交落库（自动跳过 PRD 降级冲突）
                  </Button>
                </Tooltip>
              </div>
            )}
          </div>
        )}
      </Drawer>
    </div>
  );
};
