import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  DeleteOutlined,
  DownloadOutlined,
  EyeOutlined,
  FieldTimeOutlined,
  FileDoneOutlined,
  PlayCircleOutlined,
  PlusOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  AutoComplete,
  Button,
  Card,
  Descriptions,
  Drawer,
  Form,
  Input,
  Modal,
  Popconfirm,
  Radio,
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Tag,
  Typography,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs from "dayjs";
import { getErrorMessage } from "../../api/client";
import {
  hostsApi,
  inspectionReportsApi,
  schedulesApi,
  scriptsApi,
  workflowsApi,
} from "../../api/endpoints";
import { EnvBadge } from "../../components/EnvBadge";
import { useAuth } from "../../contexts/AuthContext";
import type {
  Host,
  InspectionReport,
  ScheduledJob,
  ScriptAssetDetail,
  ScriptAssetSummary,
  WorkflowTemplate,
} from "../../types/api";

const { Text } = Typography;

const CRON_PRESETS = [
  { label: "每 5 分钟 (*/5 * * * *)", value: "*/5 * * * *" },
  { label: "每小时整点 (0 * * * *)", value: "0 * * * *" },
  { label: "每日早 8 点 (0 8 * * *)", value: "0 8 * * *" },
  { label: "每周一早 9 点 (0 9 * * 1)", value: "0 9 * * 1" },
];

