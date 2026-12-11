import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AppstoreOutlined,
  AuditOutlined,
  BranchesOutlined,
  CheckCircleOutlined,
  CloseCircleOutlined,
  CloudUploadOutlined,
  CodeOutlined,
  CopyOutlined,
  DeleteOutlined,
  DoubleLeftOutlined,
  DoubleRightOutlined,
  ExperimentOutlined,
  LockOutlined,
  PlayCircleOutlined,
  PlusOutlined,
  ReloadOutlined,
  RobotOutlined,
  SafetyCertificateOutlined,
  SaveOutlined,
  SendOutlined,
  WarningFilled,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Badge,
  Button,
  Card,
  Divider,
  Drawer,
  Empty,
  Form,
  Input,
  Modal,
  Popconfirm,
  Segmented,
  Select,
  Space,
  Steps,
  Switch,
  Table,
  Tabs,
  Tag,
  Tooltip,
  Typography,
  Upload,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs from "dayjs";
import { useNavigate, useSearchParams } from "react-router-dom";
import { getErrorMessage } from "../../api/client";
import { aiApi, hostsApi, scriptsApi } from "../../api/endpoints";
import { EnvBadge } from "../../components/EnvBadge";
import { MonacoScriptEditor } from "../../components/MonacoScriptEditor";
import { RISK_COLORS, ScriptStatusBadge } from "../../components/ScriptStatusBadge";
import { useAuth } from "../../contexts/AuthContext";
import type {
  AccessMode,
  AIGenerateScriptResponse,
  Host,
  OsFamily,
  ScriptAssetDetail,
  ScriptAssetSummary,
  ScriptCategory,
  ScriptLanguage,
  ScriptParamItem,
  ScriptStatus,
  ScriptTemplateItem,
  ScriptVersion,
  StaticScanResult,
} from "../../types/api";

const { Text, Paragraph } = Typography;

const CATEGORY_LABELS: Record<ScriptCategory, string> = {
  inspection: "巡检",
  diagnosis: "排障",
  change: "变更",
  remediation: "修复",
};

const STATUS_STEP_INDEX: Record<ScriptStatus, number> = {
  DRAFT: 0,
  REVIEWING: 1,
  REVIEW_APPROVED: 2,
  NON_PROD_VERIFIED: 3,
  PUBLISHED: 4,
  DEPRECATED: 4,
};

