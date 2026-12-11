import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircleOutlined,
  CloseCircleOutlined,
  CodeOutlined,
  DownloadOutlined,
  PlayCircleOutlined,
  ReloadOutlined,
  RobotOutlined,
  SafetyCertificateOutlined,
  SearchOutlined,
  StopOutlined,
  WarningFilled,
} from "@ant-design/icons";
import {
  Alert,
  App,
  AutoComplete,
  Badge,
  Button,
  Card,
  Checkbox,
  Drawer,
  Form,
  Input,
  InputNumber,
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs from "dayjs";
import { useSearchParams } from "react-router-dom";
import { getErrorMessage } from "../../api/client";
import { aiApi, executionsApi, hostsApi, itsmApi, knowledgeApi, scriptsApi } from "../../api/endpoints";
import { EnvBadge } from "../../components/EnvBadge";
import { ScriptStatusBadge } from "../../components/ScriptStatusBadge";
import { useAuth } from "../../contexts/AuthContext";
import type {
  ChangeGateVerifyResponse,
  EnvTag,
  ExecutionFailureAnalysis,
  ExecutionHostTask,
  ExecutionStatus,
  Host,
  JobExecution,
  MockITSMTicket,
  ScriptAssetDetail,
  ScriptAssetSummary,
  ScriptVersion,
} from "../../types/api";

const { Text } = Typography;

const MAX_TERMINAL_LINES = 5000;

const ANSI_FG_COLORS: Record<number, string> = {
  30: "#64748b",
  31: "#f87171",
  32: "#4ade80",
  33: "#facc15",
  34: "#60a5fa",
  35: "#c084fc",
  36: "#22d3ee",
  37: "#f1f5f9",
  90: "#94a3b8",
  91: "#fca5a5",
  92: "#86efac",
  93: "#fde047",
  94: "#93c5fd",
  95: "#d8b4fe",
  96: "#67e8f9",
  97: "#ffffff",
};

function renderAnsiLine(raw: string): React.ReactNode {
  // eslint-disable-next-line no-control-regex
  const cleaned = raw.replace(/\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g, "").replace(/\x1b\[[0-9;?]*[A-LN-Za-z~]/g, "");
  // eslint-disable-next-line no-control-regex
  const parts = cleaned.split(/(\x1b\[[0-9;]*m)/g);
  if (parts.length === 1) return cleaned;
  let color: string | undefined;
  let bold = false;
  return parts.map((seg, i) => {
    if (!seg) return null;
    if (seg.startsWith("\x1b[") && seg.endsWith("m")) {
      const codes = seg
        .slice(2, -1)
        .split(";")
        .map((c) => Number(c || 0));
      for (const code of codes) {
        if (code === 0) {
          color = undefined;
          bold = false;
        } else if (code === 1) {
          bold = true;
        } else if (code === 22) {
          bold = false;
        } else if (code === 39) {
          color = undefined;
        } else if (ANSI_FG_COLORS[code]) {
          color = ANSI_FG_COLORS[code];
        }
      }
      return null;
    }
    if (!color && !bold) return <React.Fragment key={i}>{seg}</React.Fragment>;
    return (
      <span key={i} style={{ color, fontWeight: bold ? 700 : undefined }}>
        {seg}
      </span>
    );
  });
}

const EXEC_STATUS_META: Record<ExecutionStatus, { label: string; color: string }> = {
  PENDING: { label: "排队中", color: "default" },
  WAITING_APPROVAL: { label: "待人工确认", color: "gold" },
  RUNNING: { label: "执行中", color: "processing" },
  SUCCESS: { label: "成功", color: "success" },
  FAILED: { label: "失败", color: "error" },
  BLOCKED: { label: "高危阻断", color: "magenta" },
  CANCELLED: { label: "已取消", color: "default" },
};

interface TerminalLine {
  stream: "stdout" | "stderr" | "system";
  line: string;
  ts?: string;
}

export const ExecutionsPage: React.FC = () => {
  const { user, canOperate } = useAuth();
  const canApprove = user?.role === "admin" || user?.role === "reviewer";
  const { message, notification } = App.useApp();
  const [searchParams, setSearchParams] = useSearchParams();

  const [executions, setExecutions] = useState<JobExecution[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [statusFilter, setStatusFilter] = useState<ExecutionStatus | undefined>(undefined);
  const [envFilter, setEnvFilter] = useState<EnvTag | undefined>(undefined);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(15);

  // Launch drawer state
  const [launchOpen, setLaunchOpen] = useState(false);
  const [scripts, setScripts] = useState<ScriptAssetSummary[]>([]);
  const [selectedScriptDetail, setSelectedScriptDetail] = useState<ScriptAssetDetail | null>(null);
  const [selectedVersion, setSelectedVersion] = useState<ScriptVersion | null>(null);
  const [hosts, setHosts] = useState<Host[]>([]);
  const [mockTickets, setMockTickets] = useState<MockITSMTicket[]>([]);
  const [launching, setLaunching] = useState(false);
  const [gateChecking, setGateChecking] = useState(false);
  const [gateResult, setGateResult] = useState<ChangeGateVerifyResponse | null>(null);
  const [launchForm] = Form.useForm();
  const watchedHostIds: string[] = Form.useWatch("host_ids", launchForm) ?? [];
  const watchedTicketNo: string = Form.useWatch("itsm_ticket_id", launchForm) ?? "";

  // Real-time Terminal Drawer state
  const [activeExec, setActiveExec] = useState<JobExecution | null>(null);
  const [terminalLogs, setTerminalLogs] = useState<Record<string, TerminalLine[]>>({});
  const [activeHostTab, setActiveHostTab] = useState<string>("");
  const [logKeyword, setLogKeyword] = useState("");
  const [autoScroll, setAutoScroll] = useState(true);
  const [wsConnected, setWsConnected] = useState(false);
  const [approvingNode, setApprovingNode] = useState<string | null>(null);
  const [analyzingFailure, setAnalyzingFailure] = useState(false);
  const [failureAnalysis, setFailureAnalysis] = useState<ExecutionFailureAnalysis | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const openSeqRef = useRef(0);
  const logContainerRef = useRef<HTMLDivElement | null>(null);

  const closeWsQuietly = useCallback(() => {
    if (wsRef.current) {
      try {
        wsRef.current.onopen = null;
        wsRef.current.onmessage = null;
        wsRef.current.onclose = null;
        wsRef.current.onerror = null;
        wsRef.current.close();
      } catch {
        // ignore
      }
      wsRef.current = null;
    }
    setWsConnected(false);
  }, []);

  const loadExecutions = useCallback(async () => {
    setLoading(true);
    try {
      const res = await executionsApi.list({
        status: statusFilter,
        target_env: envFilter,
        page,
        page_size: pageSize,
      });
      setExecutions(res.items);
      setTotal(res.total);
    } catch (err) {
      message.error(getErrorMessage(err, "加载作业执行记录失败"));
    } finally {
      setLoading(false);
    }
  }, [statusFilter, envFilter, page, pageSize, message]);

  useEffect(() => {
    void loadExecutions();
  }, [loadExecutions]);

  const loadLaunchOptions = useCallback(async () => {
    try {
      const [scList, hRes, tkList] = await Promise.all([
        scriptsApi.list(),
        hostsApi.list({ page: 1, page_size: 100 }),
        itsmApi.listMockTickets(),
      ]);
      setScripts(scList);
      setHosts(hRes.items);
      setMockTickets(tkList);
    } catch {
      // ignore background preload errors
    }
  }, []);

  const openTerminal = useCallback(
    async (execId: string) => {
      const seq = ++openSeqRef.current;
      closeWsQuietly();
      setTerminalLogs({});
      try {
        const detail = await executionsApi.get(execId);
        if (seq !== openSeqRef.current) return;
        setActiveExec(detail);
        setFailureAnalysis(detail.ai_failure_analysis ?? null);
        const initialLogs: Record<string, TerminalLine[]> = {};
        for (const t of detail.host_tasks) {
          const lines: TerminalLine[] = [];
          if (t.stdout_log) {
            t.stdout_log.split("\n").forEach((l) => lines.push({ stream: "stdout", line: l }));
          }
          if (t.stderr_log) {
            t.stderr_log.split("\n").forEach((l) => lines.push({ stream: "stderr", line: l }));
          }
          if (t.error_message && !t.stderr_log) {
            lines.push({ stream: "stderr", line: t.error_message });
          }
          initialLogs[t.id] = lines.slice(-MAX_TERMINAL_LINES);
        }
        setTerminalLogs(initialLogs);
        if (detail.host_tasks.length > 0) {
          setActiveHostTab(detail.host_tasks[0].id);
        }

        // Connect WebSocket if execution is active
        const isLive = ["PENDING", "RUNNING", "WAITING_APPROVAL"].includes(detail.status);
        if (isLive) {
          const { ticket } = await executionsApi.createWsTicket(execId);
          if (seq !== openSeqRef.current) return;
          const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
          const wsUrl = `${proto}//${window.location.host}/ws/v1/executions/${execId}?ticket=${encodeURIComponent(ticket)}`;
          const ws = new WebSocket(wsUrl);
          wsRef.current = ws;

          ws.onopen = () => {
            if (seq === openSeqRef.current) setWsConnected(true);
          };
          ws.onclose = () => {
            if (seq === openSeqRef.current) setWsConnected(false);
          };
          ws.onmessage = (evt) => {
            if (seq !== openSeqRef.current) return;
            try {
              const payload = JSON.parse(evt.data);
              if (payload.type === "snapshot") {
                const snapLogs: Record<string, TerminalLine[]> = {};
                for (const t of payload.tasks ?? []) {
                  const arr: TerminalLine[] = [];
                  if (t.stdout_log) {
                    String(t.stdout_log)
                      .split("\n")
                      .forEach((l: string) => arr.push({ stream: "stdout", line: l }));
                  }
                  if (t.stderr_log) {
                    String(t.stderr_log)
                      .split("\n")
                      .forEach((l: string) => arr.push({ stream: "stderr", line: l }));
                  }
                  snapLogs[t.task_id] = arr.slice(-MAX_TERMINAL_LINES);
                }
                setTerminalLogs(snapLogs);
                setActiveExec((prev) =>
                  prev ? { ...prev, status: payload.status, node_states: payload.node_states ?? prev.node_states } : prev,
                );
              } else if (payload.type === "log") {
                const tid = String(payload.task_id);
                setTerminalLogs((prev) => {
                  const next: TerminalLine[] = [
                    ...(prev[tid] ?? []),
                    {
                      stream: payload.stream === "stderr" ? "stderr" : "stdout",
                      line: String(payload.line ?? ""),
                      ts: payload.ts,
                    },
                  ];
                  return {
                    ...prev,
                    [tid]: next.length > MAX_TERMINAL_LINES ? next.slice(-MAX_TERMINAL_LINES) : next,
                  };
                });
              } else if (payload.type === "host_status") {
                setActiveExec((prev) => {
                  if (!prev) return prev;
                  const exists = prev.host_tasks.some((t) => t.id === payload.task_id);
                  if (!exists) {
                    void executionsApi.get(execId).then((fresh) => {
                      if (seq === openSeqRef.current) setActiveExec(fresh);
                    });
                    return prev;
                  }
                  return {
                    ...prev,
                    host_tasks: prev.host_tasks.map((t) =>
                      t.id === payload.task_id
                        ? { ...t, status: payload.status, exit_code: payload.exit_code ?? t.exit_code }
                        : t,
                    ),
                  };
                });
              } else if (payload.type === "node_states" || payload.type === "execution_status") {
                setActiveExec((prev) =>
                  prev
                    ? {
                        ...prev,
                        status: payload.status ?? prev.status,
                        node_states: payload.node_states ?? prev.node_states,
                      }
                    : prev,
                );
              } else if (payload.type === "execution_finished") {
                void executionsApi.get(execId).then((fresh) => {
                  if (seq === openSeqRef.current) {
                    setActiveExec(fresh);
                    void loadExecutions();
                  }
                });
              }
            } catch {
              // ignore malformed chunk
            }
          };
        }
      } catch (err) {
        if (seq === openSeqRef.current) {
          message.error(getErrorMessage(err, "打开实时终端失败"));
        }
      }
    },
    [message, loadExecutions, closeWsQuietly],
  );

  // Support deep links: /executions?executionId=... or /executions?launchAssetId=...&versionId=...&hostIds=... or /executions?hostId=...
  useEffect(() => {
    const execId = searchParams.get("executionId");
    const launchAssetId = searchParams.get("launchAssetId");
    const versionId = searchParams.get("versionId");
    const hostIdsRaw = searchParams.get("hostIds");
    const hostId = searchParams.get("hostId");
    if (execId) {
      void openTerminal(execId);
      setSearchParams({}, { replace: true });
    } else if (launchAssetId) {
      void (async () => {
        await loadLaunchOptions();
        const detail = await scriptsApi.get(launchAssetId);
        setSelectedScriptDetail(detail);
        const ver = detail.versions.find((v) => v.id === versionId) ?? detail.versions[0] ?? null;
        setSelectedVersion(ver);
        const preHosts = (hostIdsRaw || "")
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean);
        launchForm.resetFields();
        launchForm.setFieldsValue({
          script_asset_id: detail.id,
          script_version_id: ver?.id,
          host_ids: preHosts.length ? preHosts : undefined,
          timeout_sec: 120,
          confirm_high_risk: false,
        });
        setGateResult(null);
        setLaunchOpen(true);
        setSearchParams({}, { replace: true });
      })();
    } else if (hostId) {
      void (async () => {
        await loadLaunchOptions();
        launchForm.resetFields();
        launchForm.setFieldsValue({
          host_ids: [hostId],
          timeout_sec: 120,
          confirm_high_risk: false,
        });
        setSelectedScriptDetail(null);
        setSelectedVersion(null);
        setGateResult(null);
        setLaunchOpen(true);
        setSearchParams({}, { replace: true });
      })();
    }
  }, [searchParams, setSearchParams, openTerminal, loadLaunchOptions, launchForm]);

  useEffect(() => {
    if (autoScroll && logContainerRef.current) {
      logContainerRef.current.scrollTop = logContainerRef.current.scrollHeight;
    }
  }, [terminalLogs, activeHostTab, autoScroll]);

  useEffect(() => {
    return () => {
      openSeqRef.current += 1;
      closeWsQuietly();
    };
  }, [closeWsQuietly]);

  const selectedHosts = useMemo(
    () => hosts.filter((h) => watchedHostIds.includes(h.id)),
    [hosts, watchedHostIds],
  );
  const includesPrd = selectedHosts.some((h) => h.env_tag === "PRD");
  const needsChangeGate = Boolean(
    includesPrd && selectedScriptDetail?.access_mode === "write_change",
  );

  const handleSelectScriptAsset = async (assetId: string) => {
    try {
      const detail = await scriptsApi.get(assetId);
      setSelectedScriptDetail(detail);
      const runnable =
        detail.versions.find((v) =>
          ["PUBLISHED", "NON_PROD_VERIFIED", "REVIEW_APPROVED"].includes(v.status),
        ) ?? detail.versions[0] ?? null;
      setSelectedVersion(runnable);
      launchForm.setFieldValue("script_version_id", runnable?.id);
      setGateResult(null);
    } catch (err) {
      message.error(getErrorMessage(err, "加载脚本版本失败"));
    }
  };

  const handleVerifyGate = async () => {
    if (!watchedTicketNo?.trim()) {
      message.warning("请输入或选择 ITSM 变更单号");
      return;
    }
    setGateChecking(true);
    try {
      const prdCis = selectedHosts.filter((h) => h.env_tag === "PRD").map((h) => h.ci_id);
      const res = await itsmApi.verifyChangeGate({
        ticket_no: watchedTicketNo.trim(),
        target_ci_ids: prdCis,
      });
      setGateResult(res);
    } catch (err) {
      message.error(getErrorMessage(err, "变更门禁校验失败"));
    } finally {
      setGateChecking(false);
    }
  };

  const handleLaunch = async () => {
    try {
      const vals = await launchForm.validateFields();
      setLaunching(true);
      const inputParams: Record<string, unknown> = {};
      for (const p of selectedVersion?.params_schema?.parameters ?? []) {
        const key = `param_${p.name}`;
        if (vals[key] !== undefined && vals[key] !== "") {
          inputParams[p.name] = vals[key];
        }
      }
      const created = await executionsApi.create({
        script_version_id: vals.script_version_id,
        host_ids: vals.host_ids,
        input_params: inputParams,
        confirm_high_risk: Boolean(vals.confirm_high_risk),
        timeout_sec: vals.timeout_sec ?? 120,
        itsm_ticket_id: vals.itsm_ticket_id?.trim() || null,
      });
      message.success(`作业已下发（ID: ${created.id.slice(0, 8)}），正在接入实时终端`);
      setLaunchOpen(false);
      await loadExecutions();
      await openTerminal(created.id);
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      notification.error({
        message: "作业下发被安全门禁拦截",
        description: getErrorMessage(err, "发起执行失败"),
        duration: 6,
      });
      await loadExecutions();
    } finally {
      setLaunching(false);
    }
  };

  const handleCancelActive = async () => {
    if (!activeExec) return;
    try {
      await executionsApi.cancel(activeExec.id);
      message.success("已发送作业中止信号");
      const fresh = await executionsApi.get(activeExec.id);
      setActiveExec(fresh);
      await loadExecutions();
    } catch (err) {
      message.error(getErrorMessage(err, "中止作业失败"));
    }
  };

  const handleApproveNode = async (nodeId: string, decision: "approve" | "reject") => {
    if (!activeExec) return;
    setApprovingNode(nodeId);
    try {
      const updated = await executionsApi.approveNode(activeExec.id, nodeId, {
        decision,
        comment: decision === "approve" ? "人工确认放行" : "人工确认驳回中止",
      });
      setActiveExec(updated);
      message.success(decision === "approve" ? "已批准放行，DAG 继续执行" : "已驳回，DAG 中止");
      await loadExecutions();
      if (decision === "approve") {
        await openTerminal(updated.id);
      }
    } catch (err) {
      message.error(getErrorMessage(err, "审批操作失败"));
    } finally {
      setApprovingNode(null);
    }
  };

  const handleAnalyzeFailure = async (forceRefresh = false) => {
    if (!activeExec) return;
    setAnalyzingFailure(true);
    try {
      const res = await aiApi.analyzeExecutionFailure(activeExec.id, forceRefresh);
      setFailureAnalysis(res);
      setActiveExec((prev) => (prev ? { ...prev, ai_failure_analysis: res } : prev));
      message.success("AI 报错聚类归因已完成并持久化");
    } catch (err) {
      message.error(getErrorMessage(err, "AI 报错归因失败"));
    } finally {
      setAnalyzingFailure(false);
    }
  };

  const handleDownloadLog = (task: ExecutionHostTask) => {
    const lines = terminalLogs[task.id] ?? [];
    const content = lines.map((l) => `[${l.stream.toUpperCase()}] ${l.line}`).join("\n");
    const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${task.host_hostname}-${task.execution_id.slice(0, 8)}.log`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const columns: ColumnsType<JobExecution> = [
    {
      title: "执行目标",
      key: "target",
      width: 220,
      render: (_, r) => (
        <div>
          <Space size={6}>
            <Tag color={r.exec_type === "workflow_dag" ? "purple" : "blue"}>
              {r.exec_type === "workflow_dag" ? "DAG" : "脚本"}
            </Tag>
            <span className="mono-text font-semibold" style={{ fontSize: 12.5 }}>
              {r.exec_type === "workflow_dag" ? r.workflow_name : r.script_name}
            </span>
          </Space>
          <div style={{ fontSize: 11.5, color: "#64748b", marginTop: 2 }}>
            {r.script_version_label || "DAG 编排"} · {r.id.slice(0, 8)}
          </div>
        </div>
      ),
    },
    {
      title: "最高环境",
      dataIndex: "target_env",
      width: 115,
      render: (env: EnvTag) => <EnvBadge env={env} />,
    },
    {
      title: "状态",
      dataIndex: "status",
      width: 115,
      render: (st: ExecutionStatus) => {
        const meta = EXEC_STATUS_META[st] ?? EXEC_STATUS_META.PENDING;
        return <Tag color={meta.color}>{meta.label}</Tag>;
      },
    },
    {
      title: "目标主机统计",
      key: "hosts",
      width: 145,
      render: (_, r) => {
        const ok = r.host_tasks.filter((t) => t.status === "SUCCESS").length;
        const fail = r.host_tasks.filter((t) => ["FAILED", "BLOCKED"].includes(t.status)).length;
        return (
          <Text style={{ fontSize: 12 }}>
            共 <b>{r.host_tasks.length}</b> · <span style={{ color: "#16a34a" }}>成 {ok}</span> ·{" "}
            <span style={{ color: fail > 0 ? "#dc2626" : "#64748b" }}>败 {fail}</span>
          </Text>
        );
      },
    },
    {
      title: "ITSM 变更单",
      dataIndex: "itsm_ticket_id",
      width: 150,
      render: (tk?: string | null) =>
        tk ? (
          <Tag color="geekblue" className="mono-text">
            {tk}
          </Tag>
        ) : (
          <Text type="secondary">-</Text>
        ),
    },
    {
      title: "触发来源 / 操作人",
      key: "actor",
      width: 165,
      render: (_, r) => (
        <div style={{ fontSize: 12 }}>
          <Tag style={{ fontSize: 11 }}>{r.trigger_source}</Tag>
          <div>{r.started_by_name || "ITSM Webhook"}</div>
        </div>
      ),
    },
    {
      title: "发起时间",
      dataIndex: "created_at",
      width: 160,
      render: (v) => dayjs(v).format("YYYY-MM-DD HH:mm:ss"),
    },
    {
      title: "操作",
      key: "op",
      fixed: "right",
      width: 125,
      render: (_, r) => (
        <Button type="link" size="small" icon={<CodeOutlined />} onClick={() => void openTerminal(r.id)}>
          实时终端
        </Button>
      ),
    },
  ];

  const visibleNodeStates = activeExec
    ? Object.entries(activeExec.node_states || {})
        .filter(([k, v]) => k !== "_meta" && v && typeof v === "object")
        .map(([, v]) => v)
    : [];
  const waitingApprovalNodes = visibleNodeStates.filter((n) => n.status === "WAITING_APPROVAL");

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <Card className="ops-card" styles={{ body: { padding: 16 } }}>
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
              placeholder="执行状态"
              style={{ width: 130 }}
              value={statusFilter}
              onChange={(v) => {
                setStatusFilter(v);
                setPage(1);
              }}
              options={Object.entries(EXEC_STATUS_META).map(([k, m]) => ({
                label: m.label,
                value: k,
              }))}
            />
            <Select
              allowClear
              placeholder="目标环境"
              style={{ width: 115 }}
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

          <Space size={8}>
            <Button icon={<ReloadOutlined />} onClick={() => void loadExecutions()} loading={loading}>
              刷新
            </Button>
            <Button
              type="primary"
              icon={<PlayCircleOutlined />}
              disabled={!canOperate}
              onClick={() => {
                void loadLaunchOptions();
                launchForm.resetFields();
                launchForm.setFieldsValue({ timeout_sec: 120, confirm_high_risk: false });
                setSelectedScriptDetail(null);
                setSelectedVersion(null);
                setGateResult(null);
                setLaunchOpen(true);
              }}
            >
              发起脚本执行
            </Button>
          </Space>
        </div>

        <Table
          rowKey="id"
          columns={columns}
          dataSource={executions}
          loading={loading}
          scroll={{ x: 1150 }}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            showTotal: (t) => `共 ${t} 条作业执行记录`,
            onChange: (p, ps) => {
              setPage(p);
              setPageSize(ps);
            },
          }}
        />
      </Card>

      {/* Launch Script Execution Drawer */}
      <Drawer
        title="发起受控脚本执行（双层安全门禁 + 渲染后高危硬拦截）"
        open={launchOpen}
        width={600}
        onClose={() => setLaunchOpen(false)}
        extra={
          <Space>
            <Button onClick={() => setLaunchOpen(false)}>取消</Button>
            <Button
              type="primary"
              danger={includesPrd}
              icon={<PlayCircleOutlined />}
              loading={launching}
              onClick={() => void handleLaunch()}
            >
              {includesPrd ? "通过门禁并下发生产" : "下发执行"}
            </Button>
          </Space>
        }
      >
        <Form form={launchForm} layout="vertical">
          <Form.Item
            name="script_asset_id"
            label="选择脚本资产"
            rules={[{ required: true, message: "请选择脚本资产" }]}
          >
            <Select
              showSearch
              optionFilterProp="label"
              placeholder="选择脚本资产"
              onChange={(val) => void handleSelectScriptAsset(val)}
              options={scripts.map((s) => ({
                label: `${s.name} (${s.language} · ${s.access_mode === "read_only" ? "只读" : "写变更"})`,
                value: s.id,
              }))}
            />
          </Form.Item>

          {selectedScriptDetail && (
            <Form.Item
              name="script_version_id"
              label="选择脚本版本（须先通过人工评审，生产执行须 PUBLISHED）"
              rules={[{ required: true, message: "请选择版本" }]}
            >
              <Select
                onChange={(vid) => {
                  const v = selectedScriptDetail.versions.find((x) => x.id === vid) ?? null;
                  setSelectedVersion(v);
                }}
                options={selectedScriptDetail.versions.map((v) => ({
                  label: (
                    <Space size={8}>
                      <span className="mono-text">{v.version}</span>
                      <ScriptStatusBadge status={v.status} />
                    </Space>
                  ),
                  value: v.id,
                  disabled: ["DRAFT", "REVIEWING", "DEPRECATED"].includes(v.status),
                }))}
              />
            </Form.Item>
          )}

          <Form.Item
            name="host_ids"
            label="选择目标主机（非定稿版本严禁选择 PRD 主机）"
            rules={[{ required: true, message: "至少选择 1 台目标主机" }]}
          >
            <Select
              mode="multiple"
              placeholder="选择 1 台或多台目标主机"
              onChange={() => setGateResult(null)}
              options={hosts.map((h) => ({
                label: (
                  <Space size={6}>
                    <EnvBadge env={h.env_tag} compact />
                    <span>{h.hostname}</span>
                    <Text type="secondary" style={{ fontSize: 11 }}>
                      ({h.ci_id})
                    </Text>
                  </Space>
                ),
                value: h.id,
                disabled: Boolean(
                  h.env_tag === "PRD" &&
                    selectedVersion &&
                    selectedVersion.status !== "PUBLISHED",
                ),
              }))}
            />
          </Form.Item>

          {includesPrd && (
            <Alert
              type="error"
              showIcon
              icon={<WarningFilled />}
              style={{ marginBottom: 14 }}
              message="生产环境 (PRD) 高危执行警示"
              description={
                needsChangeGate
                  ? "当前为 PRD 生产写变更操作（write_change），必须输入已审批且在变更窗口内的 ITSM 变更单号，门禁校验通过方可放行！"
                  : "当前为已定稿只读脚本（read_only），系统将严格留存全量审计与终端录像。"
              }
            />
          )}

          {needsChangeGate && (
            <Card
              size="small"
              style={{ marginBottom: 14, borderColor: "#ffa39e", background: "#fff7f6" }}
              title="ITSM 生产变更窗口门禁校验"
            >
              <Space.Compact style={{ width: "100%", marginBottom: 10 }}>
                <Form.Item name="itsm_ticket_id" noStyle rules={[{ required: true, message: "请输入变更单号" }]}>
                  <AutoComplete
                    allowClear
                    placeholder="选择演练变更单或直接输入真实 ITSM 单号（如 CHG20261209001）"
                    style={{ width: "calc(100% - 120px)" }}
                    options={mockTickets.map((t) => ({
                      label: `${t.ticket_no} · [${t.status}] ${t.title}`,
                      value: t.ticket_no,
                    }))}
                    filterOption={(inputValue, option) =>
                      String(option?.label ?? option?.value ?? "")
                        .toLowerCase()
                        .includes(inputValue.toLowerCase())
                    }
                  />
                </Form.Item>
                <Button
                  type="primary"
                  icon={<SafetyCertificateOutlined />}
                  loading={gateChecking}
                  onClick={() => void handleVerifyGate()}
                >
                  实时校验
                </Button>
              </Space.Compact>

              {gateResult && (
                <Alert
                  type={gateResult.passed ? "success" : "error"}
                  showIcon
                  message={
                    gateResult.passed
                      ? `变更门禁通过：${gateResult.ticket_id}（状态：${gateResult.mapped_status} · CI 全匹配）`
                      : `变更门禁拒绝：${gateResult.reject_reason}`
                  }
                />
              )}
            </Card>
          )}

          {/* Dynamic Parameters Form */}
          {(selectedVersion?.params_schema?.parameters?.length ?? 0) > 0 && (
            <Card size="small" title="脚本入参配置（敏感参数全程脱敏）" style={{ marginBottom: 14 }}>
              {selectedVersion!.params_schema.parameters.map((p) => (
                <Form.Item
                  key={p.name}
                  name={`param_${p.name}`}
                  label={
                    <Space size={6}>
                      <span className="mono-text font-semibold">{p.name}</span>
                      <Tag>{p.type}</Tag>
                      {p.description && <Text type="secondary">{p.description}</Text>}
                    </Space>
                  }
                  initialValue={p.default ?? undefined}
                  rules={p.required ? [{ required: true, message: `请填写必填参数 ${p.name}` }] : []}
                >
                  {p.secret || p.type === "secret" ? (
                    <Input.Password placeholder="敏感参数（落库与终端日志自动脱敏）" />
                  ) : (
                    <Input placeholder={p.default ? `默认值：${p.default}` : `请输入 ${p.name}`} />
                  )}
                </Form.Item>
              ))}
            </Card>
          )}

          <Space size={16}>
            <Form.Item name="timeout_sec" label="单机超时 (秒)">
              <InputNumber min={5} max={1800} />
            </Form.Item>
            <Form.Item name="confirm_high_risk" valuePropName="checked" label="CONFIRM 级高风险二次确认">
              <Checkbox>已知晓并确认放行 CONFIRM 级命令</Checkbox>
            </Form.Item>
          </Space>
        </Form>
      </Drawer>

      {/* Deep-Dark xterm Real-Time Terminal Drawer */}
      <Drawer
        title={
          activeExec ? (
            <Space wrap>
              <CodeOutlined style={{ color: "#2563eb" }} />
              <span>
                实时终端：{activeExec.exec_type === "workflow_dag" ? activeExec.workflow_name : activeExec.script_name}
              </span>
              <EnvBadge env={activeExec.target_env} />
              <Tag color={EXEC_STATUS_META[activeExec.status]?.color}>
                {EXEC_STATUS_META[activeExec.status]?.label}
              </Tag>
              {wsConnected && <Badge status="processing" text="WebSocket 实时流已连接" />}
            </Space>
          ) : (
            "实时执行终端"
          )
        }
        open={Boolean(activeExec)}
        width={960}
        onClose={() => {
          openSeqRef.current += 1;
          closeWsQuietly();
          setActiveExec(null);
        }}
        extra={
          activeExec && (
            <Space>
              {["PENDING", "RUNNING", "WAITING_APPROVAL"].includes(activeExec.status) && canOperate && (
                <Button danger icon={<StopOutlined />} onClick={() => void handleCancelActive()}>
                  中止执行
                </Button>
              )}
              {["FAILED", "BLOCKED"].includes(activeExec.status) && (
                <Button
                  type="primary"
                  ghost
                  icon={<RobotOutlined />}
                  loading={analyzingFailure}
                  onClick={() => void handleAnalyzeFailure(Boolean(failureAnalysis))}
                >
                  {failureAnalysis ? "重新 AI 归因" : "AI 报错归因"}
                </Button>
              )}
              <Button icon={<ReloadOutlined />} onClick={() => void openTerminal(activeExec.id)}>
                重连刷新
              </Button>
            </Space>
          )
        }
      >
        {activeExec && (
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            {/* M3 AI Failure Clustering Panel */}
            {failureAnalysis && (
              <Card
                size="small"
                style={{ borderColor: "#fca5a5", background: "#fff7f7" }}
                title={
                  <Space size={8}>
                    <RobotOutlined style={{ color: "#dc2626" }} />
                    <span>AI 报错聚类归因报告</span>
                    <Tag color={failureAnalysis.mode === "llm" ? "purple" : "geekblue"}>
                      {failureAnalysis.mode === "llm" ? failureAnalysis.model_name : "离线确定性聚类"}
                    </Tag>
                  </Space>
                }
              >
                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  <Text strong>{failureAnalysis.overall_summary}</Text>
                  {failureAnalysis.failure_clusters.map((cl, idx) => (
                    <div
                      key={`${cl.cluster_title}-${idx}`}
                      style={{
                        padding: "8px 10px",
                        borderRadius: 6,
                        background: "#ffffff",
                        border: "1px solid #fecaca",
                      }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                        <span style={{ fontWeight: 600, color: "#991b1b" }}>{cl.cluster_title}</span>
                        <Space size={4}>
                          <Tag color="error" style={{ marginInlineEnd: 0 }}>
                            {cl.count} 台主机
                          </Tag>
                          {cl.affected_hosts.map((h) => (
                            <Tag key={h} className="mono-text" style={{ marginInlineEnd: 0 }}>
                              {h}
                            </Tag>
                          ))}
                        </Space>
                      </div>
                      <div style={{ fontSize: 12, color: "#475569", marginTop: 4 }}>{cl.root_cause}</div>
                      {cl.evidence_snippet && (
                        <pre
                          className="mono-text"
                          style={{
                            margin: "6px 0 4px",
                            padding: "6px 8px",
                            background: "#0f172a",
                            color: "#fca5a5",
                            borderRadius: 4,
                            fontSize: 11,
                            maxHeight: 80,
                            overflow: "auto",
                            whiteSpace: "pre-wrap",
                          }}
                        >
                          {cl.evidence_snippet}
                        </pre>
                      )}
                      <div style={{ fontSize: 11.5, color: "#0f172a" }}>
                        建议措施：{cl.suggested_actions.join("；")}
                      </div>
                    </div>
                  ))}
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      下一步建议：{failureAnalysis.recommended_next_step}
                    </Text>
                    {canOperate && activeExec && (
                      <Button
                        size="small"
                        type="primary"
                        ghost
                        onClick={async () => {
                          try {
                            const md = [
                              `# 执行失败复盘：${activeExec.script_name || activeExec.workflow_name || activeExec.id}`,
                              "",
                              `## 总结\n${failureAnalysis.overall_summary}`,
                              "",
                              ...failureAnalysis.failure_clusters.map(
                                (c) =>
                                  `## 故障聚类：${c.cluster_title}（${c.count} 台）\n- 影响主机：${c.affected_hosts.join(", ")}\n- 根因：${c.root_cause}\n- 建议措施：${c.suggested_actions.join("；")}`,
                              ),
                              "",
                              `## 下一步建议\n${failureAnalysis.recommended_next_step}`,
                            ].join("\n");
                            await knowledgeApi.submitPostmortem({
                              title: `故障复盘：${activeExec.script_name || activeExec.workflow_name || activeExec.id.slice(0, 8)}`,
                              content: md,
                              source_ref_id: activeExec.id,
                            });
                            message.success("已沉淀至知识库待审核列表 (PENDING_REVIEW)");
                          } catch (err) {
                            message.error(getErrorMessage(err, "沉淀复盘失败"));
                          }
                        }}
                      >
                        沉淀为故障复盘知识
                      </Button>
                    )}
                  </div>
                </div>
              </Card>
            )}

            {/* DAG Approval / Canary Gate Banner */}
            {waitingApprovalNodes.map((node) => {
              const isCanary = node.waiting_reason === "canary_gate";
              const c = node.canary;
              return (
                <Alert
                  key={node.id}
                  type="warning"
                  showIcon
                  message={
                    isCanary
                      ? `灰度分批确认卡点：${node.label || node.id}（已完成第 ${(c?.current_batch_index ?? 0) + 1}/${c?.total_batches ?? "?"} 批 · ${c?.completed_count ?? 0}/${c?.total_hosts ?? "?"} 台）`
                      : `DAG 人工确认卡点挂起：${node.label || node.id}`
                  }
                  description={
                    isCanary
                      ? "金丝雀批次已执行成功并暂停，请核验下方终端日志后确认放行下一批（批次状态已持久化）。"
                      : "编排已挂起等待人工确认放行，批准后将自动唤醒并继续执行下游节点。"
                  }
                  action={
                    canApprove ? (
                      <Space>
                        <Button
                          size="small"
                          type="primary"
                          icon={<CheckCircleOutlined />}
                          loading={approvingNode === node.id}
                          onClick={() => void handleApproveNode(node.id, "approve")}
                        >
                          {isCanary ? "放行下一批" : "批准放行"}
                        </Button>
                        <Button
                          size="small"
                          danger
                          icon={<CloseCircleOutlined />}
                          loading={approvingNode === node.id}
                          onClick={() => void handleApproveNode(node.id, "reject")}
                        >
                          驳回中止
                        </Button>
                      </Space>
                    ) : (
                      <Tag>仅 admin / reviewer 可审批</Tag>
                    )
                  }
                />
              );
            })}

            {/* DAG Node Status Strip */}
            {activeExec.exec_type === "workflow_dag" && visibleNodeStates.length > 0 && (
              <Card size="small" title="DAG 节点实时状态">
                <Space wrap size={8}>
                  {visibleNodeStates.map((ns) => (
                    <Space key={ns.id} size={4}>
                      <Tag
                        color={
                          ns.status === "SUCCESS"
                            ? "success"
                            : ns.status === "RUNNING"
                              ? "processing"
                              : ns.status === "WAITING_APPROVAL"
                                ? "gold"
                                : ns.status === "SKIPPED"
                                  ? "default"
                                  : ns.status === "FAILED" || ns.status === "BLOCKED"
                                    ? "error"
                                    : "default"
                        }
                        style={{ marginInlineEnd: 0 }}
                      >
                        {ns.label || ns.id}：{ns.status}
                        {ns.canary && ` (批 ${(ns.canary.current_batch_index ?? 0) + 1}/${ns.canary.total_batches})`}
                      </Tag>
                      {ns.tool_id && (
                        <Tag color="cyan" className="mono-text" style={{ marginInlineEnd: 0 }}>
                          {ns.tool_id}
                        </Tag>
                      )}
                      {ns.rollback?.triggered && (
                        <Tag
                          color={ns.rollback.status === "SUCCESS" ? "volcano" : "error"}
                          style={{ marginInlineEnd: 0 }}
                        >
                          自动回滚:{ns.rollback.status}
                        </Tag>
                      )}
                    </Space>
                  ))}
                </Space>
              </Card>
            )}

            {/* Terminal Toolbar */}
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
              <Input
                allowClear
                size="small"
                prefix={<SearchOutlined />}
                placeholder="终端日志关键字过滤"
                style={{ width: 260 }}
                value={logKeyword}
                onChange={(e) => setLogKeyword(e.target.value)}
              />
              <Space>
                <span style={{ fontSize: 12, color: "#64748b" }}>自动滚动</span>
                <Switch size="small" checked={autoScroll} onChange={setAutoScroll} />
                {activeExec.host_tasks.find((t) => t.id === activeHostTab) && (
                  <Button
                    size="small"
                    icon={<DownloadOutlined />}
                    onClick={() =>
                      handleDownloadLog(activeExec.host_tasks.find((t) => t.id === activeHostTab)!)
                    }
                  >
                    下载日志
                  </Button>
                )}
              </Space>
            </div>

            {/* Host Tabs + xterm Dark Console */}
            {activeExec.host_tasks.length === 0 ? (
              <Alert type="info" showIcon message="当前暂无主机执行输出（等待 DAG 节点调度或人工审批）" />
            ) : (
              <Tabs
                activeKey={activeHostTab || activeExec.host_tasks[0]?.id}
                onChange={setActiveHostTab}
                items={activeExec.host_tasks.map((task) => {
                  const rawLines = terminalLogs[task.id] ?? [];
                  const filtered = logKeyword.trim()
                    ? rawLines.filter((l) => l.line.toLowerCase().includes(logKeyword.trim().toLowerCase()))
                    : rawLines;
                  return {
                    key: task.id,
                    label: (
                      <Space size={6}>
                        <EnvBadge env={task.host_env_tag} compact />
                        <span className="mono-text">{task.host_hostname}</span>
                        {task.node_id.endsWith("__rollback") ? (
                          <Tag color="volcano" style={{ fontSize: 10 }}>
                            自动回滚
                          </Tag>
                        ) : (
                          task.node_id !== "main" && <Tag style={{ fontSize: 10 }}>{task.node_id}</Tag>
                        )}
                        <Tag color={EXEC_STATUS_META[task.status]?.color} style={{ fontSize: 10.5 }}>
                          {task.exit_code != null ? `exit ${task.exit_code}` : EXEC_STATUS_META[task.status]?.label}
                        </Tag>
                      </Space>
                    ),
                    children: (
                      <div
                        ref={task.id === (activeHostTab || activeExec.host_tasks[0]?.id) ? logContainerRef : undefined}
                        className="mono-text"
                        style={{
                          background: "#0b1120",
                          color: "#e2e8f0",
                          borderRadius: 8,
                          padding: "14px 16px",
                          height: 460,
                          overflowY: "auto",
                          fontSize: 12.5,
                          lineHeight: 1.65,
                          border: "1px solid #1e293b",
                        }}
                      >
                        {filtered.length === 0 ? (
                          <div style={{ color: "#64748b" }}>等待远端主机输出日志...</div>
                        ) : (
                          filtered.map((item, idx) => (
                            <div
                              key={idx}
                              style={{
                                display: "flex",
                                gap: 12,
                                color: item.stream === "stderr" ? "#f87171" : "#e2e8f0",
                                whiteSpace: "pre-wrap",
                                wordBreak: "break-all",
                              }}
                            >
                              <span style={{ color: "#475569", userSelect: "none", minWidth: 30, textAlign: "right" }}>
                                {idx + 1}
                              </span>
                              <span>{renderAnsiLine(item.line)}</span>
                            </div>
                          ))
                        )}
                      </div>
                    ),
                  };
                })}
              />
            )}
          </div>
        )}
      </Drawer>
    </div>
  );
};
