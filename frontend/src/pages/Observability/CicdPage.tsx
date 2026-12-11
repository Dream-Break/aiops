import React, { useCallback, useEffect, useState } from "react";
import { ExportOutlined, PlayCircleOutlined, ReloadOutlined, RocketOutlined } from "@ant-design/icons";
import { Alert, App, Button, Card, Form, Input, Modal, Select, Space, Table, Tag, Tooltip, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs from "dayjs";
import { getErrorMessage } from "../../api/client";
import { observabilityApi } from "../../api/endpoints";
import { useAuth } from "../../contexts/AuthContext";
import type { CicdOverviewResponse } from "../../types/api";
import { ModeBadge } from "../Integrations/MCPConnectorsTab";

const { Text } = Typography;

type PipelineRow = CicdOverviewResponse["pipelines"][number];

const STATUS_COLOR: Record<string, string> = {
  SUCCESS: "success",
  FAILED: "error",
  RUNNING: "processing",
  PENDING: "default",
  UNSTABLE: "warning",
  QUEUED: "processing",
};

export const CicdPage: React.FC = () => {
  const { canOperate } = useAuth();
  const { message, notification } = App.useApp();

  const [data, setData] = useState<CicdOverviewResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [providerFilter, setProviderFilter] = useState<string | undefined>(undefined);

  const [triggerOpen, setTriggerOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [form] = Form.useForm();
  const watchedTargetKey: string = Form.useWatch("target_key", form) ?? "";

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      setData(await observabilityApi.listCicdPipelines());
    } catch (err) {
      message.error(getErrorMessage(err, "加载 CI/CD 交付看板失败"));
    } finally {
      setLoading(false);
    }
  }, [message]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const rows = (data?.pipelines ?? []).filter((p) => !providerFilter || p.provider === providerFilter);

  const selectedTarget = (data?.targets ?? []).find(
    (t) => `${t.connector_id}::${t.target}` === watchedTargetKey,
  );

  const handleTrigger = async () => {
    try {
      const vals = await form.validateFields();
      const [cid, target] = String(vals.target_key).split("::");
      let params: Record<string, unknown> = {};
      if (vals.params_json?.trim()) {
        try {
          params = JSON.parse(vals.params_json);
        } catch {
          message.error("构建参数必须为合法 JSON");
          return;
        }
      }
      setSubmitting(true);
      const res = await observabilityApi.triggerCicd({
        connector_id: cid,
        target,
        ref: vals.ref?.trim() || "main",
        parameters: params,
      });
      notification.success({
        message: "CI/CD 构建/流水线触发成功",
        description: `已通过 ${res.tool_id} (${res.connection_mode}) 触发并写入安全审计日志`,
      });
      setTriggerOpen(false);
      await loadData();
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "触发 CI/CD 失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const columns: ColumnsType<PipelineRow> = [
    {
      title: "平台 / 连接器",
      key: "provider",
      width: 215,
      render: (_, r) => (
        <Space direction="vertical" size={2}>
          <Space size={6}>
            <Tag color={r.provider === "gitlab" ? "orange" : "geekblue"} style={{ marginInlineEnd: 0 }}>
              {r.provider.toUpperCase()}
            </Tag>
            <span style={{ fontWeight: 500 }}>{r.connector_name}</span>
          </Space>
          <ModeBadge mode={r.connection_mode} />
        </Space>
      ),
    },
    {
      title: "项目 / Job 名称",
      dataIndex: "name",
      width: 240,
      render: (n: string) => (
        <Text strong ellipsis={{ tooltip: n }} className="mono-text" style={{ maxWidth: 220 }}>
          {n}
        </Text>
      ),
    },
    {
      title: "分支 / Run ID",
      key: "ref",
      width: 175,
      render: (_, r) => (
        <Space size={6}>
          <Tag className="mono-text" style={{ marginInlineEnd: 0 }}>
            {r.ref}
          </Tag>
          <span className="mono-text" style={{ fontSize: 12 }}>
            #{String(r.run_id || "-").replace(/^#+/, "")}
          </span>
        </Space>
      ),
    },
    {
      title: "执行状态",
      dataIndex: "status",
      width: 115,
      render: (st: string) => (
        <Tag color={STATUS_COLOR[st] ?? "default"} style={{ marginInlineEnd: 0 }}>
          {st}
        </Tag>
      ),
    },
    {
      title: "耗时",
      dataIndex: "duration_sec",
      width: 90,
      render: (sec?: number | null) => <span className="mono-text">{sec != null ? `${sec}s` : "-"}</span>,
    },
    {
      title: "触发时间",
      dataIndex: "created_at",
      width: 145,
      render: (dt?: string | null) => (
        <span className="mono-text" style={{ fontSize: 12 }}>
          {dt ? dayjs(dt).format("MM-DD HH:mm:ss") : "-"}
        </span>
      ),
    },
    {
      title: "操作",
      key: "op",
      fixed: "right",
      width: 170,
      render: (_, r) => (
        <Space size={4}>
          <Tooltip title={canOperate ? "受控触发新构建并写审计" : "仅 admin / operator 可触发"}>
            <Button
              type="link"
              size="small"
              icon={<PlayCircleOutlined />}
              disabled={!canOperate}
              onClick={() => {
                form.resetFields();
                form.setFieldsValue({
                  target_key: `${r.connector_id}::${r.target}`,
                  ref: r.ref === "job" ? "main" : r.ref,
                  params_json: "{}",
                });
                setTriggerOpen(true);
              }}
            >
              触发
            </Button>
          </Tooltip>
          {r.web_url && (
            <Button
              type="link"
              size="small"
              icon={<ExportOutlined />}
              href={r.web_url}
              target="_blank"
              rel="noopener noreferrer"
            >
              原系统
            </Button>
          )}
        </Space>
      ),
    },
  ];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <Alert
        type="info"
        showIcon
        message="统一 CI/CD 交付聚合看板：聚合 GitLab 流水线与 Jenkins 构建状态；所有触发操作均经由 MCPToolRegistry WRITE 级 RBAC 校验并写入审计日志。"
      />

      <Card
        className="ops-card"
        size="small"
        title={
          <Space>
            <RocketOutlined style={{ color: "#2563eb" }} />
            <span>已接入 CI/CD 系统（{data?.connectors.length ?? 0}）</span>
          </Space>
        }
        extra={
          <Space>
            <Select
              allowClear
              placeholder="筛选平台"
              style={{ width: 130 }}
              value={providerFilter}
              onChange={setProviderFilter}
              options={[
                { label: "GitLab", value: "gitlab" },
                { label: "Jenkins", value: "jenkins" },
              ]}
            />
            <Button icon={<ReloadOutlined />} onClick={() => void loadData()} loading={loading}>
              刷新
            </Button>
            <Button
              type="primary"
              icon={<PlayCircleOutlined />}
              disabled={!canOperate || (data?.targets.length ?? 0) === 0}
              onClick={() => {
                const first = data?.targets[0];
                form.resetFields();
                form.setFieldsValue({
                  target_key: first ? `${first.connector_id}::${first.target}` : undefined,
                  ref: first?.default_ref || "main",
                  params_json: "{}",
                });
                setTriggerOpen(true);
              }}
            >
              触发流水线 / 构建
            </Button>
          </Space>
        }
      >
        <Space wrap size={12} style={{ marginBottom: 14 }}>
          {(data?.connectors ?? []).map((c) => (
            <Card key={c.id} size="small" style={{ minWidth: 260, background: "#f8fafc" }}>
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

        <Table
          rowKey="uid"
          columns={columns}
          dataSource={rows}
          loading={loading}
          scroll={{ x: 1120 }}
          pagination={{ pageSize: 10, showSizeChanger: false }}
        />
      </Card>

      <Modal
        title="受控触发 CI/CD 流水线 / 构建"
        open={triggerOpen}
        onCancel={() => setTriggerOpen(false)}
        onOk={() => void handleTrigger()}
        confirmLoading={submitting}
        okText="确认触发（写入审计）"
        cancelText="取消"
      >
        <Form form={form} layout="vertical">
          <Form.Item name="target_key" label="目标项目 / Jenkins Job" rules={[{ required: true }]}>
            <Select
              options={(data?.targets ?? []).map((t) => ({
                label: `[${t.connector_type.toUpperCase()}] ${t.connector_name} · ${t.label}`,
                value: `${t.connector_id}::${t.target}`,
              }))}
            />
          </Form.Item>
          {selectedTarget?.connector_type === "gitlab" && (
            <Form.Item name="ref" label="Git 分支 / Tag" rules={[{ required: true }]}>
              <Input placeholder="main" />
            </Form.Item>
          )}
          <Form.Item name="params_json" label="构建参数 / Variables JSON">
            <Input.TextArea rows={3} className="mono-text" />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
};