export const ScriptsPage: React.FC = () => {
  const { user, canOperate, isAdmin } = useAuth();
  const canReview = user?.role === "reviewer" || user?.role === "admin";
  const { message, notification, modal } = App.useApp();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();

  // Asset list state
  const [assets, setAssets] = useState<ScriptAssetSummary[]>([]);
  const [listLoading, setListLoading] = useState(false);
  const [categoryFilter, setCategoryFilter] = useState<string>("ALL");
  const [searchText, setSearchText] = useState("");

  // Selected asset & version workbench state
  const [selectedAssetId, setSelectedAssetId] = useState<string | null>(null);
  const [assetDetail, setAssetDetail] = useState<ScriptAssetDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [selectedVersionId, setSelectedVersionId] = useState<string | null>(null);

  // Local editor draft state
  const [editorContent, setEditorContent] = useState("");
  const [editorRollback, setEditorRollback] = useState("");
  const [editorParams, setEditorParams] = useState<ScriptParamItem[]>([]);
  const [activeEditorTab, setActiveEditorTab] = useState<string>("main");
  const [liveScan, setLiveScan] = useState<StaticScanResult | null>(null);
  const [dirty, setDirty] = useState(false);
  const [auditPanelOpen, setAuditPanelOpen] = useState(true);

  // Action loading states
  const [saving, setSaving] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [auditing, setAuditing] = useState(false);
  const [submittingReview, setSubmittingReview] = useState(false);
  const [deriving, setDeriving] = useState(false);

  // Create / Upload Script modal
  const [createModalOpen, setCreateModalOpen] = useState(false);
  const [createSubmitting, setCreateSubmitting] = useState(false);
  const [createSourceType, setCreateSourceType] = useState<"manual" | "uploaded">("manual");
  const [createForm] = Form.useForm();

  // Review modal
  const [reviewModalOpen, setReviewModalOpen] = useState(false);
  const [reviewDecision, setReviewDecision] = useState<"approve" | "reject">("approve");
  const [reviewComment, setReviewComment] = useState("");
  const [reviewSubmitting, setReviewSubmitting] = useState(false);

  // AI Context Generate Drawer
  const [aiDrawerOpen, setAiDrawerOpen] = useState(false);
  const [hosts, setHosts] = useState<Host[]>([]);
  const [aiGenerating, setAiGenerating] = useState(false);
  const [aiResult, setAiResult] = useState<AIGenerateScriptResponse | null>(null);
  const [aiSavingDraft, setAiSavingDraft] = useState(false);
  const [aiForm] = Form.useForm();

  // Add param modal inline inputs
  const [newParamName, setNewParamName] = useState("");
  const [newParamType, setNewParamType] = useState<ScriptParamItem["type"]>("string");
  const [newParamDefault, setNewParamDefault] = useState("");
  const [newParamDesc, setNewParamDesc] = useState("");

  // V2.0-A: Official Template Library (25+) & DEV Sandbox Fast-Run
  const [tplDrawerOpen, setTplDrawerOpen] = useState(false);
  const [templates, setTemplates] = useState<ScriptTemplateItem[]>([]);
  const [tplLoading, setTplLoading] = useState(false);
  const [tplGroup, setTplGroup] = useState("ALL");
  const [tplOs, setTplOs] = useState("ALL");
  const [tplKeyword, setTplKeyword] = useState("");
  const [previewTpl, setPreviewTpl] = useState<ScriptTemplateItem | null>(null);
  const [cloningKey, setCloningKey] = useState<string | null>(null);

  const [sandboxOpen, setSandboxOpen] = useState(false);
  const [sandboxRunning, setSandboxRunning] = useState(false);
  const [sandboxForm] = Form.useForm();

  const loadTemplates = async () => {
    setTplLoading(true);
    try {
      const list = await scriptsApi.listTemplates();
      setTemplates(list);
      if (list.length > 0 && !previewTpl) {
        setPreviewTpl(list[0]);
      }
    } catch (err) {
      message.error(getErrorMessage(err, "加载官方运维模板库失败"));
    } finally {
      setTplLoading(false);
    }
  };

  const handleCloneTemplate = async (tpl: ScriptTemplateItem) => {
    setCloningKey(tpl.key);
    try {
      const created = await scriptsApi.cloneTemplate(tpl.key);
      message.success(`已导入模板 [${tpl.title}] 为草稿：${created.name}`);
      setTplDrawerOpen(false);
      await loadAssets(created.id);
    } catch (err) {
      message.error(getErrorMessage(err, "导入模板失败"));
    } finally {
      setCloningKey(null);
    }
  };

  const handleOpenSandbox = async () => {
    if (!assetDetail || !selectedVersion) return;
    if (hosts.length === 0) {
      try {
        const res = await hostsApi.list({ page: 1, page_size: 100 });
        setHosts(res.items);
      } catch {
        // ignore
      }
    }
    sandboxForm.resetFields();
    sandboxForm.setFieldsValue({ confirm_high_risk: false });
    setSandboxOpen(true);
  };

  const handleRunDevSandbox = async () => {
    if (!assetDetail || !selectedVersion) return;
    try {
      const vals = await sandboxForm.validateFields();
      const inputParams: Record<string, unknown> = {};
      for (const p of selectedVersion.params_schema?.parameters ?? []) {
        const raw = vals[`param_${p.name}`];
        if (raw !== undefined && raw !== "") {
          inputParams[p.name] = raw;
        }
      }
      setSandboxRunning(true);
      const ex = await scriptsApi.devSandboxRun(assetDetail.id, selectedVersion.id, {
        host_ids: vals.host_ids,
        input_params: inputParams,
        confirm_high_risk: Boolean(vals.confirm_high_risk),
      });
      message.success(`DEV 沙箱快跑已触发（ID: ${ex.id.slice(0, 8)}），正在跳转实时终端`);
      setSandboxOpen(false);
      navigate(`/executions?executionId=${ex.id}`);
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "DEV 沙箱快跑失败"));
    } finally {
      setSandboxRunning(false);
    }
  };

  const selectedVersion: ScriptVersion | null = useMemo(() => {
    if (!assetDetail || assetDetail.versions.length === 0) return null;
    return (
      assetDetail.versions.find((v) => v.id === selectedVersionId) ?? assetDetail.versions[0]
    );
  }, [assetDetail, selectedVersionId]);

  const isDraft = selectedVersion?.status === "DRAFT";
  const isEditable = Boolean(isDraft && canOperate);
  const isSameAuthor = Boolean(
    user &&
      ((selectedVersion?.created_by && selectedVersion.created_by === user.id) ||
        (selectedVersion?.last_edited_by && selectedVersion.last_edited_by === user.id)),
  );

  const loadAssets = useCallback(
    async (keepSelectionId?: string | null) => {
      setListLoading(true);
      try {
        const list = await scriptsApi.list({
          category: categoryFilter === "ALL" ? undefined : (categoryFilter as ScriptCategory),
          q: searchText.trim() || undefined,
        });
        setAssets(list);
        const targetId = keepSelectionId ?? selectedAssetId;
        if (targetId && list.some((a) => a.id === targetId)) {
          setSelectedAssetId(targetId);
        } else if (list.length > 0) {
          setSelectedAssetId(list[0].id);
        } else {
          setSelectedAssetId(null);
          setAssetDetail(null);
        }
      } catch (err) {
        message.error(getErrorMessage(err, "加载脚本库失败"));
      } finally {
        setListLoading(false);
      }
    },
    [categoryFilter, searchText, selectedAssetId, message],
  );

  const loadDetail = useCallback(
    async (assetId: string, preferredVersionId?: string | null) => {
      setDetailLoading(true);
      try {
        const detail = await scriptsApi.get(assetId);
        setAssetDetail(detail);
        const ver =
          (preferredVersionId
            ? detail.versions.find((v) => v.id === preferredVersionId)
            : detail.versions[0]) ?? detail.versions[0] ?? null;
        if (ver) {
          setSelectedVersionId(ver.id);
          setEditorContent(ver.content);
          setEditorRollback(ver.rollback_content ?? "");
          setEditorParams(ver.params_schema?.parameters ?? []);
          setLiveScan(ver.static_scan_result ?? null);
          setDirty(false);
        }
      } catch (err) {
        message.error(getErrorMessage(err, "加载脚本详情失败"));
      } finally {
        setDetailLoading(false);
      }
    },
    [message],
  );

  const initializedRef = useRef(false);
  useEffect(() => {
    void loadAssets();
    if (!initializedRef.current) {
      initializedRef.current = true;
      hostsApi
        .list({ page: 1, page_size: 100 })
        .then((res) => setHosts(res.items))
        .catch(() => {});
    }
  }, [categoryFilter, searchText]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (selectedAssetId) {
      void loadDetail(selectedAssetId);
    }
  }, [selectedAssetId, loadDetail]);

  // Support Copilot Track-B deep link: /scripts?aiDraftReq=...&hostId=...&lang=...&mode=...
  useEffect(() => {
    const req = searchParams.get("aiDraftReq");
    if (req && canOperate) {
      const hostId = searchParams.get("hostId") || undefined;
      const lang = (searchParams.get("lang") as ScriptLanguage) || "bash";
      const mode = (searchParams.get("mode") as AccessMode) || "write_change";
      aiForm.setFieldsValue({
        requirement: req,
        host_id: hostId,
        language: lang,
        os_family: "linux",
        access_mode: mode,
      });
      setAiResult(null);
      setAiDrawerOpen(true);
      setSearchParams({}, { replace: true });
    }
  }, [searchParams, setSearchParams, canOperate, aiForm]);

  const confirmDiscardIfDirty = (onProceed: () => void) => {
    if (!dirty) {
      onProceed();
      return;
    }
    modal.confirm({
      title: "当前草稿存在未保存修改",
      content: "切换脚本或版本将丢弃未保存的编辑内容，确认继续？",
      okText: "丢弃并切换",
      okButtonProps: { danger: true },
      cancelText: "留在当前",
      onOk: () => {
        setDirty(false);
        onProceed();
      },
    });
  };

  const handleSelectVersion = (verId: string) => {
    if (!assetDetail || verId === selectedVersionId) return;
    const ver = assetDetail.versions.find((v) => v.id === verId);
    if (!ver) return;
    confirmDiscardIfDirty(() => {
      setSelectedVersionId(ver.id);
      setEditorContent(ver.content);
      setEditorRollback(ver.rollback_content ?? "");
      setEditorParams(ver.params_schema?.parameters ?? []);
      setLiveScan(ver.static_scan_result ?? null);
      setDirty(false);
    });
  };

  const handleSaveDraft = async (): Promise<ScriptVersion | null> => {
    if (!assetDetail || !selectedVersion || !isEditable) return null;
    setSaving(true);
    try {
      const updated = await scriptsApi.updateVersion(assetDetail.id, selectedVersion.id, {
        content: editorContent,
        rollback_content: editorRollback,
        params_schema: { parameters: editorParams },
      });
      setLiveScan(updated.static_scan_result ?? null);
      setDirty(false);
      message.success(`草稿 ${updated.version} 已保存并重算 SHA-256`);
      await loadDetail(assetDetail.id, updated.id);
      await loadAssets(assetDetail.id);
      return updated;
    } catch (err) {
      message.error(getErrorMessage(err, "保存草稿失败"));
      return null;
    } finally {
      setSaving(false);
    }
  };

  const handleLiveScan = async () => {
    if (!assetDetail) return;
    setScanning(true);
    try {
      const res = await scriptsApi.staticScan(editorContent, assetDetail.language, editorRollback);
      setLiveScan(res);
      if (res.has_block) {
        notification.error({
          message: `命中 ${res.block_count} 条 BLOCK 级高危禁用命令`,
          description: "请在编辑器红色波浪线处整改，命中 BLOCK 规则将无法提交评审。",
        });
      } else if (res.has_confirm) {
        notification.warning({
          message: `命中 ${res.confirm_count} 条 CONFIRM 级高风险指令`,
          description: "评审人将重点核验相关风险与回滚脚本。",
        });
      } else {
        message.success("高危静态扫描通过：未发现风险指令");
      }
    } catch (err) {
      message.error(getErrorMessage(err, "静态扫描失败"));
    } finally {
      setScanning(false);
    }
  };

  const handleAIAudit = async () => {
    if (!assetDetail || !selectedVersion) return;
    let targetVersion = selectedVersion;
    if (dirty && isEditable) {
      const saved = await handleSaveDraft();
      if (!saved) return;
      targetVersion = saved;
    }
    setAuditing(true);
    try {
      const res = await aiApi.auditScript(targetVersion.id);
      setLiveScan(res.static_scan_result);
      message.success(`AI 静态安全审计完成（风险等级：${res.ai_audit_report.risk_level}）`);
      await loadDetail(assetDetail.id, targetVersion.id);
      await loadAssets(assetDetail.id);
    } catch (err) {
      message.error(getErrorMessage(err, "AI 静态安全审计失败"));
    } finally {
      setAuditing(false);
    }
  };

  const handleSubmitReview = async () => {
    if (!assetDetail || !selectedVersion) return;
    if (dirty) {
      message.warning("请先保存当前修改并重新运行 AI 安全审计后再提交评审");
      return;
    }
    setSubmittingReview(true);
    try {
      const updated = await scriptsApi.submitReview(assetDetail.id, selectedVersion.id);
      message.success(`版本 ${updated.version} 已提交人工评审（状态：REVIEWING）`);
      await loadDetail(assetDetail.id, updated.id);
      await loadAssets(assetDetail.id);
    } catch (err) {
      message.error(getErrorMessage(err, "提交评审被守卫拦截"));
    } finally {
      setSubmittingReview(false);
    }
  };

  const handleReviewConfirm = async () => {
    if (!assetDetail || !selectedVersion) return;
    if (reviewDecision === "reject" && !reviewComment.trim()) {
      message.warning("驳回修改时必须填写评审意见");
      return;
    }
    setReviewSubmitting(true);
    try {
      const updated = await scriptsApi.review(assetDetail.id, selectedVersion.id, {
        decision: reviewDecision,
        comment: reviewComment.trim() || undefined,
      });
      message.success(
        reviewDecision === "approve"
          ? `评审通过：${updated.version} 已进入 REVIEW_APPROVED`
          : `已驳回 ${updated.version} 退回草稿修改`,
      );
      setReviewModalOpen(false);
      setReviewComment("");
      await loadDetail(assetDetail.id, updated.id);
      await loadAssets(assetDetail.id);
    } catch (err) {
      message.error(getErrorMessage(err, "评审操作失败"));
    } finally {
      setReviewSubmitting(false);
    }
  };

  const handleDeriveVersion = async () => {
    if (!assetDetail || !selectedVersion) return;
    setDeriving(true);
    try {
      const newVer = await scriptsApi.deriveVersion(assetDetail.id, {
        base_version_id: selectedVersion.id,
        source_type: "manual",
      });
      message.success(`已衍生新草稿版本 ${newVer.version}`);
      await loadDetail(assetDetail.id, newVer.id);
      await loadAssets(assetDetail.id);
    } catch (err) {
      message.error(getErrorMessage(err, "衍生新版本失败"));
    } finally {
      setDeriving(false);
    }
  };

  const handleTryPublish = async () => {
    if (!assetDetail || !selectedVersion) return;
    try {
      const published = await scriptsApi.publish(assetDetail.id, selectedVersion.id);
      message.success(`版本 ${published.version} 已正式定稿冻结（PUBLISHED）！`);
      await loadDetail(assetDetail.id, published.id);
      await loadAssets(assetDetail.id);
    } catch (err) {
      notification.warning({
        message: "状态机硬守卫已拦截定稿请求",
        description: getErrorMessage(err),
        duration: 6,
      });
    }
  };

  const handleDeleteAsset = async () => {
    if (!assetDetail) return;
    try {
      await scriptsApi.remove(assetDetail.id);
      message.success(`脚本 ${assetDetail.name} 已删除`);
      setSelectedAssetId(null);
      setAssetDetail(null);
      await loadAssets(null);
    } catch (err) {
      message.error(getErrorMessage(err, "删除脚本失败"));
    }
  };

  const handleCreateScript = async () => {
    try {
      const vals = await createForm.validateFields();
      setCreateSubmitting(true);
      const created = await scriptsApi.create({
        name: vals.name.trim(),
        description: vals.description,
        category: vals.category,
        language: vals.language,
        os_family: vals.os_family,
        access_mode: vals.access_mode,
        content: vals.content,
        rollback_content: vals.rollback_content || "",
        source_type: createSourceType,
      });
      message.success(`脚本 ${created.name} (v1.0.0 DRAFT) 创建成功`);
      setCreateModalOpen(false);
      await loadAssets(created.id);
      await loadDetail(created.id);
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "创建脚本失败"));
    } finally {
      setCreateSubmitting(false);
    }
  };

  const handleFileUpload = async (file: File) => {
    const text = await file.text();
    const ext = file.name.split(".").pop()?.toLowerCase();
    let lang: ScriptLanguage = "bash";
    let os: OsFamily = "linux";
    if (ext === "ps1") {
      lang = "powershell";
      os = "windows";
    } else if (ext === "bat" || ext === "cmd") {
      lang = "bat";
      os = "windows";
    } else if (ext === "py") {
      lang = "python";
      os = "linux";
    }
    const cleanName = file.name.replace(/\.[^.]+$/, "").replace(/[^a-zA-Z0-9._-]/g, "-");
    setCreateSourceType("uploaded");
    createForm.setFieldsValue({
      name: cleanName || "uploaded-script",
      language: lang,
      os_family: os,
      content: text,
    });
    message.success(`已读取文件 ${file.name}（${text.length} 字符）`);
    return false;
  };

  const handleAIGenerate = async () => {
    try {
      const vals = await aiForm.validateFields();
      setAiGenerating(true);
      const res = await aiApi.generateScript({
        requirement: vals.requirement,
        host_id: vals.host_id || null,
        language: vals.language,
        os_family: vals.os_family,
        access_mode: vals.access_mode,
      });
      setAiResult(res);
      message.success(
        res.mode === "llm"
          ? `已通过大模型 (${res.model_name}) 生成上下文脚本草稿`
          : "已生成上下文脚本草稿（内置离线演示模式）",
      );
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "AI 脚本生成失败"));
    } finally {
      setAiGenerating(false);
    }
  };

  const handleSaveAIGenerated = async () => {
    if (!aiResult) return;
    setAiSavingDraft(true);
    try {
      const created = await scriptsApi.create({
        name: aiResult.name,
        description: aiResult.description,
        category: aiResult.category,
        language: aiResult.language,
        os_family: aiResult.os_family,
        access_mode: aiResult.access_mode,
        content: aiResult.content,
        rollback_content: aiResult.rollback_content,
        params_schema: aiResult.params_schema,
        source_type: "ai_generated",
      });
      message.success(`AI 草稿已落盘为 ${created.name} (v1.0.0 DRAFT)`);
      setAiDrawerOpen(false);
      setAiResult(null);
      await loadAssets(created.id);
      await loadDetail(created.id);
    } catch (err) {
      message.error(getErrorMessage(err, "保存 AI 脚本草稿失败"));
    } finally {
      setAiSavingDraft(false);
    }
  };

  const handleAddParam = () => {
    const clean = newParamName.trim();
    if (!/^[a-zA-Z_][a-zA-Z0-9_]*$/.test(clean)) {
      message.warning("参数名须为字母/下划线开头的标识符（如 NGINX_CONF）");
      return;
    }
    if (editorParams.some((p) => p.name === clean)) {
      message.warning(`参数 ${clean} 已存在`);
      return;
    }
    setEditorParams([
      ...editorParams,
      {
        name: clean,
        type: newParamType,
        required: true,
        default: newParamDefault || undefined,
        secret: newParamType === "secret",
        description: newParamDesc || undefined,
      },
    ]);
    setNewParamName("");
    setNewParamDefault("");
    setNewParamDesc("");
    setDirty(true);
  };

  const paramColumns: ColumnsType<ScriptParamItem> = [
    {
      title: "参数名",
      dataIndex: "name",
      render: (val) => <span className="mono-text font-semibold">{val}</span>,
    },
    {
      title: "类型",
      dataIndex: "type",
      width: 95,
      render: (t) => <Tag color={t === "secret" ? "red" : "blue"}>{t}</Tag>,
    },
    {
      title: "必填",
      dataIndex: "required",
      width: 70,
      render: (req, _, idx) => (
        <Switch
          size="small"
          checked={req}
          disabled={!isEditable}
          onChange={(checked) => {
            const next = [...editorParams];
            next[idx] = { ...next[idx], required: checked };
            setEditorParams(next);
            setDirty(true);
          }}
        />
      ),
    },
    {
      title: "默认值",
      dataIndex: "default",
      render: (val, rec) => (rec.secret ? "••••••" : val || "-"),
    },
    { title: "说明", dataIndex: "description", render: (v) => v || "-" },
    ...(isEditable
      ? [
          {
            title: "操作",
            key: "op",
            width: 70,
            render: (_: unknown, __: ScriptParamItem, idx: number) => (
              <Button
                type="link"
                danger
                size="small"
                onClick={() => {
                  setEditorParams(editorParams.filter((_, i) => i !== idx));
                  setDirty(true);
                }}
              >
                移除
              </Button>
            ),
          },
        ]
      : []),
  ];

  const auditReport = selectedVersion?.ai_audit_report ?? null;
  const auditFresh = Boolean(
    auditReport && selectedVersion && auditReport.content_sha256 === selectedVersion.content_sha256 && !dirty,
  );
  const currentScan = liveScan ?? selectedVersion?.static_scan_result ?? null;
  const mainFindings = useMemo(
    () => (currentScan?.findings ?? []).filter((f) => f.target !== "rollback"),
    [currentScan],
  );
  const rollbackFindings = useMemo(
    () => (currentScan?.findings ?? []).filter((f) => f.target === "rollback"),
    [currentScan],
  );

  return (
    <div style={{ display: "flex", gap: 14, alignItems: "flex-start" }}>
      {/* Left Sidebar: Narrowed to 222px so center + right panels fit with zero horizontal overflow */}
      <Card
        className="ops-card"
        style={{ width: 222, flexShrink: 0 }}
        styles={{ body: { padding: 10 } }}
      >
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span style={{ fontWeight: 700, color: "#0f172a", whiteSpace: "nowrap" }}>脚本资产库</span>
            <Tooltip title="手工新建 / 上传脚本">
              <Button
                size="small"
                type="primary"
                icon={<PlusOutlined />}
                disabled={!canOperate}
                onClick={() => {
                  setCreateSourceType("manual");
                  createForm.resetFields();
                  createForm.setFieldsValue({
                    category: "inspection",
                    language: "bash",
                    os_family: "linux",
                    access_mode: "read_only",
                    content: "#!/usr/bin/env bash\nset -euo pipefail\n\necho 'Hello AI Ops'\n",
                  });
                  setCreateModalOpen(true);
                }}
              />
            </Tooltip>
          </div>
          <div style={{ display: "flex", gap: 6 }}>
            <Button
              size="small"
              style={{ flex: 1 }}
              icon={<AppstoreOutlined />}
              onClick={() => {
                setTplDrawerOpen(true);
                void loadTemplates();
              }}
            >
              模板库 (25+)
            </Button>
            <Button
              size="small"
              type="primary"
              ghost
              icon={<RobotOutlined />}
              disabled={!canOperate}
              onClick={() => {
                aiForm.resetFields();
                aiForm.setFieldsValue({
                  language: "bash",
                  os_family: "linux",
                  access_mode: "write_change",
                });
                setAiResult(null);
                setAiDrawerOpen(true);
              }}
            >
              AI 生成
            </Button>
          </div>

          <Input
            allowClear
            size="small"
            placeholder="搜索脚本名 / 描述"
            value={searchText}
            onChange={(e) => setSearchText(e.target.value)}
          />

          <Segmented
            block
            size="small"
            value={categoryFilter}
            onChange={(v) => setCategoryFilter(String(v))}
            options={[
              { label: "全部", value: "ALL" },
              { label: "巡检", value: "inspection" },
              { label: "排障", value: "diagnosis" },
              { label: "变更", value: "change" },
              { label: "修复", value: "remediation" },
            ]}
          />

          <div
            style={{
              display: "flex",
              flexDirection: "column",
              gap: 8,
              maxHeight: "calc(100vh - 255px)",
              overflowY: "auto",
            }}
          >
            {assets.length === 0 && !listLoading ? (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无脚本资产" />
            ) : (
              assets.map((asset) => {
                const active = asset.id === selectedAssetId;
                return (
                  <div
                    key={asset.id}
                    onClick={() => {
                      if (asset.id === selectedAssetId) return;
                      confirmDiscardIfDirty(() => setSelectedAssetId(asset.id));
                    }}
                    style={{
                      padding: "10px 10px",
                      borderRadius: 8,
                      cursor: "pointer",
                      border: active ? "1px solid #2563eb" : "1px solid #e5e7eb",
                      background: active ? "#eff6ff" : "#ffffff",
                      transition: "all 0.15s",
                    }}
                  >
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        gap: 6,
                      }}
                    >
                      <span
                        className="mono-text"
                        style={{
                          fontWeight: 600,
                          fontSize: 12.5,
                          color: "#0f172a",
                          overflow: "hidden",
                          textOverflow: "ellipsis",
                          whiteSpace: "nowrap",
                        }}
                      >
                        {asset.name}
                      </span>
                      {asset.latest_version?.has_block && (
                        <Tooltip title="最新草稿命中 BLOCK 级高危命令">
                          <Badge status="error" />
                        </Tooltip>
                      )}
                    </div>
                    <div style={{ marginTop: 6, display: "flex", flexWrap: "wrap", gap: 4 }}>
                      <Tag style={{ fontSize: 11, marginInlineEnd: 0 }}>
                        {CATEGORY_LABELS[asset.category]}
                      </Tag>
                      <Tag color="blue" style={{ fontSize: 11, marginInlineEnd: 0 }}>
                        {asset.language}
                      </Tag>
                      <Tag
                        color={asset.access_mode === "read_only" ? "green" : "orange"}
                        style={{ fontSize: 11, marginInlineEnd: 0 }}
                      >
                        {asset.access_mode === "read_only" ? "只读" : "写变更"}
                      </Tag>
                    </div>
                    {asset.latest_version && (
                      <div
                        style={{
                          marginTop: 6,
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          fontSize: 11,
                        }}
                      >
                        <span className="mono-text" style={{ color: "#475569" }}>
                          {asset.latest_version.version}
                        </span>
                        <ScriptStatusBadge status={asset.latest_version.status} />
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </div>
      </Card>

      {/* Right Main Workbench */}
      <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", gap: 14 }}>
        {!assetDetail || !selectedVersion ? (
          <Card className="ops-card" loading={detailLoading}>
            <Empty description="请在左侧选择一个脚本资产，或点击「AI 生成」/「+」创建新脚本" />
          </Card>
        ) : (
          <>
            {/* Top Governance Header & 5-Step Progress Bar */}
            <Card className="ops-card" styles={{ body: { padding: "14px 18px" } }}>
              <div
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  justifyContent: "space-between",
                  alignItems: "center",
                  gap: 10,
                  marginBottom: 14,
                }}
              >
                <Space wrap size={8}>
                  <CodeOutlined style={{ color: "#2563eb", fontSize: 17 }} />
                  <span className="mono-text" style={{ fontWeight: 700, fontSize: 15 }}>
                    {assetDetail.name}
                  </span>
                  <Select
                    size="small"
                    style={{ width: 145 }}
                    value={selectedVersion.id}
                    onChange={handleSelectVersion}
                    options={assetDetail.versions.map((v) => ({
                      label: `${v.version} (${v.status})`,
                      value: v.id,
                    }))}
                  />
                  <ScriptStatusBadge status={selectedVersion.status} />
                  {!isDraft && (
                    <Tag icon={<LockOutlined />} color="gold">
                      不可变锁定
                    </Tag>
                  )}
                  <Tooltip title={`内容防篡改哈希：${selectedVersion.content_sha256}`}>
                    <Tag
                      icon={<CopyOutlined />}
                      style={{ cursor: "pointer" }}
                      onClick={() => {
                        void navigator.clipboard?.writeText(selectedVersion.content_sha256);
                        message.success("已复制 SHA-256 哈希");
                      }}
                    >
                      SHA:{selectedVersion.content_sha256.slice(0, 8)}
                    </Tag>
                  </Tooltip>
                </Space>

                <Space wrap size={6}>
                  {isEditable && (
                    <Button
                      size="small"
                      type={dirty ? "primary" : "default"}
                      icon={<SaveOutlined />}
                      loading={saving}
                      onClick={() => void handleSaveDraft()}
                    >
                      {dirty ? "保存草稿*" : "保存草稿"}
                    </Button>
                  )}
                  <Button
                    size="small"
                    icon={<SafetyCertificateOutlined />}
                    loading={scanning}
                    onClick={() => void handleLiveScan()}
                  >
                    高危扫描
                  </Button>
                  <Tooltip
                    title={
                      !isDraft
                        ? "不可变审计保护：仅 DRAFT 草稿状态允许生成/覆写 AI 审计报告"
                        : "运行 AI 静态安全审计（覆盖主脚本与回滚脚本）"
                    }
                  >
                    <Button
                      size="small"
                      type="primary"
                      ghost
                      icon={<AuditOutlined />}
                      loading={auditing}
                      disabled={!isDraft || !(canOperate || canReview)}
                      onClick={() => void handleAIAudit()}
                    >
                      AI 审计
                    </Button>
                  </Tooltip>
                  {isDraft && canOperate && (
                    <>
                      <Tooltip title="DEV / TEST 沙箱快跑绿色通道（仅限 DEV/TEST 主机，不可用于定稿）">
                        <Button
                          size="small"
                          icon={<ExperimentOutlined />}
                          onClick={() => void handleOpenSandbox()}
                        >
                          沙箱快跑
                        </Button>
                      </Tooltip>
                      <Tooltip
                        title={
                          currentScan?.has_block
                            ? "命中 BLOCK 级禁用命令，禁止提交评审"
                            : !auditFresh
                              ? "提交评审前需先保存并生成最新版本的 AI 安全审计报告"
                              : "提交进入人工评审"
                        }
                      >
                        <Button
                          size="small"
                          type="primary"
                          icon={<SendOutlined />}
                          loading={submittingReview}
                          disabled={Boolean(currentScan?.has_block) || !auditFresh}
                          onClick={() => void handleSubmitReview()}
                        >
                          提交评审
                        </Button>
                      </Tooltip>
                    </>
                  )}
                  {selectedVersion.status === "REVIEWING" && canReview && (
                    <Tooltip
                      title={
                        isSameAuthor
                          ? "职责分离红线：创建人与最近编辑人均不可担任评审人"
                          : "执行人工评审审批"
                      }
                    >
                      <Button
                        size="small"
                        type="primary"
                        icon={<CheckCircleOutlined />}
                        disabled={isSameAuthor}
                        onClick={() => {
                          setReviewDecision("approve");
                          setReviewComment("");
                          setReviewModalOpen(true);
                        }}
                      >
                        人工评审
                      </Button>
                    </Tooltip>
                  )}
                  {selectedVersion.status === "REVIEW_APPROVED" && canOperate && (
                    <Button
                      size="small"
                      type="primary"
                      icon={<PlayCircleOutlined />}
                      onClick={() =>
                        navigate(`/executions?launchAssetId=${assetDetail.id}&versionId=${selectedVersion.id}`)
                      }
                    >
                      非生产试跑
                    </Button>
                  )}
                  {selectedVersion.status === "NON_PROD_VERIFIED" && (
                    <>
                      {selectedVersion.non_prod_evidence_run_id && (
                        <Button
                          size="small"
                          onClick={() =>
                            navigate(`/executions?executionId=${selectedVersion.non_prod_evidence_run_id}`)
                          }
                        >
                          查看实测快照
                        </Button>
                      )}
                      {canReview && (
                        <Button
                          size="small"
                          type="primary"
                          icon={<CheckCircleOutlined />}
                          onClick={() => void handleTryPublish()}
                        >
                          一键定稿发布
                        </Button>
                      )}
                    </>
                  )}
                  {selectedVersion.status === "PUBLISHED" && canOperate && (
                    <Button
                      size="small"
                      type="primary"
                      icon={<PlayCircleOutlined />}
                      onClick={() =>
                        navigate(`/executions?launchAssetId=${assetDetail.id}&versionId=${selectedVersion.id}`)
                      }
                    >
                      发起执行
                    </Button>
                  )}
                  {canOperate && (
                    <Button
                      size="small"
                      icon={<BranchesOutlined />}
                      loading={deriving}
                      onClick={() => void handleDeriveVersion()}
                    >
                      新版本
                    </Button>
                  )}
                  <Tooltip title={auditPanelOpen ? "折叠右侧 AI 审计栏扩大代码视野" : "展开右侧 AI 审计栏"}>
                    <Button
                      size="small"
                      icon={auditPanelOpen ? <DoubleRightOutlined /> : <DoubleLeftOutlined />}
                      onClick={() => setAuditPanelOpen((open) => !open)}
                    >
                      {auditPanelOpen ? "收起审计栏" : "展开审计栏"}
                    </Button>
                  </Tooltip>
                  {isAdmin && (
                    <Popconfirm
                      title={`确认删除脚本资产 ${assetDetail.name}？`}
                      okText="删除"
                      cancelText="取消"
                      okButtonProps={{ danger: true }}
                      onConfirm={() => void handleDeleteAsset()}
                    >
                      <Button size="small" danger icon={<DeleteOutlined />} />
                    </Popconfirm>
                  )}
                </Space>
              </div>

              {/* Full-width 5-step governance progress bar spanning center + right panels */}
              <Steps
                size="small"
                current={STATUS_STEP_INDEX[selectedVersion.status] ?? 0}
                items={[
                  { title: "草稿 Draft" },
                  { title: "待评审" },
                  { title: "评审通过" },
                  { title: "非生产实测" },
                  { title: "定稿冻结" },
                ]}
              />

              {selectedVersion.review_comment && (
                <Alert
                  style={{ marginTop: 12 }}
                  type={selectedVersion.status === "DRAFT" ? "warning" : "info"}
                  showIcon
                  message={
                    selectedVersion.status === "DRAFT"
                      ? `上次评审驳回意见（${selectedVersion.reviewer_name ?? "评审人"}）：${selectedVersion.review_comment}`
                      : `评审记录（${selectedVersion.reviewer_name ?? "评审人"} · ${selectedVersion.reviewed_at ? dayjs(selectedVersion.reviewed_at).format("MM-DD HH:mm") : ""}）：${selectedVersion.review_comment}`
                  }
                />
              )}
            </Card>

            {/* Center Editor + Collapsible Right AI & Security Audit Panel */}
            <div style={{ display: "flex", gap: 12, alignItems: "flex-start", minWidth: 0 }}>
              {/* Center Monaco Editor */}
              <Card
                className="ops-card"
                style={{ flex: 1, minWidth: 0 }}
                styles={{ body: { padding: "8px 14px 14px" } }}
              >
                <Tabs
                  activeKey={activeEditorTab}
                  onChange={setActiveEditorTab}
                  items={[
                    {
                      key: "main",
                      label: `主脚本 (${assetDetail.language})`,
                      children: (
                        <MonacoScriptEditor
                          value={editorContent}
                          language={assetDetail.language}
                          readOnly={!isEditable}
                          height={440}
                          findings={mainFindings}
                          onChange={(val) => {
                            setEditorContent(val);
                            setDirty(true);
                          }}
                        />
                      ),
                    },
                    {
                      key: "rollback",
                      label: `配套回滚脚本${rollbackFindings.length > 0 ? ` (${rollbackFindings.length})` : ""}`,
                      children: (
                        <MonacoScriptEditor
                          value={editorRollback}
                          language={assetDetail.language}
                          readOnly={!isEditable}
                          height={440}
                          findings={rollbackFindings}
                          onChange={(val) => {
                            setEditorRollback(val);
                            setDirty(true);
                          }}
                        />
                      ),
                    },
                    {
                      key: "params",
                      label: `入参 Schema (${editorParams.length})`,
                      children: (
                        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                          {isEditable && (
                            <div style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
                              <Input
                                size="small"
                                placeholder="参数名（如 NGINX_CONF）"
                                style={{ width: 145 }}
                                value={newParamName}
                                onChange={(e) => setNewParamName(e.target.value)}
                              />
                              <Select
                                size="small"
                                style={{ width: 90 }}
                                value={newParamType}
                                onChange={setNewParamType}
                                options={[
                                  { label: "string", value: "string" },
                                  { label: "number", value: "number" },
                                  { label: "boolean", value: "boolean" },
                                  { label: "secret", value: "secret" },
                                ]}
                              />
                              <Input
                                size="small"
                                placeholder="默认值"
                                style={{ width: 115 }}
                                value={newParamDefault}
                                onChange={(e) => setNewParamDefault(e.target.value)}
                              />
                              <Input
                                size="small"
                                placeholder="中文说明"
                                style={{ flex: 1, minWidth: 120 }}
                                value={newParamDesc}
                                onChange={(e) => setNewParamDesc(e.target.value)}
                              />
                              <Button size="small" type="primary" onClick={handleAddParam}>
                                添加
                              </Button>
                            </div>
                          )}
                          <Table
                            size="small"
                            rowKey="name"
                            columns={paramColumns}
                            dataSource={editorParams}
                            scroll={{ x: 520 }}
                            pagination={false}
                          />
                        </div>
                      ),
                    },
                  ]}
                />
                <div
                  style={{
                    marginTop: 8,
                    display: "flex",
                    flexWrap: "wrap",
                    justifyContent: "space-between",
                    gap: 8,
                    fontSize: 11.5,
                    color: "#64748b",
                  }}
                >
                  <span>
                    来源：{selectedVersion.source_type} · 创建人：
                    {selectedVersion.created_by_name ?? "系统"} · 最近编辑：
                    {selectedVersion.last_edited_by_name ?? selectedVersion.created_by_name ?? "系统"}
                  </span>
                  <span>更新于 {dayjs(selectedVersion.updated_at).format("YYYY-MM-DD HH:mm:ss")}</span>
                </div>
              </Card>

              {/* Collapsible Right AI & Static Scan Audit Panel (264px) */}
              {auditPanelOpen && (
                <div style={{ width: 264, flexShrink: 0, display: "flex", flexDirection: "column", gap: 12 }}>
                  {/* Static High-Risk Scan Card */}
                  <Card
                    className="ops-card"
                    size="small"
                    title={
                      <Space size={6}>
                        <SafetyCertificateOutlined style={{ color: "#2563eb" }} />
                        <span>高危命令静态扫描</span>
                      </Space>
                    }
                    extra={
                      currentScan ? (
                        <Tag
                          color={
                            currentScan.has_block
                              ? "error"
                              : currentScan.has_confirm
                                ? "warning"
                                : "success"
                          }
                          style={{ marginInlineEnd: 0 }}
                        >
                          {currentScan.highest_level}
                        </Tag>
                      ) : null
                    }
                  >
                    {!currentScan || currentScan.findings.length === 0 ? (
                      <div style={{ color: "#15803d", fontSize: 12.5 }}>
                        <CheckCircleOutlined style={{ marginRight: 6 }} />
                        主脚本与回滚脚本均未命中高危规则
                      </div>
                    ) : (
                      <div style={{ display: "flex", flexDirection: "column", gap: 8, maxHeight: 210, overflowY: "auto" }}>
                        {currentScan.findings.map((f, idx) => (
                          <div
                            key={`${f.rule_id}-${f.target ?? "main"}-${f.line_no}-${idx}`}
                            style={{
                              padding: "8px 10px",
                              borderRadius: 6,
                              border: f.level === "BLOCK" ? "1px solid #ffa39e" : "1px solid #ffd591",
                              background: f.level === "BLOCK" ? "#fff1f0" : "#fff7e6",
                              fontSize: 12,
                            }}
                          >
                            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 4 }}>
                              <Space size={4}>
                                <Tag
                                  icon={f.level === "BLOCK" ? <CloseCircleOutlined /> : <WarningFilled />}
                                  color={f.level === "BLOCK" ? "error" : "warning"}
                                  style={{ fontSize: 10.5, marginInlineEnd: 0 }}
                                >
                                  {f.level} · L{f.line_no}
                                </Tag>
                                <Tag color={f.target === "rollback" ? "purple" : "blue"} style={{ fontSize: 10.5, marginInlineEnd: 0 }}>
                                  {f.target === "rollback" ? "回滚脚本" : "主脚本"}
                                </Tag>
                              </Space>
                              <span className="mono-text" style={{ fontSize: 10, color: "#64748b" }}>
                                {f.rule_id}
                              </span>
                            </div>
                            <div style={{ fontWeight: 600, marginTop: 4, color: "#0f172a" }}>{f.title}</div>
                            <div
                              className="mono-text"
                              style={{
                                fontSize: 11,
                                color: "#475569",
                                marginTop: 2,
                                wordBreak: "break-all",
                              }}
                            >
                              {f.snippet}
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </Card>

                  {/* AI Risk Audit Report Card */}
                  <Card
                    className="ops-card"
                    size="small"
                    title={
                      <Space size={6}>
                        <RobotOutlined style={{ color: "#7c3aed" }} />
                        <span>AI 静态安全审计</span>
                      </Space>
                    }
                    extra={
                      auditReport ? (
                        <Tag color={RISK_COLORS[auditReport.risk_level] ?? "default"} style={{ marginInlineEnd: 0 }}>
                          {auditReport.risk_level}
                        </Tag>
                      ) : null
                    }
                  >
                    {!auditReport ? (
                      <div style={{ textAlign: "center", padding: "14px 4px" }}>
                        <Text type="secondary" style={{ fontSize: 12.5, display: "block", marginBottom: 10 }}>
                          尚未生成 AI 安全审计报告（提交评审前必填）
                        </Text>
                        <Button
                          size="small"
                          type="primary"
                          icon={<AuditOutlined />}
                          loading={auditing}
                          disabled={!isDraft || !(canOperate || canReview)}
                          onClick={() => void handleAIAudit()}
                        >
                          立即运行 AI 审计
                        </Button>
                      </div>
                    ) : (
                      <div style={{ display: "flex", flexDirection: "column", gap: 10, fontSize: 12.5 }}>
                        {!auditFresh && (
                          <Alert
                            type="warning"
                            showIcon
                            message="主/回滚脚本已变动，需重新运行 AI 审计"
                            style={{ padding: "4px 8px", fontSize: 11.5 }}
                          />
                        )}
                        {auditReport.fallback_reason && (
                          <Alert
                            type="info"
                            showIcon
                            message={auditReport.fallback_reason}
                            style={{ padding: "4px 8px", fontSize: 11.5 }}
                          />
                        )}
                        <div>
                          <Text strong style={{ fontSize: 12 }}>
                            大白话风险摘要：
                          </Text>
                          <Paragraph style={{ marginTop: 4, marginBottom: 0, color: "#334155", fontSize: 12.5 }}>
                            {auditReport.summary}
                          </Paragraph>
                        </div>

                        {auditReport.affected_paths?.length > 0 && (
                          <div>
                            <Text strong style={{ fontSize: 12 }}>
                              涉及路径：
                            </Text>
                            <div style={{ marginTop: 4, display: "flex", flexWrap: "wrap", gap: 4 }}>
                              {auditReport.affected_paths.map((p) => (
                                <Tag key={p} className="mono-text" style={{ fontSize: 11, marginInlineEnd: 0 }}>
                                  {p}
                                </Tag>
                              ))}
                            </div>
                          </div>
                        )}

                        {auditReport.affected_services?.length > 0 && (
                          <div>
                            <Text strong style={{ fontSize: 12 }}>
                              涉及服务：
                            </Text>
                            <div style={{ marginTop: 4, display: "flex", flexWrap: "wrap", gap: 4 }}>
                              {auditReport.affected_services.map((s) => (
                                <Tag key={s} color="geekblue" style={{ fontSize: 11, marginInlineEnd: 0 }}>
                                  {s}
                                </Tag>
                              ))}
                            </div>
                          </div>
                        )}

                        {auditReport.recommendations?.length > 0 && (
                          <div>
                            <Text strong style={{ fontSize: 12 }}>
                              安全整改建议：
                            </Text>
                            <ul style={{ margin: "4px 0 0", paddingLeft: 16, color: "#475569", lineHeight: 1.6 }}>
                              {auditReport.recommendations.map((rec, i) => (
                                <li key={i}>{rec}</li>
                              ))}
                            </ul>
                          </div>
                        )}

                        <Divider style={{ margin: "4px 0" }} />
                        <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11, color: "#94a3b8" }}>
                          <span>模式：{auditReport.mode === "llm" ? auditReport.model_name : "离线规则增强"}</span>
                          <span>{dayjs(auditReport.audited_at).format("MM-DD HH:mm:ss")}</span>
                        </div>
                      </div>
                    )}
                  </Card>
                </div>
              )}
            </div>
          </>
        )}
      </div>

      {/* Create / Upload Script Modal */}
      <Modal
        title="新建 / 上传导入运维脚本"
        open={createModalOpen}
        onCancel={() => setCreateModalOpen(false)}
        onOk={() => void handleCreateScript()}
        confirmLoading={createSubmitting}
        okText="创建 DRAFT 草稿"
        cancelText="取消"
        width={680}
      >
        <div style={{ marginBottom: 14 }}>
          <Upload
            accept=".sh,.bash,.ps1,.bat,.cmd,.py,.txt"
            showUploadList={false}
            beforeUpload={(file) => {
              void handleFileUpload(file);
              return false;
            }}
          >
            <Button icon={<CloudUploadOutlined />}>从本地上传导入脚本文件（.sh / .ps1 / .bat / .py）</Button>
          </Upload>
        </div>

        <Form form={createForm} layout="vertical">
          <Space style={{ width: "100%" }} size={12}>
            <Form.Item
              name="name"
              label="脚本唯一标识名"
              style={{ flex: 1 }}
              rules={[
                { required: true, message: "请输入脚本名称" },
                { pattern: /^[a-zA-Z0-9._-]+$/, message: "仅支持字母、数字及 . _ -" },
              ]}
            >
              <Input placeholder="如 nginx-cert-renew" />
            </Form.Item>
            <Form.Item name="category" label="分类" style={{ width: 130 }}>
              <Select
                options={[
                  { label: "巡检", value: "inspection" },
                  { label: "排障", value: "diagnosis" },
                  { label: "变更", value: "change" },
                  { label: "修复", value: "remediation" },
                ]}
              />
            </Form.Item>
          </Space>

          <Form.Item name="description" label="用途说明">
            <Input placeholder="简述该脚本的运维场景与预期效果" />
          </Form.Item>

          <Space style={{ width: "100%" }} size={12}>
            <Form.Item name="language" label="脚本语言" style={{ flex: 1 }}>
              <Select
                onChange={(val) => {
                  if (val === "powershell" || val === "bat") createForm.setFieldValue("os_family", "windows");
                  else createForm.setFieldValue("os_family", "linux");
                }}
                options={[
                  { label: "Bash (Shell)", value: "bash" },
                  { label: "Python", value: "python" },
                  { label: "PowerShell", value: "powershell" },
                  { label: "Windows Bat", value: "bat" },
                ]}
              />
            </Form.Item>
            <Form.Item name="os_family" label="目标系统" style={{ flex: 1 }}>
              <Select
                options={[
                  { label: "Linux", value: "linux" },
                  { label: "Windows", value: "windows" },
                ]}
              />
            </Form.Item>
            <Form.Item name="access_mode" label="读写权限属性" style={{ flex: 1 }}>
              <Select
                options={[
                  { label: "只读 (read_only)", value: "read_only" },
                  { label: "写变更 (write_change)", value: "write_change" },
                ]}
              />
            </Form.Item>
          </Space>

          <Form.Item
            name="content"
            label="主脚本内容"
            rules={[{ required: true, message: "请输入脚本内容" }]}
          >
            <Input.TextArea rows={7} className="mono-text" />
          </Form.Item>

          <Form.Item name="rollback_content" label="配套回滚脚本（建议写变更脚本填写）">
            <Input.TextArea rows={3} className="mono-text" placeholder="可选：失败恢复与配置回滚逻辑" />
          </Form.Item>
        </Form>
      </Modal>

      {/* Peer Review Modal */}
      <Modal
        title={`人工评审审批：${assetDetail?.name} (${selectedVersion?.version})`}
        open={reviewModalOpen}
        onCancel={() => setReviewModalOpen(false)}
        onOk={() => void handleReviewConfirm()}
        confirmLoading={reviewSubmitting}
        okText={reviewDecision === "approve" ? "确认通过评审" : "确认驳回草稿"}
        okButtonProps={{ danger: reviewDecision === "reject" }}
        cancelText="取消"
      >
        <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          <Segmented
            block
            value={reviewDecision}
            onChange={(v) => setReviewDecision(v as "approve" | "reject")}
            options={[
              { label: "通过评审（进入 REVIEW_APPROVED）", value: "approve" },
              { label: "驳回修改（退回 DRAFT 草稿）", value: "reject" },
            ]}
          />
          <Input.TextArea
            rows={4}
            placeholder={
              reviewDecision === "reject"
                ? "请填写具体驳回原因与整改要求（必填）"
                : "填写评审意见（可选，默认：评审通过）"
            }
            value={reviewComment}
            onChange={(e) => setReviewComment(e.target.value)}
          />
        </div>
      </Modal>

      {/* AI Context Script Generation Drawer */}
      <Drawer
        title={
          <Space>
            <RobotOutlined style={{ color: "#7c3aed" }} />
            <span>AI 上下文运维脚本生成（含预检与回滚）</span>
          </Space>
        }
        open={aiDrawerOpen}
        width={680}
        onClose={() => setAiDrawerOpen(false)}
        extra={
          aiResult && (
            <Button
              type="primary"
              icon={<SaveOutlined />}
              loading={aiSavingDraft}
              onClick={() => void handleSaveAIGenerated()}
            >
              一键落盘为 DRAFT 草稿
            </Button>
          )
        }
      >
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 14 }}
          message="AI 生成的所有脚本强制落盘为 DRAFT 草稿，绝不直接下发生产"
          description="选择目标主机后将自动注入 OS 发行版、环境标签与 CMDB 上下文；若暂未配置外部模型 Key，将自动切换内置离线演示引擎。"
        />

        <Form form={aiForm} layout="vertical">
          <Form.Item name="host_id" label="注入目标主机上下文（可选）">
            <Select
              allowClear
              placeholder="选择纳管主机自动注入 OS 与标签信息"
              onChange={(hid) => {
                const h = hosts.find((item) => item.id === hid);
                if (h) {
                  aiForm.setFieldValue("os_family", h.os_family);
                  aiForm.setFieldValue("language", h.os_family === "windows" ? "powershell" : "bash");
                }
              }}
              options={hosts.map((h) => ({
                label: (
                  <Space size={6}>
                    <EnvBadge env={h.env_tag} compact />
                    <span>{h.hostname}</span>
                    <Text type="secondary" style={{ fontSize: 11 }}>
                      ({h.os_distro || h.os_family})
                    </Text>
                  </Space>
                ),
                value: h.id,
              }))}
            />
          </Form.Item>

          <Space style={{ width: "100%" }} size={12}>
            <Form.Item name="language" label="脚本语言" style={{ flex: 1 }}>
              <Select
                options={[
                  { label: "Bash", value: "bash" },
                  { label: "Python", value: "python" },
                  { label: "PowerShell", value: "powershell" },
                  { label: "Bat", value: "bat" },
                ]}
              />
            </Form.Item>
            <Form.Item name="os_family" label="目标 OS" style={{ flex: 1 }}>
              <Select
                options={[
                  { label: "Linux", value: "linux" },
                  { label: "Windows", value: "windows" },
                ]}
              />
            </Form.Item>
            <Form.Item name="access_mode" label="操作性质" style={{ flex: 1 }}>
              <Select
                options={[
                  { label: "写变更", value: "write_change" },
                  { label: "只读诊断", value: "read_only" },
                ]}
              />
            </Form.Item>
          </Space>

          <Form.Item
            name="requirement"
            label="运维需求描述"
            rules={[{ required: true, min: 4, message: "请输入至少 4 个字符的运维需求" }]}
          >
            <Input.TextArea
              rows={3}
              placeholder="例如：帮我生成一个 Nginx 配置变更安全重载脚本，要求先备份原配置并执行 nginx -t 校验，失败可回滚"
            />
          </Form.Item>

          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 16 }}>
            <Space wrap size={6}>
              <Text type="secondary" style={{ fontSize: 12 }}>
                快捷示例：
              </Text>
              {[
                "Nginx 配置备份校验与平滑重载",
                "清理 14 天前业务日志释放磁盘（带演练开关）",
                "主机 CPU 内存与磁盘水位日常只读巡检",
              ].map((tpl) => (
                <Tag
                  key={tpl}
                  style={{ cursor: "pointer" }}
                  onClick={() => aiForm.setFieldValue("requirement", tpl)}
                >
                  {tpl}
                </Tag>
              ))}
            </Space>

            <Button
              type="primary"
              icon={<RobotOutlined />}
              loading={aiGenerating}
              onClick={() => void handleAIGenerate()}
            >
              生成草稿
            </Button>
          </div>
        </Form>

        {aiResult && (
          <Card size="small" className="ops-card">
            <Space wrap style={{ marginBottom: 10 }}>
              <Tag color={aiResult.mode === "llm" ? "purple" : "blue"}>
                {aiResult.mode === "llm" ? `LLM: ${aiResult.model_name}` : "内置离线演示模式 (Mock)"}
              </Tag>
              <Tag color={aiResult.static_scan_result.has_block ? "error" : "success"}>
                静态扫描：{aiResult.static_scan_result.highest_level}
              </Tag>
              <span className="mono-text" style={{ fontWeight: 600 }}>
                {aiResult.name}
              </span>
            </Space>
            {aiResult.fallback_reason && (
              <Alert type="warning" showIcon message={aiResult.fallback_reason} style={{ marginBottom: 10 }} />
            )}
            <Paragraph style={{ fontSize: 12.5, color: "#475569", marginBottom: 10 }}>
              {aiResult.explanation}
            </Paragraph>
            <Tabs
              size="small"
              items={[
                {
                  key: "gen_main",
                  label: "生成主脚本",
                  children: (
                    <MonacoScriptEditor
                      value={aiResult.content}
                      language={aiResult.language}
                      readOnly
                      height={260}
                      findings={aiResult.static_scan_result.findings.filter((f) => f.target !== "rollback")}
                    />
                  ),
                },
                {
                  key: "gen_rb",
                  label: "配套回滚脚本",
                  children: (
                    <MonacoScriptEditor
                      value={aiResult.rollback_content}
                      language={aiResult.language}
                      readOnly
                      height={260}
                      findings={aiResult.static_scan_result.findings.filter((f) => f.target === "rollback")}
                    />
                  ),
                },
              ]}
            />
          </Card>
        )}
      </Drawer>

      {/* Official 25+ Ops Template Library Drawer */}
      <Drawer
        open={tplDrawerOpen}
        onClose={() => setTplDrawerOpen(false)}
        width={980}
        title={
          <Space>
            <AppstoreOutlined style={{ color: "#2563eb" }} />
            <span>官方运维脚本模板库（{templates.length} 套生产级模板）</span>
          </Space>
        }
      >
        <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <Space wrap size={8}>
            <Select
              style={{ width: 190 }}
              value={tplGroup}
              onChange={setTplGroup}
              options={[
                { label: "全部分类", value: "ALL" },
                { label: "Linux 基础与安全", value: "Linux 基础与安全" },
                { label: "Windows Server / AD 域", value: "Windows Server / AD 域" },
                { label: "中间件与数据库", value: "中间件与数据库" },
                { label: "K8S / 容器", value: "K8S / 容器" },
              ]}
            />
            <Select
              style={{ width: 120 }}
              value={tplOs}
              onChange={setTplOs}
              options={[
                { label: "全部 OS", value: "ALL" },
                { label: "Linux", value: "linux" },
                { label: "Windows", value: "windows" },
              ]}
            />
            <Input
              allowClear
              placeholder="搜索模板标题 / 标签"
              style={{ width: 220 }}
              value={tplKeyword}
              onChange={(e) => setTplKeyword(e.target.value)}
            />
          </Space>

          <div style={{ display: "flex", gap: 14, alignItems: "flex-start" }}>
            <div
              style={{
                width: 360,
                maxHeight: 540,
                overflowY: "auto",
                display: "flex",
                flexDirection: "column",
                gap: 8,
              }}
            >
              {templates
                .filter(
                  (t) =>
                    (tplGroup === "ALL" || t.group === tplGroup) &&
                    (tplOs === "ALL" || t.os_family === tplOs) &&
                    (!tplKeyword.trim() ||
                      t.title.toLowerCase().includes(tplKeyword.trim().toLowerCase()) ||
                      t.description.toLowerCase().includes(tplKeyword.trim().toLowerCase()) ||
                      t.tags.some((tg) => tg.toLowerCase().includes(tplKeyword.trim().toLowerCase()))),
                )
                .map((t) => {
                  const active = previewTpl?.key === t.key;
                  return (
                    <Card
                      key={t.key}
                      size="small"
                      style={{
                        cursor: "pointer",
                        borderColor: active ? "#2563eb" : "#e5e7eb",
                        background: active ? "#eff6ff" : "#ffffff",
                      }}
                      onClick={() => setPreviewTpl(t)}
                    >
                      <div style={{ fontWeight: 600, fontSize: 13 }}>{t.title}</div>
                      <div style={{ fontSize: 11.5, color: "#64748b", marginTop: 3 }}>{t.description}</div>
                      <Space size={4} wrap style={{ marginTop: 6 }}>
                        <Tag color="blue" style={{ marginInlineEnd: 0, fontSize: 10.5 }}>
                          {t.group}
                        </Tag>
                        <Tag style={{ marginInlineEnd: 0, fontSize: 10.5 }}>{t.language}</Tag>
                        <Tag
                          color={t.access_mode === "read_only" ? "green" : "orange"}
                          style={{ marginInlineEnd: 0, fontSize: 10.5 }}
                        >
                          {t.access_mode === "read_only" ? "只读" : "写变更"}
                        </Tag>
                      </Space>
                    </Card>
                  );
                })}
              {tplLoading && <Empty description="正在加载模板..." />}
            </div>

            <div style={{ flex: 1, minWidth: 0 }}>
              {previewTpl ? (
                <Card
                  size="small"
                  title={previewTpl.title}
                  extra={
                    <Button
                      type="primary"
                      size="small"
                      disabled={!canOperate}
                      loading={cloningKey === previewTpl.key}
                      onClick={() => void handleCloneTemplate(previewTpl)}
                    >
                      一键导入为草稿
                    </Button>
                  }
                >
                  <Paragraph style={{ fontSize: 12, color: "#475569" }}>{previewTpl.description}</Paragraph>
                  <Tabs
                    size="small"
                    items={[
                      {
                        key: "tpl_main",
                        label: "主脚本预览",
                        children: (
                          <MonacoScriptEditor
                            value={previewTpl.content}
                            language={previewTpl.language}
                            readOnly
                            height={340}
                          />
                        ),
                      },
                      {
                        key: "tpl_rb",
                        label: "配套回滚脚本",
                        children: (
                          <MonacoScriptEditor
                            value={previewTpl.rollback_content}
                            language={previewTpl.language}
                            readOnly
                            height={340}
                          />
                        ),
                      },
                    ]}
                  />
                </Card>
              ) : (
                <Empty description="点击左侧模板预览源码" />
              )}
            </div>
          </div>
        </div>
      </Drawer>

      {/* DEV / TEST Sandbox Fast-Run Modal */}
      <Modal
        open={sandboxOpen}
        onCancel={() => setSandboxOpen(false)}
        onOk={() => void handleRunDevSandbox()}
        confirmLoading={sandboxRunning}
        title="DEV / TEST 沙箱快跑绿色通道（DRAFT 试调）"
        okText="立即在沙箱试跑"
      >
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 14 }}
          message="沙箱隔离声明"
          description="1) 物理锁死仅允许 DEV / TEST 主机（PRD / UAT 后端硬拦截 403）；2) 仍执行高危命令双检；3) 产生的执行记录标记为 dev_sandbox，不可冒充正式非生产实测快照用于定稿发布。"
        />
        <Form form={sandboxForm} layout="vertical">
          <Form.Item
            name="host_ids"
            label="选择 DEV / TEST 靶机"
            rules={[{ required: true, message: "请选择至少一台 DEV/TEST 主机" }]}
          >
            <Select
              mode="multiple"
              placeholder="仅展示 DEV / TEST 主机"
              options={hosts
                .filter((h) => h.env_tag === "DEV" || h.env_tag === "TEST")
                .map((h) => ({
                  label: `${h.hostname} (${h.env_tag}) - ${h.ip}`,
                  value: h.id,
                }))}
            />
          </Form.Item>
          {(selectedVersion?.params_schema?.parameters?.length ?? 0) > 0 && (
            <Card size="small" title="沙箱运行参数" style={{ marginBottom: 12 }}>
              {selectedVersion?.params_schema?.parameters?.map((p) => (
                <Form.Item
                  key={p.name}
                  name={`param_${p.name}`}
                  label={
                    <Space size={6}>
                      <span className="mono-text font-semibold">{p.name}</span>
                      <Tag>{p.type}</Tag>
                    </Space>
                  }
                  initialValue={p.default ?? undefined}
                  rules={p.required ? [{ required: true, message: `请填写参数 ${p.name}` }] : []}
                >
                  {p.secret || p.type === "secret" ? (
                    <Input.Password placeholder="敏感参数" />
                  ) : (
                    <Input placeholder={p.default ? `默认：${p.default}` : `请输入 ${p.name}`} />
                  )}
                </Form.Item>
              ))}
            </Card>
          )}
          <Form.Item name="confirm_high_risk" label="若脚本含 CONFIRM 敏感指令则强制确认" valuePropName="checked">
            <Switch />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
};