export const SchedulesPage: React.FC = () => {
  const { canOperate } = useAuth();
  const { message } = App.useApp();

  const [schedules, setSchedules] = useState<ScheduledJob[]>([]);
  const [reports, setReports] = useState<InspectionReport[]>([]);
  const [hosts, setHosts] = useState<Host[]>([]);
  const [publishedScripts, setPublishedScripts] = useState<
    Array<{ asset: ScriptAssetSummary; versionId: string; versionLabel: string }>
  >([]);
  const [publishedWorkflows, setPublishedWorkflows] = useState<WorkflowTemplate[]>([]);
  const [loading, setLoading] = useState(false);

  const [createOpen, setCreateOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [triggeringId, setTriggeringId] = useState<string | null>(null);
  const [previewReport, setPreviewReport] = useState<InspectionReport | null>(null);
  const [form] = Form.useForm();
  const jobType = Form.useWatch("job_type", form) ?? "script";

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [sjList, repList, hRes, scList, wfList] = await Promise.all([
        schedulesApi.list(),
        inspectionReportsApi.list(),
        hostsApi.list({ page: 1, page_size: 100 }),
        scriptsApi.list(),
        workflowsApi.list(),
      ]);
      setSchedules(sjList);
      setReports(repList);
      setHosts(hRes.items);
      setPublishedWorkflows(wfList.filter((w) => w.status === "PUBLISHED"));

      const pubAssets = scList.filter((sc) => Boolean(sc.latest_published_version_id));
      const detailResults = await Promise.allSettled(pubAssets.map((sc) => scriptsApi.get(sc.id)));
      const pubList: Array<{ asset: ScriptAssetSummary; versionId: string; versionLabel: string }> = [];
      detailResults.forEach((res, idx) => {
        if (res.status === "fulfilled") {
          const sc = pubAssets[idx];
          const pubVer = res.value.versions.find((v) => v.status === "PUBLISHED");
          if (pubVer) {
            pubList.push({ asset: sc, versionId: pubVer.id, versionLabel: pubVer.version });
          }
        }
      });
      setPublishedScripts(pubList);
    } catch (err) {
      message.error(getErrorMessage(err, "加载定时巡检任务失败"));
    } finally {
      setLoading(false);
    }
  }, [message]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleCreate = async () => {
    try {
      const vals = await form.validateFields();
      setCreating(true);
      const created = await schedulesApi.create({
        name: String(vals.name).trim(),
        description: vals.description,
        job_type: vals.job_type,
        script_version_id: vals.job_type === "script" ? vals.script_version_id : null,
        workflow_template_id: vals.job_type === "workflow" ? vals.workflow_template_id : null,
        host_ids: vals.host_ids,
        cron_expr: String(vals.cron_expr).trim(),
        is_inspection: vals.is_inspection !== false,
        enabled: true,
      });
      message.success(`定时任务 ${created.name} 已创建`);
      setCreateOpen(false);
      await loadAll();
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "创建定时任务失败"));
    } finally {
      setCreating(false);
    }
  };

  const handleTrigger = async (row: ScheduledJob) => {
    setTriggeringId(row.id);
    try {
      const res = await schedulesApi.trigger(row.id, true);
      message.success(`任务触发完成（状态：${res.status}）`);
      if (res.report) {
        setPreviewReport(res.report);
      }
      await loadAll();
    } catch (err) {
      message.error(getErrorMessage(err, "手动触发定时任务失败"));
    } finally {
      setTriggeringId(null);
    }
  };

  const handleExport = async (rep: InspectionReport, format: "md" | "html") => {
    try {
      const blob = await inspectionReportsApi.exportReport(rep.id, format);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${rep.title.replace(/\s+/g, "_")}.${format}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      message.success(`已导出 .${format} 巡检报告`);
    } catch (err) {
      message.error(getErrorMessage(err, "导出报告失败"));
    }
  };

  const scheduleCols: ColumnsType<ScheduledJob> = [
    {
      title: "任务名称",
      key: "name",
      width: 210,
      render: (_, r) => (
        <div>
          <div style={{ fontWeight: 600 }}>{r.name}</div>
          <Text type="secondary" style={{ fontSize: 11.5 }}>
            {r.job_type === "script"
              ? `${r.script_name ?? "-"} (${r.script_version_label ?? ""})`
              : `DAG: ${r.workflow_name ?? "-"}`}
          </Text>
        </div>
      ),
    },
    {
      title: "目标环境 / 主机",
      key: "targets",
      width: 190,
      render: (_, r) => (
        <Space direction="vertical" size={2}>
          <EnvBadge env={r.target_env} compact />
          <Text type="secondary" style={{ fontSize: 11.5 }}>
            {r.host_names.join(", ") || `${r.host_ids.length} 台`}
          </Text>
        </Space>
      ),
    },
    {
      title: "Cron 表达式",
      dataIndex: "cron_expr",
      width: 130,
      render: (c: string) => <Tag className="mono-text">{c}</Tag>,
    },
    {
      title: "下次调度",
      dataIndex: "next_run_at",
      width: 145,
      render: (dt?: string | null) =>
        dt ? <span className="mono-text">{dayjs(dt).format("MM-DD HH:mm:ss")}</span> : <Text type="secondary">已暂停</Text>,
    },
    {
      title: "启用",
      dataIndex: "enabled",
      width: 85,
      render: (en: boolean, r) => (
        <Switch
          size="small"
          checked={en}
          disabled={!canOperate}
          onChange={async () => {
            try {
              await schedulesApi.toggle(r.id);
              await loadAll();
            } catch (err) {
              message.error(getErrorMessage(err, "切换定时任务状态失败"));
            }
          }}
        />
      ),
    },
    {
      title: "操作",
      key: "ops",
      width: 170,
      render: (_, r) => (
        <Space size={4}>
          <Button
            type="link"
            size="small"
            icon={<PlayCircleOutlined />}
            disabled={!canOperate}
            loading={triggeringId === r.id}
            onClick={() => void handleTrigger(r)}
          >
            立即触发
          </Button>
          <Popconfirm
            title={`确认删除定时任务 ${r.name}？`}
            okText="删除"
            cancelText="取消"
            disabled={!canOperate}
            onConfirm={async () => {
              try {
                await schedulesApi.remove(r.id);
                message.success("已删除定时任务");
                await loadAll();
              } catch (err) {
                message.error(getErrorMessage(err, "删除定时任务失败"));
              }
            }}
          >
            <Button type="link" size="small" danger icon={<DeleteOutlined />} disabled={!canOperate}>
              删除
            </Button>
          </Popconfirm>
        </Space>
      ),
    },
  ];

  const reportCols: ColumnsType<InspectionReport> = [
    { title: "巡检报告标题", dataIndex: "title", width: 240 },
    { title: "最高环境", dataIndex: "target_env", width: 95, render: (e) => <EnvBadge env={e} compact /> },
    {
      title: "健康评分",
      dataIndex: "health_score",
      width: 105,
      render: (score: number) => (
        <Tag color={score >= 90 ? "success" : score >= 60 ? "warning" : "error"} style={{ fontWeight: 700 }}>
          {score} 分
        </Tag>
      ),
    },
    {
      title: "通过 / 异常",
      key: "cnt",
      width: 120,
      render: (_, r) => (
        <span>
          <span style={{ color: "#16a34a", fontWeight: 600 }}>{r.healthy_hosts}</span> /{" "}
          <span style={{ color: r.unhealthy_hosts > 0 ? "#dc2626" : "#64748b", fontWeight: 600 }}>
            {r.unhealthy_hosts}
          </span>
          （共 {r.total_hosts} 台）
        </span>
      ),
    },
    {
      title: "生成时间",
      dataIndex: "created_at",
      width: 145,
      render: (dt: string) => <span className="mono-text">{dayjs(dt).format("MM-DD HH:mm:ss")}</span>,
    },
    {
      title: "预览与导出",
      key: "actions",
      width: 220,
      render: (_, r) => (
        <Space size={4}>
          <Button type="link" size="small" icon={<EyeOutlined />} onClick={() => setPreviewReport(r)}>
            预览
          </Button>
          <Button type="link" size="small" icon={<DownloadOutlined />} onClick={() => void handleExport(r, "md")}>
            .md
          </Button>
          <Button type="link" size="small" icon={<DownloadOutlined />} onClick={() => void handleExport(r, "html")}>
            .html
          </Button>
        </Space>
      ),
    },
  ];

  const publishedCountHint = useMemo(() => publishedScripts.length + publishedWorkflows.length, [publishedScripts, publishedWorkflows]);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <Alert
        type="info"
        showIcon
        icon={<SafetyCertificateOutlined />}
        message="定时巡检合规门禁：仅允许绑定已定稿 (PUBLISHED) 脚本或编排；若目标包含 PRD 生产主机，后端强制仅允许 read_only 只读作业，严防无人值守定时写变更。"
      />

      <Card
        className="ops-card"
        extra={
          <Space>
            <Button icon={<ReloadOutlined />} size="small" loading={loading} onClick={() => void loadAll()}>
              刷新
            </Button>
            <Button
              type="primary"
              icon={<PlusOutlined />}
              disabled={!canOperate}
              onClick={() => {
                form.resetFields();
                form.setFieldsValue({ job_type: "script", cron_expr: "0 8 * * *", is_inspection: true });
                setCreateOpen(true);
              }}
            >
              新建定时巡检
            </Button>
          </Space>
        }
      >
        <Tabs
          items={[
            {
              key: "jobs",
              label: (
                <Space>
                  <FieldTimeOutlined />
                  <span>定时调度任务（{schedules.length}）</span>
                </Space>
              ),
              children: (
                <Table
                  rowKey="id"
                  columns={scheduleCols}
                  dataSource={schedules}
                  loading={loading}
                  scroll={{ x: 930 }}
                  pagination={{ pageSize: 10 }}
                  size="small"
                />
              ),
            },
            {
              key: "reports",
              label: (
                <Space>
                  <FileDoneOutlined />
                  <span>自动化巡检日报（{reports.length}）</span>
                </Space>
              ),
              children: (
                <Table
                  rowKey="id"
                  columns={reportCols}
                  dataSource={reports}
                  loading={loading}
                  scroll={{ x: 930 }}
                  pagination={{ pageSize: 10 }}
                  size="small"
                />
              ),
            },
          ]}
        />
      </Card>

      <Modal
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={() => void handleCreate()}
        confirmLoading={creating}
        title="新建定时巡检任务（仅限已定稿资产）"
        width={620}
      >
        {publishedCountHint === 0 && (
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 12 }}
            message="当前尚无已定稿 (PUBLISHED) 脚本或编排，请先在脚本工作台完成审批与非生产实测定稿。"
          />
        )}
        <Form form={form} layout="vertical">
          <Form.Item name="name" label="任务名称" rules={[{ required: true, message: "请输入任务名称" }]}>
            <Input placeholder="例如：每日早 8 点全网主机健康巡检" />
          </Form.Item>
          <Form.Item name="description" label="描述">
            <Input placeholder="可选任务说明" />
          </Form.Item>
          <Form.Item name="job_type" label="作业类型">
            <Radio.Group
              options={[
                { label: "已定稿脚本", value: "script" },
                { label: "已定稿 DAG 编排", value: "workflow" },
              ]}
            />
          </Form.Item>
          {jobType === "script" ? (
            <Form.Item
              name="script_version_id"
              label="选择已定稿脚本版本（PRD 目标仅可选 read_only）"
              rules={[{ required: true, message: "请选择脚本版本" }]}
            >
              <Select
                placeholder="选择 PUBLISHED 脚本版本"
                options={publishedScripts.map((s) => ({
                  label: `${s.asset.name} (${s.versionLabel}) [${s.asset.access_mode === "read_only" ? "只读" : "写变更"}]`,
                  value: s.versionId,
                }))}
              />
            </Form.Item>
          ) : (
            <Form.Item
              name="workflow_template_id"
              label="选择已定稿 DAG 编排"
              rules={[{ required: true, message: "请选择 DAG 编排" }]}
            >
              <Select
                placeholder="选择 PUBLISHED 编排"
                options={publishedWorkflows.map((w) => ({
                  label: `${w.name} (${w.version})`,
                  value: w.id,
                }))}
              />
            </Form.Item>
          )}
          <Form.Item name="host_ids" label="目标主机" rules={[{ required: true, message: "请选择目标主机" }]}>
            <Select
              mode="multiple"
              placeholder="选择要巡检的主机"
              options={hosts.map((h) => ({
                label: `${h.hostname} (${h.env_tag}) - ${h.ip}`,
                value: h.id,
              }))}
            />
          </Form.Item>
          <Form.Item name="cron_expr" label="5 段 Cron 表达式（分 时 日 月 周）" rules={[{ required: true }]}>
            <AutoComplete
              options={CRON_PRESETS}
              placeholder="选择预设或输入 5 段 Cron（如 0 8 * * *）"
            />
          </Form.Item>
          <Form.Item name="is_inspection" label="自动生成健康巡检日报" valuePropName="checked">
            <Switch checkedChildren="生成报告" unCheckedChildren="仅执行" />
          </Form.Item>
        </Form>
      </Modal>

      <Drawer
        open={Boolean(previewReport)}
        onClose={() => setPreviewReport(null)}
        width={720}
        title={previewReport?.title ?? "系统健康巡检报告"}
        extra={
          previewReport && (
            <Space>
              <Button size="small" icon={<DownloadOutlined />} onClick={() => void handleExport(previewReport, "md")}>
                导出 Markdown
              </Button>
              <Button
                size="small"
                type="primary"
                icon={<DownloadOutlined />}
                onClick={() => void handleExport(previewReport, "html")}
              >
                导出 HTML 报表
              </Button>
            </Space>
          )
        }
      >
        {previewReport && (
          <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            <Descriptions bordered size="small" column={2}>
              <Descriptions.Item label="健康综合评分">
                <Tag color={previewReport.health_score >= 90 ? "success" : "warning"} style={{ fontSize: 14, fontWeight: 700 }}>
                  {previewReport.health_score} / 100
                </Tag>
              </Descriptions.Item>
              <Descriptions.Item label="目标最高环境">
                <EnvBadge env={previewReport.target_env} />
              </Descriptions.Item>
              <Descriptions.Item label="通过 / 总计">
                {previewReport.healthy_hosts} / {previewReport.total_hosts} 台
              </Descriptions.Item>
              <Descriptions.Item label="异常主机数">{previewReport.unhealthy_hosts} 台</Descriptions.Item>
            </Descriptions>

            <Table
              rowKey="host_id"
              size="small"
              pagination={false}
              dataSource={previewReport.host_items}
              columns={[
                { title: "主机", dataIndex: "hostname" },
                { title: "环境", dataIndex: "env_tag", render: (e) => <EnvBadge env={e} compact /> },
                {
                  title: "状态",
                  dataIndex: "status",
                  render: (s: string) => <Tag color={s === "SUCCESS" ? "success" : "error"}>{s}</Tag>,
                },
                { title: "退出码", dataIndex: "exit_code" },
                {
                  title: "输出摘要",
                  dataIndex: "excerpt",
                  render: (txt: string) => (
                    <span className="mono-text" style={{ fontSize: 11.5 }}>
                      {txt}
                    </span>
                  ),
                },
              ]}
            />
          </div>
        )}
      </Drawer>
    </div>
  );
};
