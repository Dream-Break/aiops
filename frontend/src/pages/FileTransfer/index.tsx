import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  CloudDownloadOutlined,
  CloudUploadOutlined,
  EyeOutlined,
  InboxOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  WarningFilled,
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
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Tag,
  Typography,
  Upload,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import type { UploadFile } from "antd/es/upload";
import dayjs from "dayjs";
import { getErrorMessage } from "../../api/client";
import { fileTransferApi, hostsApi, itsmApi } from "../../api/endpoints";
import { EnvBadge } from "../../components/EnvBadge";
import { useAuth } from "../../contexts/AuthContext";
import type { FileTransferJob, Host, MockITSMTicket } from "../../types/api";

const { Text } = Typography;

const STATUS_TAG: Record<string, string> = {
  SUCCESS: "success",
  PARTIAL_FAILED: "warning",
  FAILED: "error",
  BLOCKED: "error",
  RUNNING: "processing",
  PENDING: "default",
};

export const FileTransferPage: React.FC = () => {
  const { canOperate } = useAuth();
  const { message } = App.useApp();

  const [hosts, setHosts] = useState<Host[]>([]);
  const [tickets, setTickets] = useState<MockITSMTicket[]>([]);
  const [jobs, setJobs] = useState<FileTransferJob[]>([]);
  const [loading, setLoading] = useState(false);

  const [fileList, setFileList] = useState<UploadFile[]>([]);
  const [distSubmitting, setDistSubmitting] = useState(false);
  const [fetchSubmitting, setFetchSubmitting] = useState(false);
  const [detailJob, setDetailJob] = useState<FileTransferJob | null>(null);

  const [distForm] = Form.useForm();
  const [fetchForm] = Form.useForm();
  const selectedHostIds: string[] = Form.useWatch("host_ids", distForm) ?? [];

  const linuxHosts = useMemo(
    () => hosts.filter((h) => h.os_family === "linux" && h.credential_id),
    [hosts],
  );
  const hasPrdTarget = useMemo(
    () => selectedHostIds.some((id) => linuxHosts.find((h) => h.id === id)?.env_tag === "PRD"),
    [selectedHostIds, linuxHosts],
  );

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [hRes, tkList, jobList] = await Promise.all([
        hostsApi.list({ page: 1, page_size: 100 }),
        itsmApi.listMockTickets(),
        fileTransferApi.list(),
      ]);
      setHosts(hRes.items);
      setTickets(tkList);
      setJobs(jobList);
    } catch (err) {
      message.error(getErrorMessage(err, "加载文件分发记录失败"));
    } finally {
      setLoading(false);
    }
  }, [message]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleDistribute = async () => {
    try {
      const vals = await distForm.validateFields();
      const rawFile = fileList[0]?.originFileObj ?? (fileList[0] as unknown as File | undefined);
      if (!rawFile) {
        message.warning("请先选择要分发的本地文件（上限 20MB）");
        return;
      }
      if (rawFile.size > 20 * 1024 * 1024) {
        message.error("文件大小超过 20MB 硬上限");
        return;
      }
      const fd = new FormData();
      fd.append("file", rawFile);
      fd.append("host_ids", JSON.stringify(vals.host_ids));
      fd.append("remote_path", String(vals.remote_path).trim());
      fd.append("file_mode", String(vals.file_mode || "0644").trim());
      fd.append("backup_if_exists", String(vals.backup_if_exists !== false));
      if (vals.itsm_ticket_id) {
        fd.append("itsm_ticket_id", String(vals.itsm_ticket_id).trim());
      }

      setDistSubmitting(true);
      const job = await fileTransferApi.distribute(fd);
      message.success(`批量文件分发完成：${job.status}（SHA-256: ${job.file_sha256.slice(0, 12)}...）`);
      setFileList([]);
      setDetailJob(job);
      await loadAll();
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "SFTP 批量分发失败"));
    } finally {
      setDistSubmitting(false);
    }
  };

  const handleFetch = async () => {
    try {
      const vals = await fetchForm.validateFields();
      setFetchSubmitting(true);
      const { blob, filename, sha256 } = await fileTransferApi.fetchFile(
        vals.host_id,
        String(vals.remote_path).trim(),
      );
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      message.success(`文件拉取成功：${filename}（SHA-256: ${sha256.slice(0, 12)}...）`);
      await loadAll();
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "SFTP 文件拉取失败"));
    } finally {
      setFetchSubmitting(false);
    }
  };

  const jobColumns: ColumnsType<FileTransferJob> = [
    {
      title: "类型",
      dataIndex: "transfer_type",
      width: 95,
      render: (t: string) =>
        t === "DISTRIBUTE" ? <Tag color="blue">批量分发</Tag> : <Tag color="cyan">安全拉取</Tag>,
    },
    {
      title: "文件名 / 远端路径",
      key: "path",
      width: 260,
      render: (_, r) => (
        <div>
          <div style={{ fontWeight: 600 }}>{r.filename}</div>
          <Text type="secondary" className="mono-text" style={{ fontSize: 11.5 }}>
            {r.remote_path}
          </Text>
        </div>
      ),
    },
    {
      title: "最高环境",
      dataIndex: "target_env",
      width: 95,
      render: (env) => <EnvBadge env={env} compact />,
    },
    {
      title: "SHA-256 / 体积",
      key: "sha",
      width: 170,
      render: (_, r) => (
        <div>
          <div className="mono-text" style={{ fontSize: 11.5 }}>
            {r.file_sha256 ? `${r.file_sha256.slice(0, 14)}...` : "-"}
          </div>
          <Text type="secondary" style={{ fontSize: 11 }}>
            {(r.file_size_bytes / 1024).toFixed(1)} KB {r.file_mode ? `· ${r.file_mode}` : ""}
          </Text>
        </div>
      ),
    },
    {
      title: "状态",
      dataIndex: "status",
      width: 110,
      render: (s: string) => <Tag color={STATUS_TAG[s] ?? "default"}>{s}</Tag>,
    },
    {
      title: "时间",
      dataIndex: "created_at",
      width: 135,
      render: (dt: string) => <span className="mono-text">{dayjs(dt).format("MM-DD HH:mm:ss")}</span>,
    },
    {
      title: "详情",
      key: "detail",
      width: 90,
      render: (_, r) => (
        <Button type="link" size="small" icon={<EyeOutlined />} onClick={() => setDetailJob(r)}>
          明细
        </Button>
      ),
    },
  ];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <Alert
        type="info"
        showIcon
        icon={<SafetyCertificateOutlined />}
        message="受控 SFTP 文件传输中心：分发至 PRD 主机强制校验 ITSM 变更窗口门禁并支持覆盖前自动备份；文件拉取物理封禁 /etc/shadow、.ssh/*、*.pem、*.key 等高敏路径。"
      />

      <Card className="ops-card">
        <Tabs
          items={[
            {
              key: "distribute",
              label: (
                <Space>
                  <CloudUploadOutlined />
                  <span>批量文件分发 (SFTP)</span>
                </Space>
              ),
              children: (
                <Form
                  form={distForm}
                  layout="vertical"
                  initialValues={{ file_mode: "0644", backup_if_exists: true }}
                >
                  <Form.Item label="选择本地文件（硬上限 20MB）" required>
                    <Upload.Dragger
                      maxCount={1}
                      fileList={fileList}
                      beforeUpload={(file) => {
                        setFileList([
                          {
                            uid: file.uid,
                            name: file.name,
                            size: file.size,
                            type: file.type,
                            status: "done",
                            originFileObj: file,
                          },
                        ]);
                        return false;
                      }}
                      onRemove={() => setFileList([])}
                    >
                      <p className="ant-upload-drag-icon">
                        <InboxOutlined />
                      </p>
                      <p className="ant-upload-text">点击或拖拽配置/脚本/补丁包至此（单文件 ≤ 20MB）</p>
                    </Upload.Dragger>
                  </Form.Item>

                  <Form.Item
                    name="host_ids"
                    label="目标 Linux 主机（支持多机并发与 SHA-256 校验）"
                    rules={[{ required: true, message: "请选择目标主机" }]}
                  >
                    <Select
                      mode="multiple"
                      placeholder="选择一台或多台已绑定凭证的 Linux 主机"
                      options={linuxHosts.map((h) => ({
                        label: `${h.hostname} (${h.env_tag}) - ${h.ip}`,
                        value: h.id,
                      }))}
                    />
                  </Form.Item>

                  {hasPrdTarget && (
                    <Alert
                      type="error"
                      showIcon
                      icon={<WarningFilled />}
                      style={{ marginBottom: 14 }}
                      message="目标包含 PRD 生产主机：必须填写已审批窗口期内的 ITSM 变更单号方可通过门禁放行！"
                    />
                  )}

                  <Space wrap size={16} style={{ width: "100%" }}>
                    <Form.Item
                      name="remote_path"
                      label="远端绝对路径（拒绝 .. 穿越）"
                      rules={[{ required: true, message: "请输入远端目标绝对路径" }]}
                      style={{ minWidth: 320 }}
                    >
                      <Input placeholder="/tmp/app-config.yaml" className="mono-text" />
                    </Form.Item>
                    <Form.Item
                      name="file_mode"
                      label="权限掩码"
                      rules={[{ pattern: /^0?[0-7]{3}$/, message: "需为 3 位八进制如 0644" }]}
                      style={{ width: 130 }}
                    >
                      <Input placeholder="0644" className="mono-text" />
                    </Form.Item>
                    <Form.Item name="backup_if_exists" label="覆盖前自动备份" valuePropName="checked">
                      <Switch checkedChildren="自动备份" unCheckedChildren="直接覆盖" />
                    </Form.Item>
                    {hasPrdTarget && (
                      <Form.Item
                        name="itsm_ticket_id"
                        label="ITSM 变更单号 (PRD 必填)"
                        rules={[{ required: true, message: "PRD 分发必须关联已审批变更单" }]}
                        style={{ minWidth: 280 }}
                      >
                        <AutoComplete
                          allowClear
                          placeholder="选择演练变更单或直接输入真实 ITSM 变更单号"
                          options={tickets.map((t) => ({
                            label: `${t.ticket_no} (${t.status})`,
                            value: t.ticket_no,
                          }))}
                          filterOption={(inputValue, option) =>
                            String(option?.label ?? option?.value ?? "")
                              .toLowerCase()
                              .includes(inputValue.toLowerCase())
                          }
                        />
                      </Form.Item>
                    )}
                  </Space>

                  <Button
                    type="primary"
                    icon={<CloudUploadOutlined />}
                    disabled={!canOperate}
                    loading={distSubmitting}
                    onClick={() => void handleDistribute()}
                  >
                    发起受控批量分发
                  </Button>
                </Form>
              ),
            },
            {
              key: "fetch",
              label: (
                <Space>
                  <CloudDownloadOutlined />
                  <span>单机日志 / 配置安全拉取</span>
                </Space>
              ),
              children: (
                <Form form={fetchForm} layout="vertical" style={{ maxWidth: 640 }}>
                  <Form.Item
                    name="host_id"
                    label="源主机"
                    rules={[{ required: true, message: "请选择源主机" }]}
                  >
                    <Select
                      placeholder="选择 Linux 主机"
                      options={linuxHosts.map((h) => ({
                        label: `${h.hostname} (${h.env_tag}) - ${h.ip}`,
                        value: h.id,
                      }))}
                    />
                  </Form.Item>
                  <Form.Item
                    name="remote_path"
                    label="远端文件路径（≤ 20MB，高敏路径物理封禁）"
                    rules={[{ required: true, message: "请输入远端文件路径" }]}
                  >
                    <Input placeholder="/var/log/syslog 或 /tmp/demo.log" className="mono-text" />
                  </Form.Item>
                  <Button
                    type="primary"
                    icon={<CloudDownloadOutlined />}
                    disabled={!canOperate}
                    loading={fetchSubmitting}
                    onClick={() => void handleFetch()}
                  >
                    安全拉取下载
                  </Button>
                </Form>
              ),
            },
          ]}
        />
      </Card>

      <Card
        className="ops-card"
        title="文件传输与安全审计流水"
        extra={
          <Button icon={<ReloadOutlined />} size="small" loading={loading} onClick={() => void loadAll()}>
            刷新
          </Button>
        }
      >
        <Table
          rowKey="id"
          columns={jobColumns}
          dataSource={jobs}
          loading={loading}
          scroll={{ x: 960 }}
          pagination={{ pageSize: 10 }}
          size="small"
        />
      </Card>

      <Drawer
        open={Boolean(detailJob)}
        onClose={() => setDetailJob(null)}
        width={620}
        title="文件传输任务明细"
      >
        {detailJob && (
          <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            <Descriptions bordered size="small" column={2}>
              <Descriptions.Item label="任务类型">{detailJob.transfer_type}</Descriptions.Item>
              <Descriptions.Item label="状态">
                <Tag color={STATUS_TAG[detailJob.status] ?? "default"}>{detailJob.status}</Tag>
              </Descriptions.Item>
              <Descriptions.Item label="文件名">{detailJob.filename}</Descriptions.Item>
              <Descriptions.Item label="远端路径">{detailJob.remote_path}</Descriptions.Item>
              <Descriptions.Item label="SHA-256" span={2}>
                <span className="mono-text" style={{ fontSize: 12 }}>
                  {detailJob.file_sha256}
                </span>
              </Descriptions.Item>
              {detailJob.itsm_ticket_id && (
                <Descriptions.Item label="ITSM 变更单" span={2}>
                  {detailJob.itsm_ticket_id}
                </Descriptions.Item>
              )}
            </Descriptions>

            <Table
              rowKey="id"
              size="small"
              pagination={false}
              dataSource={detailJob.host_tasks}
              columns={[
                { title: "主机", dataIndex: "host_hostname" },
                { title: "环境", dataIndex: "host_env_tag", render: (e) => <EnvBadge env={e} compact /> },
                {
                  title: "状态",
                  dataIndex: "status",
                  render: (s: string) => <Tag color={STATUS_TAG[s] ?? "default"}>{s}</Tag>,
                },
                {
                  title: "远端校验 / 备份",
                  key: "info",
                  render: (_, t) => (
                    <div style={{ fontSize: 11.5 }} className="mono-text">
                      <div>SHA: {t.remote_sha256 ? `${t.remote_sha256.slice(0, 12)}...` : "-"}</div>
                      {t.backup_path && <div style={{ color: "#2563eb" }}>备份: {t.backup_path}</div>}
                      {t.error_message && <div style={{ color: "#dc2626" }}>{t.error_message}</div>}
                    </div>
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
